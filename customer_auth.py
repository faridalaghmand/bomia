"""Website customer identities, SMS sign-in and Telegram account linking."""
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from sep_payments import NoRedirect
from customer_credits import link_website_wallet
from bot_common import BotError

SMS_CONFIG = "customer-sms.json"
DEFAULT_BODY_ID = 595395
SMS_URL = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"
OTP_TTL = 5 * 60
OTP_ATTEMPTS = 5
SEND_WINDOW = 60 * 60
TELEGRAM_TTL = 10 * 60
SESSION_TTL = 12 * 60 * 60
REMEMBER_SESSION_TTL = 7 * 24 * 60 * 60
BROWSER_TTL = 20 * 60
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
CHALLENGE_ID = re.compile(r"[0-9a-f]{32}")
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_mobile(raw):
    value = re.sub(r"[ ()-]", "", raw.translate(DIGITS).strip())
    match = re.fullmatch(r"(?:0|\+98|0098|98)?(9[0-9]{9})", value)
    return "0" + match[1] if match else None


def fingerprint(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def pairing_code(token):
    return str(int(fingerprint(token)[:12], 16) % 1_000_000).zfill(6)


@dataclass(frozen=True)
class SmsSettings:
    username: str
    api_key: str = field(repr=False)
    body_id: int = DEFAULT_BODY_ID

    @classmethod
    def from_file(cls, database):
        try:
            raw = json.loads(Path(database).with_name(SMS_CONFIG).read_text(encoding="utf-8"))
            username = raw["username"]
            api_key = raw.get("api_key", raw.get("webservice_password"))
            if username == api_key == "":
                return None
            body_id = raw.get("body_id", DEFAULT_BODY_ID)
            if (not isinstance(username, str) or not username.strip()
                    or not isinstance(api_key, str) or not api_key.strip()
                    or type(body_id) is not int or body_id <= 0):
                raise ValueError
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            logging.getLogger(__name__).error("Customer sign-in disabled. Check instance/%s.", SMS_CONFIG)
            return None
        return cls(username.strip(), api_key.strip(), body_id)


class SmsUnavailable(Exception):
    pass


class Melipayamak:
    def __init__(self, settings):
        self.settings = settings
        self.opener = build_opener(NoRedirect())

    def send_code(self, phone, code):
        payload = urlencode({"username": self.settings.username, "password": self.settings.api_key,
                             "bodyId": self.settings.body_id, "to": phone, "text": code}).encode()
        request = Request(SMS_URL, data=payload, method="POST", headers={"Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=7) as response:
                result = json.loads(response.read(65537))
            if (isinstance(result, dict) and str(result.get("RetStatus")) == "1"
                    and re.fullmatch(r"[1-9][0-9]{0,24}", str(result.get("Value")))):
                return
        except (OSError, HTTPException, ValueError):
            pass
        raise SmsUnavailable


class CustomerAccounts:
    def __init__(self, bot, secret=None, sms=None):
        self.bot = bot
        self.db = bot.audience.db
        self.secret = secret.encode() if isinstance(secret, str) else secret
        self.sms = sms
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS customer_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, phone TEXT UNIQUE,
                    bot_id INTEGER, chat_id INTEGER, first_login_at REAL, last_login_at REAL,
                    UNIQUE(bot_id, chat_id),
                    CHECK ((bot_id IS NULL) = (chat_id IS NULL)),
                    CHECK (phone IS NOT NULL OR bot_id IS NOT NULL)
                );
                CREATE TABLE IF NOT EXISTS customer_sessions (
                    token_hash TEXT PRIMARY KEY, account_id INTEGER NOT NULL, expires_at REAL NOT NULL,
                    pending_phone TEXT, pending_until REAL
                );
                CREATE INDEX IF NOT EXISTS customer_sessions_owner ON customer_sessions(account_id);
                CREATE INDEX IF NOT EXISTS customer_sessions_expiry ON customer_sessions(expires_at);
                CREATE TABLE IF NOT EXISTS customer_sms_challenges (
                    id TEXT PRIMARY KEY, browser_hash TEXT NOT NULL, phone TEXT NOT NULL, client_key TEXT NOT NULL,
                    owner TEXT, code_hash TEXT, created_at REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS customer_sms_phone ON customer_sms_challenges(phone, created_at);
                CREATE INDEX IF NOT EXISTS customer_sms_client ON customer_sms_challenges(client_key, created_at);
                CREATE INDEX IF NOT EXISTS customer_sms_created ON customer_sms_challenges(created_at);
                CREATE TABLE IF NOT EXISTS customer_telegram_challenges (
                    id TEXT PRIMARY KEY, browser_hash TEXT NOT NULL, owner TEXT, phone TEXT,
                    expected_bot_id INTEGER, expected_chat_id INTEGER, checkout INTEGER NOT NULL,
                    expires_at REAL NOT NULL, approved_bot_id INTEGER, approved_chat_id INTEGER
                );
                CREATE INDEX IF NOT EXISTS customer_telegram_expiry ON customer_telegram_challenges(expires_at);
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(customer_accounts)")}
            for name in ("first_login_at", "last_login_at"):
                if name not in columns:
                    db.execute(f"ALTER TABLE customer_accounts ADD COLUMN {name} REAL")

    def mac(self, value):
        return hmac.digest(self.secret, value.encode("utf-8"), "sha256").hex()

    @staticmethod
    def live_session(db, token_hash, now):
        return db.execute("""SELECT a.*, s.token_hash, s.pending_phone, s.pending_until
            FROM customer_sessions s JOIN customer_accounts a ON a.id=s.account_id
            WHERE s.token_hash=? AND s.expires_at>?""", (token_hash, now)).fetchone()

    def session(self, token):
        if not SECRET.fullmatch(token):
            return None
        with closing(self.db()) as db:
            return self.live_session(db, fingerprint(token), time.time())

    def logout(self, token):
        if SECRET.fullmatch(token):
            with closing(self.db()) as db, db:
                db.execute("DELETE FROM customer_sessions WHERE token_hash=?", (fingerprint(token),))

    @staticmethod
    def new_session(db, account_id, previous, now, *, ttl=SESSION_TTL):
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM customer_sessions WHERE expires_at<=? OR token_hash=?", (now, previous))
        db.execute("INSERT INTO customer_sessions(token_hash, account_id, expires_at) VALUES (?, ?, ?)",
                   (fingerprint(token), account_id, now + ttl))
        db.execute("""UPDATE customer_accounts SET first_login_at=COALESCE(first_login_at, ?),
            last_login_at=MAX(COALESCE(last_login_at, ?), ?) WHERE id=?""", (now, now, now, account_id))
        return token

    @staticmethod
    def telegram_user(db, bot_id, chat_id):
        return db.execute("""SELECT u.bot_id, u.chat_id, u.first_name, u.username
            FROM bot_users u JOIN bot_settings s ON s.id=1 AND s.bot_id=u.bot_id
            WHERE u.bot_id=? AND u.chat_id=?""", (bot_id, chat_id)).fetchone()

    def checkout_identity(self, account):
        if account and account["chat_id"] is not None:
            with closing(self.db()) as db:
                return self.telegram_user(db, account["bot_id"], account["chat_id"])
        return None

    def start_sms(self, phone, browser, client, owner):
        now = time.time()
        challenge = secrets.token_hex(16)
        code = str(secrets.randbelow(1_000_000)).zfill(6)
        client_key = self.mac("client:" + client)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM customer_sms_challenges WHERE created_at<=?", (now - SEND_WINDOW,))
            count, last = db.execute("""SELECT COUNT(*), MAX(created_at)
                FROM customer_sms_challenges WHERE phone=?""", (phone,)).fetchone()
            from_client = db.execute("SELECT COUNT(*) FROM customer_sms_challenges WHERE client_key=?",
                                     (client_key,)).fetchone()[0]
            if count >= 5 or from_client >= 20 or (last is not None and now - last < 60):
                return None
            db.execute("""INSERT INTO customer_sms_challenges(id, browser_hash, phone, client_key, owner, code_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""", (challenge, fingerprint(browser), phone, client_key, owner,
                                                 self.mac(f"sms:{challenge}:{code}"), now))
        try:
            self.sms.send_code(phone, code)
        except SmsUnavailable:
            with closing(self.db()) as db, db:
                db.execute("UPDATE customer_sms_challenges SET code_hash=NULL WHERE id=?", (challenge,))
            raise
        with closing(self.db()) as db, db:
            db.execute("UPDATE customer_sms_challenges SET sent=1 WHERE id=?", (challenge,))
        return challenge

    @staticmethod
    def sms_challenge(db, browser, challenge, owner, now):
        if not SECRET.fullmatch(browser) or not CHALLENGE_ID.fullmatch(challenge):
            return None
        return db.execute("""SELECT * FROM customer_sms_challenges WHERE id=? AND browser_hash=?
            AND owner IS ? AND sent=1 AND code_hash IS NOT NULL AND created_at>?
            AND attempts<?""", (challenge, fingerprint(browser), owner, now - OTP_TTL, OTP_ATTEMPTS)).fetchone()

    def sms_pending(self, browser, challenge, owner):
        with closing(self.db()) as db:
            return self.sms_challenge(db, browser, challenge, owner, time.time())

    def verify_sms(self, browser, challenge, code, owner, *, remember=False):
        now = time.time()
        code = code.translate(DIGITS).strip()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.sms_challenge(db, browser, challenge, owner, now)
            if not row:
                return None
            db.execute("UPDATE customer_sms_challenges SET attempts=attempts+1 WHERE id=?", (challenge,))
            if not re.fullmatch(r"[0-9]{6}", code) or not hmac.compare_digest(row["code_hash"], self.mac(f"sms:{challenge}:{code}")):
                return None
            db.execute("UPDATE customer_sms_challenges SET code_hash=NULL WHERE id=?", (challenge,))
            phone = row["phone"]
            if owner:
                account = self.live_session(db, owner, now)
                if not account or account["phone"] is not None or account["chat_id"] is None:
                    return None
                db.execute("UPDATE customer_sessions SET pending_phone=?, pending_until=? WHERE token_hash=?",
                           (phone, now + TELEGRAM_TTL, owner))
                return True
            db.execute("INSERT INTO customer_accounts(phone) VALUES (?) ON CONFLICT(phone) DO NOTHING", (phone,))
            account_id = db.execute("SELECT id FROM customer_accounts WHERE phone=?", (phone,)).fetchone()[0]
            return self.new_session(db, account_id, None, now, ttl=REMEMBER_SESSION_TTL if remember else SESSION_TTL)

    def telegram_link(self, token):
        settings = self.bot._settings()
        username = settings["username"]
        if settings["bot_id"] and re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            return f"https://t.me/{username}?start=acct_{token}"
        return None

    def start_telegram(self, browser, account, checkout):
        now = time.time()
        owner = phone = expected_bot = expected_chat = None
        if account:
            owner = account["token_hash"]
            expected_bot, expected_chat = account["bot_id"], account["chat_id"]
            if expected_chat is not None:
                if account["phone"] or not account["pending_until"] or account["pending_until"] <= now:
                    return None
                phone = account["pending_phone"]
        token = secrets.token_urlsafe(32)
        with closing(self.db()) as db, db:
            db.execute("DELETE FROM customer_telegram_challenges WHERE expires_at<=? OR browser_hash=?",
                       (now, fingerprint(browser)))
            db.execute("""INSERT INTO customer_telegram_challenges(id, browser_hash, owner, phone,
                expected_bot_id, expected_chat_id, checkout, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                       (fingerprint(token), fingerprint(browser), owner, phone, expected_bot, expected_chat,
                        int(checkout), now + TELEGRAM_TTL))
        return token

    @staticmethod
    def telegram_challenge(db, token, now):
        if SECRET.fullmatch(token):
            return db.execute("SELECT * FROM customer_telegram_challenges WHERE id=? AND expires_at>?",
                              (fingerprint(token), now)).fetchone()
        return None

    def telegram_pending(self, browser, token, owner):
        if not SECRET.fullmatch(browser):
            return None
        with closing(self.db()) as db:
            row = self.telegram_challenge(db, token, time.time())
            if not row or row["browser_hash"] != fingerprint(browser) or row["owner"] != owner:
                return None
            candidate = self.telegram_user(db, row["approved_bot_id"], row["approved_chat_id"])
            return row, candidate

    @staticmethod
    def allowed_telegram(row, bot_id, chat_id):
        return row and row["approved_chat_id"] is None and (
            row["expected_chat_id"] is None or (row["expected_bot_id"], row["expected_chat_id"]) == (bot_id, chat_id)
        )

    def can_review_telegram(self, token, bot_id, chat_id):
        with closing(self.db()) as db:
            row = self.telegram_challenge(db, token, time.time())
            return self.allowed_telegram(row, bot_id, chat_id) and self.telegram_user(db, bot_id, chat_id)

    def approve_telegram(self, token, bot_id, chat_id):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.telegram_challenge(db, token, time.time())
            if not self.allowed_telegram(row, bot_id, chat_id) or not self.telegram_user(db, bot_id, chat_id):
                return False
            db.execute("UPDATE customer_telegram_challenges SET approved_bot_id=?, approved_chat_id=? WHERE id=?",
                       (bot_id, chat_id, row["id"]))
            return True

    def finish_telegram(self, browser, token, owner):
        if not SECRET.fullmatch(browser):
            return None
        now = time.time()
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self.telegram_challenge(db, token, now)
            if not row or row["browser_hash"] != fingerprint(browser) or row["owner"] != owner or row["approved_chat_id"] is None:
                return None
            pair = (row["approved_bot_id"], row["approved_chat_id"])
            if not self.telegram_user(db, *pair):
                return None
            account = self.live_session(db, owner, now) if owner else None
            if owner and not account:
                return None
            if row["phone"] and (account["pending_phone"] != row["phone"] or account["pending_until"] <= now):
                return None
            db.execute("DELETE FROM customer_telegram_challenges WHERE id=?", (row["id"],))
            try:
                account_id = self.bind_telegram(db, account, row["phone"], pair)
            except (AccountConflict, BotError):
                return False
            return self.new_session(db, account_id, owner, now), bool(row["checkout"])

    @staticmethod
    def bind_telegram(db, account, verified_phone, pair):
        telegram = db.execute("SELECT * FROM customer_accounts WHERE bot_id=? AND chat_id=?", pair).fetchone()
        if not account:
            if telegram:
                return telegram["id"]
            return db.execute("INSERT INTO customer_accounts(bot_id, chat_id) VALUES (?, ?)", pair).lastrowid
        if account["chat_id"] is None:
            if not telegram:
                link_website_wallet(db, account["id"], account["id"], pair)
                db.execute("UPDATE customer_accounts SET bot_id=?, chat_id=? WHERE id=?", (*pair, account["id"]))
                db.execute("DELETE FROM customer_sessions WHERE account_id=?", (account["id"],))
                return account["id"]
            phone, phone_account = account["phone"], account
        else:
            if not telegram or telegram["id"] != account["id"] or not verified_phone:
                raise AccountConflict
            phone = verified_phone
            phone_account = db.execute("SELECT * FROM customer_accounts WHERE phone=?", (phone,)).fetchone()
        if telegram["phone"] or (phone_account and phone_account["chat_id"] is not None):
            raise AccountConflict
        if phone_account:
            link_website_wallet(db, phone_account["id"], telegram["id"], pair)
            first = phone_account["first_login_at"]
            last = phone_account["last_login_at"]
            db.execute("""UPDATE customer_accounts
                SET first_login_at=MIN(COALESCE(first_login_at, :first), COALESCE(:first, first_login_at)),
                    last_login_at=MAX(COALESCE(last_login_at, :last), COALESCE(:last, last_login_at))
                WHERE id=:id""", {"first": first, "last": last, "id": telegram["id"]})
            db.execute("DELETE FROM customer_sessions WHERE account_id=?", (phone_account["id"],))
            db.execute("DELETE FROM customer_accounts WHERE id=?", (phone_account["id"],))
        db.execute("DELETE FROM customer_sessions WHERE account_id=?", (telegram["id"],))
        db.execute("UPDATE customer_accounts SET phone=? WHERE id=?", (phone, telegram["id"]))
        return telegram["id"]


class AccountConflict(Exception):
    pass
