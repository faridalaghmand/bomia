"""Credit accounting and manual top-up requests for each Telegram bot."""
import re
import time
from contextlib import closing

from bot_common import BotError

STARTING_CREDITS = 200
IMAGE_CREDIT_COST = 5
MAX_GRANT = 100_000
MAX_BALANCE = 1_000_000_000
REFERENCE = re.compile(r"[A-Za-z0-9:_-]{1,120}")


class CreditStore:
    def __init__(self, connect):
        self.connect = connect
        with closing(connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bot_credit_entries (
                    id INTEGER PRIMARY KEY,
                    bot_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('grant', 'generation')),
                    reference TEXT NOT NULL,
                    change INTEGER NOT NULL CHECK(
                        (kind='grant' AND change>0) OR (kind='generation' AND change<0)
                    ),
                    admin_id INTEGER,
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    UNIQUE(bot_id, kind, reference)
                );
                CREATE INDEX IF NOT EXISTS bot_credits_by_user ON bot_credit_entries(bot_id, chat_id, id);
                CREATE TABLE IF NOT EXISTS bot_credit_requests (
                    bot_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    reference TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    closed_at REAL,
                    PRIMARY KEY(bot_id, reference)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS bot_credit_one_open
                    ON bot_credit_requests(bot_id, chat_id) WHERE closed_at IS NULL;
            """)

    @staticmethod
    def _require_user(db, bot_id, chat_id):
        if not db.execute("SELECT 1 FROM bot_users WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone():
            raise BotError("کاربر در فهرست این ربات پیدا نشد.", 404)

    @staticmethod
    def grant_starting(db, bot_id, chat_id):
        db.execute("""INSERT INTO bot_credit_entries(bot_id, chat_id, kind, reference, change, created_at)
            VALUES (?, ?, 'grant', ?, ?, ?) ON CONFLICT(bot_id, kind, reference) DO NOTHING""",
                   (bot_id, chat_id, f"starter:{chat_id}", STARTING_CREDITS, time.time()))

    def request_topup(self, bot_id, chat_id, reference):
        if not REFERENCE.fullmatch(reference):
            raise BotError("درخواست اعتبار معتبر نیست.", 400)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM bot_users WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone():
                return
            now = time.time()
            open_request = db.execute("""
                SELECT 1 FROM bot_credit_requests WHERE bot_id=? AND chat_id=? AND closed_at IS NULL
            """, (bot_id, chat_id)).fetchone()
            # Record duplicate attempts so a replay cannot reopen one after approval.
            db.execute("""
                INSERT OR IGNORE INTO bot_credit_requests(bot_id, chat_id, reference, created_at, closed_at)
                VALUES (?, ?, ?, ?, ?)
            """, (bot_id, chat_id, reference, now, now if open_request else None))

    def history(self, bot_id, chat_id):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT kind, change, note, created_at, reference LIKE 'starter:%' AS starting_grant,
                       reference LIKE 'refund:%' AS generation_refund
                FROM bot_credit_entries WHERE bot_id=? AND chat_id=? ORDER BY id DESC LIMIT 25
            """, (bot_id, chat_id))]

    def grant(self, bot_id, chat_id, amount, reference, admin_id, note=""):
        note = self.validate_grant(amount, reference, note)
        return self._apply(bot_id, chat_id, "grant", reference, amount, admin_id, note)

    @staticmethod
    def validate_grant(amount, reference, note):
        if type(amount) is not int or not 1 <= amount <= MAX_GRANT:
            raise BotError("مقدار اعتبار باید بین ۱ و ۱۰۰٬۰۰۰ باشد.", 400)
        if not re.fullmatch(r"[a-f0-9]{32}", reference):
            raise BotError("فرم اعتبار معتبر نیست. صفحه را تازه کنید.", 400)
        note = note.strip()
        if len(note) > 200:
            raise BotError("یادداشت باید حداکثر ۲۰۰ نویسه باشد.", 400)
        return note

    @staticmethod
    def welcome_credit_due(db, bot_id, chat_id):
        granted = db.execute("""SELECT 1 FROM bot_credit_entries
            WHERE bot_id=? AND chat_id=? AND kind='grant' AND reference=?""",
                             (bot_id, chat_id, f"starter:{chat_id}")).fetchone()
        return 0 if granted else STARTING_CREDITS

    def charge_success(self, bot_id, chat_id, generation_id):
        """Debit once before attempting to send a generated image."""
        if not REFERENCE.fullmatch(generation_id):
            raise BotError("شناسه تولید معتبر نیست.", 400)
        return self._apply(bot_id, chat_id, "generation", generation_id, -IMAGE_CREDIT_COST)

    @staticmethod
    def charge_web(db, bot_id, chat_id, job_id):
        return CreditStore._change(db, bot_id, chat_id, "generation", f"web:{job_id}", -IMAGE_CREDIT_COST)

    @staticmethod
    def balance(db, bot_id, chat_id):
        return db.execute("""SELECT COALESCE(SUM(change), 0) FROM bot_credit_entries
            WHERE bot_id=? AND chat_id=?""", (bot_id, chat_id)).fetchone()[0]

    @staticmethod
    def grant_payment(db, bot_id, chat_id, amount, order_id, *, provider="sep", note="پرداخت درگاه سپ"):
        """Apply a verified payment in the same transaction as its order and receipt."""
        balance = CreditStore.balance(db, bot_id, chat_id)
        if balance + amount > MAX_BALANCE:
            return None
        now = time.time()
        added = db.execute("""INSERT INTO bot_credit_entries(bot_id, chat_id, kind, reference, change, note, created_at)
            VALUES (?, ?, 'grant', ?, ?, ?, ?) ON CONFLICT(bot_id, kind, reference) DO NOTHING""",
                           (bot_id, chat_id, f"{provider}:{order_id}", amount, note, now)).rowcount
        if added:
            db.execute("""UPDATE bot_credit_requests SET closed_at=?
                WHERE bot_id=? AND chat_id=? AND closed_at IS NULL""", (now, bot_id, chat_id))
        return balance + amount * added

    @staticmethod
    def restore_generation(db, bot_id, chat_id, generation_id):
        """Reverse a confirmed delivery rejection in the caller's transaction."""
        db.execute("""INSERT INTO bot_credit_entries(bot_id, chat_id, kind, reference, change, created_at)
            SELECT bot_id, chat_id, 'grant', ?, -change, ? FROM bot_credit_entries
            WHERE bot_id=? AND chat_id=? AND kind='generation' AND reference=?
            ON CONFLICT(bot_id, kind, reference) DO NOTHING""",
                   (f"refund:{generation_id}", time.time(), bot_id, chat_id, generation_id))

    def _apply(self, bot_id, chat_id, kind, reference, change, admin_id=None, note=""):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._require_user(db, bot_id, chat_id)
            return self._change(db, bot_id, chat_id, kind, reference, change, admin_id, note)

    @staticmethod
    def _change(db, bot_id, chat_id, kind, reference, change, admin_id=None, note=""):
        balance = CreditStore.balance(db, bot_id, chat_id)
        previous = db.execute("""SELECT chat_id, change FROM bot_credit_entries
            WHERE bot_id=? AND kind=? AND reference=?""", (bot_id, kind, reference)).fetchone()
        if previous:
            # Generation retries can outlive an image price change.
            if previous["chat_id"] != chat_id or (kind == "grant" and previous["change"] != change):
                raise BotError("این شناسه قبلاً برای عملیات دیگری استفاده شده است.", 409)
            return balance, False
        new_balance = balance + change
        if new_balance < 0:
            raise BotError("اعتبار کافی نیست.", 409)
        if new_balance > MAX_BALANCE:
            raise BotError("موجودی از سقف مجاز بیشتر می‌شود.", 409)
        now = time.time()
        db.execute("""INSERT INTO bot_credit_entries(bot_id, chat_id, kind, reference, change, admin_id, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (bot_id, chat_id, kind, reference, change, admin_id, note, now))
        if kind == "grant":
            db.execute("""UPDATE bot_credit_requests SET closed_at=?
                WHERE bot_id=? AND chat_id=? AND closed_at IS NULL""", (now, bot_id, chat_id))
        return new_balance, True
