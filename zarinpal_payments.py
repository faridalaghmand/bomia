"""Website credit purchases through Zarinpal's hosted checkout."""
import json
import logging
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from bot_credits import CreditStore, MAX_BALANCE, MAX_GRANT
from bot_common import BotError
from customer_auth import CustomerAccounts
from customer_credits import account_wallet
from sep_payments import CreditPackage, NoRedirect, TelegramCheckout, decimal

CONFIG = "zarinpal-payments.json"
CALLBACK_PATH = "/payments/zarinpal/callback"
CONNECT_PATH = "/payments/zarinpal/connect"
GATEWAY_ORIGIN = "https://payment.zarinpal.com"
DEFAULT_PACKAGES = (CreditPackage("small", "بسته کوچک", 25, 100000),
                    CreditPackage("standard", "بسته استاندارد", 125, 500000))
AUTHORITY = re.compile(r"A[A-Za-z0-9]{35}")
MERCHANT = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
VERIFY_WINDOW = 30 * 60
RETRY_DELAY = 30
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ZarinpalSettings:
    origin: str
    merchant_id: str
    packages: tuple[CreditPackage, ...] = DEFAULT_PACKAGES

    @classmethod
    def from_file(cls, database):
        try:
            data = json.loads(Path(database).with_name(CONFIG).read_text(encoding="utf-8-sig"))
            origin = urlsplit(data["origin"])
            merchant = data["merchant_id"].strip()
            counts = data.get("credits", {})
            packages = tuple(CreditPackage(p.id, p.name, counts.get(p.id, p.credits), p.amount_rials)
                             for p in DEFAULT_PACKAGES)
            if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                    or origin.path not in {"", "/"} or origin.query or origin.fragment or origin.port == 0
                    or not MERCHANT.fullmatch(merchant)
                    or any(type(p.credits) is not int or not 1 <= p.credits <= MAX_GRANT for p in packages)):
                raise ValueError
            return cls(f"https://{origin.netloc}", merchant, packages)
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            LOGGER.error("Zarinpal checkout disabled. Check instance/%s.", CONFIG)
            return None


class ZarinpalUnavailable(Exception):
    pass


class ZarinpalGateway:
    def __init__(self):
        self.opener = build_opener(NoRedirect())

    def _post(self, action, payload):
        request = Request(f"{GATEWAY_ORIGIN}/pg/v4/payment/{action}.json",
                          data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
                          headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=7) as response:
                body = json.loads(response.read(65536))
        except HTTPError as error:
            error.close()
            LOGGER.warning("Zarinpal %s returned HTTP %s.", action, error.code)
            raise ZarinpalUnavailable from None
        except (OSError, HTTPException, ValueError):
            LOGGER.warning("Could not read the Zarinpal %s response.", action)
            raise ZarinpalUnavailable from None
        result = body.get("data") if isinstance(body, dict) else None
        if not isinstance(result, dict):
            errors = body.get("errors") if isinstance(body, dict) else None
            code = errors.get("code") if isinstance(errors, dict) else None
            LOGGER.warning("Zarinpal %s rejected the request (code %s).", action, code if type(code) is int else "unknown")
            raise ZarinpalUnavailable
        return result

    def request_payment(self, merchant, amount, callback, order_id):
        return self._post("request", {"merchant_id": merchant, "amount": amount, "currency": "IRR",
                                      "callback_url": callback, "description": f"افزودن اعتبار بومیا {order_id}"})

    def verify_payment(self, merchant, amount, authority):
        return self._post("verify", {"merchant_id": merchant, "amount": amount, "authority": authority})


