"""SEP checkout, payment verification and checkout-only Telegram links."""
import hashlib
import json
import logging
import re
import secrets
import time
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from blog_locale import fa_digits
from bot_credits import MAX_GRANT
from customer_credits import WEBSITE_WALLET

CALLBACK_PATH = "/payments/sep/callback"
CONNECT_PATH = "/payments/connect"
GATEWAY_ORIGIN = "https://sep.shaparak.ir"
GATEWAY_URL = GATEWAY_ORIGIN + "/OnlinePG/OnlinePG"
VERIFY_URL = GATEWAY_ORIGIN + "/verifyTxnRandomSessionkey/ipg/VerifyTransaction"
LINK_LIFETIME = 10 * 60
SESSION_LIFETIME = 30 * 60
TOKEN_LIFETIME_MINUTES = 20
VERIFY_LIFETIME = 30 * 60
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
ORDER_ID = re.compile(r"[0-9a-f]{32}")
REFERENCE = re.compile(r"[!-~]{1,50}")
GATEWAY_TOKEN = re.compile(r"[!-~]{1,256}")
PACKAGE_ID = re.compile(r"[a-z0-9_-]{1,40}")


@dataclass(frozen=True)
class CreditPackage:
    id: str
    name: str
    credits: int
    amount_rials: int


@dataclass(frozen=True)
class SepSettings:
    origin: str
    terminal_id: int
    packages: tuple[CreditPackage, ...]

    @classmethod
    def from_file(cls, database):
        path = Path(database).with_name("sep-payments.json")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            origin = urlsplit(data["origin"])
            port = origin.port
            terminal = decimal(data["terminal_id"])
            packages = tuple(CreditPackage(**item) for item in data["packages"])
            if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                    or origin.path not in {"", "/"} or origin.query or origin.fragment
                    or port == 0 or not terminal or not packages
                    or len({item.id for item in packages}) != len(packages)
                    or any(not PACKAGE_ID.fullmatch(item.id) or not item.name.strip()
                           or type(item.credits) is not int or not 1 <= item.credits <= MAX_GRANT
                           or type(item.amount_rials) is not int or not decimal(item.amount_rials)
                           for item in packages)):
                raise ValueError
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            logging.getLogger(__name__).error("SEP checkout disabled. Check instance/sep-payments.json.")
            return None
        return cls(f"https://{origin.netloc}", terminal, packages)


def decimal(value):
    value = str(value)
    if re.fullmatch(r"[0-9]{1,19}", value) and int(value) <= 2**63 - 1:
        return int(value)
    return None


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class SepUnavailable(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SepGateway:
    def __init__(self):
        self.opener = build_opener(NoRedirect())

    def _post(self, url, payload):
        request = Request(url, data=json.dumps(payload).encode(), method="POST",
                          headers={"Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=7) as response:
                body = json.loads(response.read(65537))
            if isinstance(body, dict):
                return body
        except (OSError, HTTPException, ValueError):
            pass
        raise SepUnavailable

    def token(self, order, callback_url):
        result = self._post(GATEWAY_URL, {
            "Action": "Token", "TerminalId": order["terminal_id"], "Amount": order["amount_rials"],
            "ResNum": order["res_num"], "RedirectUrl": callback_url, "TokenExpiryInMin": TOKEN_LIFETIME_MINUTES,
        })
        token = result.get("token")
        if decimal(result.get("status")) != 1 or not isinstance(token, str) or not GATEWAY_TOKEN.fullmatch(token):
            raise SepUnavailable
        return token

    def verify(self, order):
        return self._post(VERIFY_URL, {"RefNum": order["ref_num"], "TerminalNumber": order["terminal_id"]})


class TelegramCheckout:
    def __init__(self, bot, settings, connect_path=CONNECT_PATH):
        self.bot = bot
        self.db = bot.audience.db
        self.settings = settings
        self.connect_path = connect_path
        # Preserve outstanding SEP links, while scoping other links to their own checkout.
        self.hash_prefix = "" if connect_path == CONNECT_PATH else f"{connect_path}:"
        with closing(self.db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sep_checkout_access (
                    link_hash TEXT PRIMARY KEY,
                    bot_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    session_hash TEXT UNIQUE
                );
                CREATE INDEX IF NOT EXISTS sep_access_expiry ON sep_checkout_access(expires_at);
            """)

    def token_hash(self, value):
        return digest(self.hash_prefix + value)

    def bot_link(self, connect=True):
        settings = self.bot._settings()
        username = settings["username"]
        if settings["bot_id"] and re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            return f"https://t.me/{username}" + ("?start=website" if connect else "")
        return ""

    def issue_link(self, bot_id, chat_id):
        link = secrets.token_urlsafe(32)
        now = time.time()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.current_user(db, bot_id, chat_id):
                return None
            db.execute("DELETE FROM sep_checkout_access WHERE expires_at<=?", (now,))
            db.execute("""INSERT INTO sep_checkout_access(link_hash, bot_id, chat_id, expires_at)
                VALUES (?, ?, ?, ?)""", (self.token_hash(link), bot_id, chat_id, now + LINK_LIFETIME))
        return f"{self.settings.origin}{self.connect_path}#{link}"

    @staticmethod
    def current_user(db, bot_id, chat_id):
        return db.execute("""SELECT 1 FROM bot_users u JOIN bot_settings s ON s.id=1 AND s.bot_id=u.bot_id
            WHERE u.bot_id=? AND u.chat_id=?""", (bot_id, chat_id)).fetchone() is not None

    def redeem(self, link):
        if not SECRET.fullmatch(link):
            return None
        now = time.time()
        session = secrets.token_urlsafe(32)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            access = db.execute("""SELECT * FROM sep_checkout_access WHERE link_hash=? AND expires_at>?
                AND session_hash IS NULL""", (self.token_hash(link), now)).fetchone()
            if not access or not self.current_user(db, access["bot_id"], access["chat_id"]):
                return None
            db.execute("UPDATE sep_checkout_access SET session_hash=?, expires_at=? WHERE link_hash=?",
                       (self.token_hash(session), now + SESSION_LIFETIME, access["link_hash"]))
        return session

    def identity(self, session):
        if not SECRET.fullmatch(session):
            return None
        with closing(self.db()) as db:
            return db.execute("""SELECT u.bot_id, u.chat_id, u.first_name, u.username FROM sep_checkout_access a
                JOIN bot_users u ON u.bot_id=a.bot_id AND u.chat_id=a.chat_id
                JOIN bot_settings s ON s.id=1 AND s.bot_id=u.bot_id
                WHERE a.session_hash=? AND a.expires_at>?""", (self.token_hash(session), time.time())).fetchone()

    def revoke(self, session):
        if SECRET.fullmatch(session):
            with closing(self.db()) as db, db:
                db.execute("DELETE FROM sep_checkout_access WHERE session_hash=?", (self.token_hash(session),))


class SepPayments(TelegramCheckout):
    def __init__(self, bot, settings, gateway=None):
        super().__init__(bot, settings)
        self.gateway = gateway if gateway is not None else SepGateway()
        with closing(self.db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sep_orders (
                    id TEXT PRIMARY KEY,
                    res_num TEXT NOT NULL UNIQUE,
                    bot_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    terminal_id INTEGER NOT NULL,
                    package_id TEXT NOT NULL,
                    credits INTEGER NOT NULL,
                    amount_rials INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    token_expires_at REAL,
                    gateway_token TEXT UNIQUE,
                    ref_num TEXT UNIQUE,
                    state TEXT NOT NULL,
                    verify_deadline REAL,
                    next_verify_at REAL,
                    paid_at REAL
                );
                CREATE INDEX IF NOT EXISTS sep_verify_queue ON sep_orders(state, next_verify_at);
            """)

    @classmethod
    def checkout_wallet_exists(cls, db, bot_id, chat_id):
        if cls.current_user(db, bot_id, chat_id):
            return True
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_accounts'").fetchone():
            return False
        if bot_id == WEBSITE_WALLET:
            return db.execute("SELECT 1 FROM customer_accounts WHERE id=? AND bot_id IS NULL", (chat_id,)).fetchone() is not None
        return db.execute("SELECT 1 FROM customer_accounts WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone() is not None

    def create_order(self, order_id, identity, package):
        now = time.time()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.checkout_wallet_exists(db, *identity):
                return None
            inserted = db.execute("""INSERT INTO sep_orders(id, res_num, bot_id, chat_id, terminal_id, package_id,
                credits, amount_rials, created_at, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'creating')
                ON CONFLICT(id) DO NOTHING""", (order_id, secrets.token_hex(24), *identity, self.settings.terminal_id,
                                                package.id, package.credits, package.amount_rials, now)).rowcount
            order = db.execute("""SELECT * FROM sep_orders WHERE id=? AND bot_id=? AND chat_id=? AND package_id=?""",
                               (order_id, *identity, package.id)).fetchone()
            if not inserted:
                return order
        try:
            token = self.gateway.token(order, self.settings.origin + CALLBACK_PATH)
        except SepUnavailable:
            token = None
        with closing(self.db()) as db, db:
            db.execute("""UPDATE sep_orders SET state=?, gateway_token=?, token_expires_at=? WHERE id=?""",
                       ("ready" if token else "failed", token, now + TOKEN_LIFETIME_MINUTES * 60, order_id))
            return db.execute("SELECT * FROM sep_orders WHERE id=?", (order_id,)).fetchone()

    def record_callback(self, form):
        res_num = form.get("ResNum", "")
        if not re.fullmatch(r"[0-9a-f]{48}", res_num):
            return None
        ref_num = form.get("RefNum", "")
        status = decimal(form.get("Status"))
        success = status == 2 and form.get("State") == "OK"
        if success and not REFERENCE.fullmatch(ref_num):
            return None
        now = time.time()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            order = db.execute("SELECT * FROM sep_orders WHERE res_num=?", (res_num,)).fetchone()
            if not order or not self.matches_callback(order, form, success):
                return None
            if order["state"] != "ready":
                return order["id"] if order["ref_num"] == (ref_num or None) else None
            if not success:
                if status is None or status == 2 or form.get("State") == "OK" or ref_num:
                    return None
                db.execute("UPDATE sep_orders SET state='canceled' WHERE id=?", (order["id"],))
            else:
                if db.execute("SELECT 1 FROM sep_orders WHERE ref_num=?", (ref_num,)).fetchone():
                    return None
                db.execute("""UPDATE sep_orders SET state='verifying', ref_num=?, verify_deadline=?, next_verify_at=?
                    WHERE id=?""", (ref_num, now + VERIFY_LIFETIME, now, order["id"]))
        return order["id"]

    @staticmethod
    def matches_callback(order, form, success):
        token = form.get("Token", "")
        terminal = [decimal(form[field]) for field in ("TerminalId", "MID") if form.get(field)]
        # ResNum is known only to Bomia and SEP before the return. The token is the
        # second correlation value. Neither is used as a public order identifier.
        if not order["gateway_token"] or any(value != order["terminal_id"] for value in terminal):
            return False
        if success or token:
            if not GATEWAY_TOKEN.fullmatch(token) or not secrets.compare_digest(token, order["gateway_token"]):
                return False
        return not success or (bool(terminal) and decimal(form.get("Amount")) == order["amount_rials"])

    def verify_due(self, order_id=None):
        now = time.time()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            query = "SELECT * FROM sep_orders WHERE state='verifying' AND next_verify_at<=?"
            args = [now]
            if order_id is not None:
                query += " AND id=?"
                args.append(order_id)
            order = db.execute(query + " ORDER BY next_verify_at LIMIT 1", args).fetchone()
            if not order:
                return
            if order["verify_deadline"] <= now:
                db.execute("UPDATE sep_orders SET state='review' WHERE id=?", (order["id"],))
                return
            lease = now + 60
            db.execute("UPDATE sep_orders SET next_verify_at=? WHERE id=?", (lease, order["id"]))
        try:
            result = self.gateway.verify(order)
        except SepUnavailable:
            return  # The worker can retry after the lease expires.
        outcome = self.verification_outcome(order, result)
        if outcome is None:
            return
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""UPDATE sep_orders SET state=?, paid_at=?
                WHERE id=? AND state='verifying' AND next_verify_at=?""",
                                 (outcome, time.time() if outcome == "paid" else None, order["id"], lease)).rowcount
            if changed and outcome == "paid":
                # Linking an account may have moved the wallet while SEP verified the charge.
                order = db.execute("SELECT * FROM sep_orders WHERE id=?", (order["id"],)).fetchone()
                balance = self.bot.audience.credits.grant_payment(db, order["bot_id"], order["chat_id"],
                                                                 order["credits"], order["id"])
                if balance is None:
                    db.execute("UPDATE sep_orders SET state='review', paid_at=NULL WHERE id=?", (order["id"],))
                elif order["bot_id"] != WEBSITE_WALLET:
                    text = f"پرداخت شما تأیید شد. {fa_digits(order['credits'])} اعتبار اضافه شد.\nموجودی: {fa_digits(balance)} اعتبار"
                    self.bot.messenger.enqueue_receipt(db, order["bot_id"], order["chat_id"], text, order["id"])

    @staticmethod
    def verification_outcome(order, result):
        code = decimal(result.get("ResultCode"))
        if code == 0 and result.get("Success") is not True:
            return None
        if code not in {0, 2}:
            return None
        detail = result.get("TransactionDetail")
        if not isinstance(detail, dict):
            return None  # SEP can acknowledge a duplicate without returning the verified amounts.
        original = detail.get("OrginalAmount", detail.get("OriginalAmount"))
        if (detail.get("RefNum") != order["ref_num"] or decimal(detail.get("TerminalNumber")) != order["terminal_id"]
                or detail.get("ResNum", order["res_num"]) != order["res_num"]
                or decimal(original) != order["amount_rials"]
                or decimal(detail.get("AffectiveAmount")) != order["amount_rials"]):
            return "review"
        return "paid"

    def order(self, order_id):
        with closing(self.db()) as db:
            return db.execute("SELECT * FROM sep_orders WHERE id=?", (order_id,)).fetchone()