class ZarinpalPayments:
    def __init__(self, bot, settings, gateway=None):
        self.bot = bot
        self.db = bot.audience.db
        self.settings = settings
        self.gateway = gateway or ZarinpalGateway()
        self.checkout = TelegramCheckout(bot, settings, CONNECT_PATH)
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS zarinpal_orders (
                    id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, package TEXT NOT NULL,
                    merchant_id TEXT NOT NULL, amount_rials INTEGER NOT NULL, credits INTEGER NOT NULL,
                    state TEXT NOT NULL, authority TEXT UNIQUE, ref_id TEXT,
                    created_at REAL NOT NULL, verify_started_at REAL, next_verify_at REAL, paid_at REAL,
                    telegram_checkout INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS zarinpal_verify_due ON zarinpal_orders(state, next_verify_at);
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(zarinpal_orders)")}
            if "telegram_checkout" not in columns:
                db.execute("ALTER TABLE zarinpal_orders ADD COLUMN telegram_checkout INTEGER NOT NULL DEFAULT 0")

    def create_order(self, order_id, account_id, package, *, telegram=None):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if telegram is not None:
                if not self.checkout.current_user(db, *telegram):
                    raise BotError("حساب تلگرام پیدا نشد.", 404)
                account_id = CustomerAccounts.bind_telegram(db, None, None, telegram)
            order = db.execute("SELECT * FROM zarinpal_orders WHERE id=?", (order_id,)).fetchone()
            if order:
                same_checkout = order["telegram_checkout"] == int(telegram is not None)
                return order if same_checkout and order["account_id"] == account_id and order["package"] == package.id else None
            wallet = account_wallet(db, account_id)
            state = ("review" if CreditStore.balance(db, *wallet) + package.credits > MAX_BALANCE else "creating")
            db.execute("""INSERT INTO zarinpal_orders
                       (id,account_id,package,merchant_id,amount_rials,credits,state,created_at,telegram_checkout)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                       (order_id, account_id, package.id, self.settings.merchant_id, package.amount_rials,
                        package.credits, state, time.time(), int(telegram is not None)))
        if state == "creating":
            callback = f"{self.settings.origin}{CALLBACK_PATH}?order={order_id}"
            try:
                result = self.gateway.request_payment(self.settings.merchant_id, package.amount_rials, callback, order_id)
                authority = result.get("authority")
                if decimal(result.get("code")) != 100 or not isinstance(authority, str) or not AUTHORITY.fullmatch(authority):
                    raise ZarinpalUnavailable
                with closing(self.db()) as db, db:
                    db.execute("UPDATE zarinpal_orders SET state='awaiting',authority=? WHERE id=?", (authority, order_id))
            except (ZarinpalUnavailable, sqlite3.IntegrityError):
                with closing(self.db()) as db, db:
                    db.execute("UPDATE zarinpal_orders SET state='failed' WHERE id=?", (order_id,))
        return self.order(order_id)

    def record_return(self, order_id, authority, status):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute("SELECT * FROM zarinpal_orders WHERE id=? AND authority=?",
                               (order_id, authority)).fetchone()
            if not order:
                return False
            if status == "OK" and order["state"] in {"awaiting", "canceled"}:
                now = time.time()
                db.execute("""UPDATE zarinpal_orders SET state='verifying',verify_started_at=?,next_verify_at=?
                              WHERE id=?""", (now, now, order_id))
            elif status == "NOK" and order["state"] == "awaiting":
                db.execute("UPDATE zarinpal_orders SET state='canceled' WHERE id=?", (order_id,))
        return True

    def verify_due(self, order_id=None):
        now = time.time()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            where = "state='verifying' AND next_verify_at<=?"
            params = [now]
            if order_id is not None:
                where += " AND id=?"
                params.append(order_id)
            order = db.execute(f"SELECT * FROM zarinpal_orders WHERE {where} ORDER BY next_verify_at LIMIT 1",
                               params).fetchone()
            if not order:
                return
            if order["verify_started_at"] + VERIFY_WINDOW <= now:
                db.execute("UPDATE zarinpal_orders SET state='review' WHERE id=?", (order["id"],))
                return
            lease = now + RETRY_DELAY
            db.execute("UPDATE zarinpal_orders SET next_verify_at=? WHERE id=?", (lease, order["id"]))
        try:
            result = self.gateway.verify_payment(order["merchant_id"], order["amount_rials"], order["authority"])
        except ZarinpalUnavailable:
            return
        code = decimal(result.get("code"))
        ref_id = decimal(result.get("ref_id")) or None
        if code in {100, 101} and (ref_id or code == 101):
            try:
                self._credit(order["id"], lease, ref_id)
            except sqlite3.Error:
                LOGGER.exception("Could not finalize Zarinpal order %s.", order["id"])

    def _credit(self, order_id, lease, ref_id):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute("""SELECT * FROM zarinpal_orders
                                  WHERE id=? AND state='verifying' AND next_verify_at=?""", (order_id, lease)).fetchone()
            if not order:
                return
            wallet = account_wallet(db, order["account_id"])
            balance = CreditStore.grant_payment(db, *wallet, order["credits"], order_id,
                                                provider="zarinpal", note="پرداخت درگاه زرین‌پال")
            if balance is None:
                db.execute("UPDATE zarinpal_orders SET state='review',ref_id=? WHERE id=?", (ref_id, order_id))
                return
            db.execute("UPDATE zarinpal_orders SET state='paid',paid_at=?,ref_id=? WHERE id=?",
                       (time.time(), ref_id, order_id))
            if self.bot.activity_alerts:
                self.bot.activity_alerts.enqueue_payment(db, order, ref_id)

    def order(self, order_id):
        with closing(self.db()) as db:
            return db.execute("""SELECT o.*, a.bot_id AS owner_bot_id, a.chat_id AS owner_chat_id
                                 FROM zarinpal_orders o LEFT JOIN customer_accounts a ON a.id=o.account_id
                                 WHERE o.id=?""", (order_id,)).fetchone()
