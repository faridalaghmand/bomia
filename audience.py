"""Per-bot user directory and durable, paced admin message delivery."""
import re
import sqlite3
import threading
import time
import uuid
import hashlib
import secrets
from contextlib import closing
from datetime import datetime, timedelta
from enum import IntEnum
from pathlib import Path
from zoneinfo import ZoneInfo

from bot_common import BotError, WorkerLock
from bot_credits import CreditStore

TEHRAN = ZoneInfo("Asia/Tehran")
PENDING_CREDIT = """EXISTS(SELECT 1 FROM bot_credit_requests r
    WHERE r.bot_id=u.bot_id AND r.chat_id=u.chat_id AND r.closed_at IS NULL)"""
USER_CREDIT_FIELDS = f"""
    (SELECT COALESCE(SUM(c.change), 0) FROM bot_credit_entries c
        WHERE c.bot_id=u.bot_id AND c.chat_id=u.chat_id) AS credit_balance,
    {PENDING_CREDIT} AS credit_requested
"""

class DemoStage(IntEnum):
    SAMPLE_SENT = 1
    TRIAL_SELECTED = 2
    PHOTO_ACCEPTED = 3
    RESULT_DELIVERED = 4


def local_date(timestamp):
    if timestamp is None:
        return "—"
    return datetime.fromtimestamp(timestamp, TEHRAN).strftime("%Y/%m/%d · %H:%M")


class AudienceStore:
    def __init__(self, database):
        self.database = str(database)
        with closing(self.db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bot_users (
                    bot_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    first_name TEXT NOT NULL DEFAULT '', last_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '', first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL, blocked INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (bot_id, chat_id)
                );
                CREATE INDEX IF NOT EXISTS users_joined ON bot_users(bot_id, first_seen);
                CREATE TABLE IF NOT EXISTS bot_user_deletions (
                    bot_id INTEGER NOT NULL,chat_id INTEGER NOT NULL,deleted_at REAL NOT NULL,
                    PRIMARY KEY(bot_id,chat_id)
                );
                CREATE TABLE IF NOT EXISTS message_jobs (
                    id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL,
                    bot_id INTEGER NOT NULL, audience TEXT NOT NULL, text TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS message_deliveries (
                    job_id TEXT NOT NULL, chat_id INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL, retry_at REAL NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(job_id, chat_id)
                );
                CREATE INDEX IF NOT EXISTS delivery_queue ON message_deliveries(state, retry_at);
            """)
            db.execute("BEGIN IMMEDIATE")
            for table in ("bot_users", "bot_user_deletions"):
                fields = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                if "last_message_id" not in fields:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN last_message_id INTEGER NOT NULL DEFAULT 0")
                if table == "bot_users" and "menu_step" not in fields:
                    db.execute("ALTER TABLE bot_users ADD COLUMN menu_step TEXT NOT NULL DEFAULT ''")
                if table == "bot_users" and "demo_stage" not in fields:
                    db.execute("ALTER TABLE bot_users ADD COLUMN demo_stage INTEGER NOT NULL DEFAULT 0")
            columns={row["name"] for row in db.execute("PRAGMA table_info(message_deliveries)")}
            for column in ("recipient_first_name","recipient_last_name","recipient_username"):
                if column not in columns:
                    db.execute(f"ALTER TABLE message_deliveries ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
            if "cancel_requested" not in columns:
                db.execute("ALTER TABLE message_deliveries ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            db.commit()

        self.credits = CreditStore(self.db)

    def db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def record(self, bot_id, message, starting=False):
        chat = message.get("chat", {})
        sender = message.get("from") or chat
        if not bot_id or chat.get("type") != "private" or sender.get("is_bot"):
            return
        chat_id = chat.get("id")
        if not isinstance(chat_id, int) or sender.get("id", chat_id) != chat_id:
            return
        stamp = message.get("date", time.time())
        if not isinstance(stamp, (int, float)) or stamp <= 0:
            stamp = time.time()
        message_id = message.get("message_id", 0)
        if not isinstance(message_id, int) or message_id < 0:
            message_id = 0
        names = tuple(str(sender.get(field) or "")[:256] for field in ("first_name", "last_name", "username"))
        with closing(self.db()) as db:
            db.execute("BEGIN IMMEDIATE")
            deleted=db.execute("SELECT deleted_at,last_message_id FROM bot_user_deletions WHERE bot_id=? AND chat_id=?",(bot_id,chat_id)).fetchone()
            if deleted:
                known_replay = message_id > 0 and message_id <= deleted["last_message_id"]
                # Telegram dates have whole-second precision; a fresh /start in
                # the deletion second must not be rejected by fractional server time.
                stale = int(stamp) < int(deleted["deleted_at"]) if starting else stamp <= deleted["deleted_at"]
                if known_replay or stale:
                    return False
            if starting:
                new_user = not deleted and not db.execute(
                    "SELECT 1 FROM bot_users WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)
                ).fetchone()
                db.execute("""INSERT INTO bot_users (bot_id, chat_id, first_name, last_name, username, first_seen, last_seen,last_message_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(bot_id, chat_id) DO UPDATE SET
                    first_name=excluded.first_name, last_name=excluded.last_name, username=excluded.username,
                    last_seen=MAX(bot_users.last_seen, excluded.last_seen),
                    last_message_id=MAX(bot_users.last_message_id,excluded.last_message_id), blocked=0""",
                           (bot_id, chat_id, *names, stamp, stamp, message_id))
                if new_user:
                    self.credits.grant_starting(db, bot_id, chat_id)
            else:
                db.execute("""UPDATE bot_users SET first_name=?, last_name=?, username=?,
                    last_seen=MAX(last_seen, ?), last_message_id=MAX(last_message_id,?), blocked=0
                    WHERE bot_id=? AND chat_id=?""", (*names, stamp, message_id, bot_id, chat_id))
            db.commit()
            return True

    def menu_step(self, bot_id, chat_id):
        with closing(self.db()) as db:
            row = db.execute("SELECT menu_step FROM bot_users WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone()
        return row['menu_step'] if row else ''

    def set_menu_step(self, bot_id, chat_id, step):
        with closing(self.db()) as db, db:
            db.execute("UPDATE bot_users SET menu_step=? WHERE bot_id=? AND chat_id=?", (step, bot_id, chat_id))

    @staticmethod
    def advance_demo_stage(db, bot_id, chat_id, stage):
        # Count each person once and require the preceding step in the same funnel.
        db.execute("UPDATE bot_users SET demo_stage=? WHERE bot_id=? AND chat_id=? AND demo_stage=?",
                   (stage, bot_id, chat_id, stage - 1))

    def track_demo_stage(self, bot_id, chat_id, stage):
        with closing(self.db()) as db, db:
            self.advance_demo_stage(db, bot_id, chat_id, stage)

    def demo_counts(self, bot_id):
        counts = ", ".join("COALESCE(SUM(demo_stage>=?), 0)" for _ in DemoStage)
        with closing(self.db()) as db:
            return tuple(db.execute(f"SELECT {counts} FROM bot_users WHERE bot_id=?",
                                    (*DemoStage, bot_id)).fetchone())

    def blocked(self, bot_id, chat_id, value=True):
        with closing(self.db()) as db:
            db.execute("UPDATE bot_users SET blocked=? WHERE bot_id=? AND chat_id=?", (int(value), bot_id, chat_id))
            db.commit()

    @staticmethod
    def today_bounds(now=None):
        today = datetime.fromtimestamp(now if now is not None else time.time(), TEHRAN).replace(hour=0, minute=0, second=0, microsecond=0)
        return today.timestamp(), (today + timedelta(days=1)).timestamp()

    def stats(self, bot_id, now=None):
        start, end = self.today_bounds(now)
        with closing(self.db()) as db:
            row = db.execute(f"""SELECT COUNT(*) AS total,
                COALESCE(SUM(first_seen >= ? AND first_seen < ?), 0) AS today,
                COALESCE(SUM(blocked=0), 0) AS reachable,
                COALESCE(SUM({PENDING_CREDIT}), 0) AS credit_requests
                FROM bot_users u WHERE bot_id=?""", (start, end, bot_id)).fetchone()
            return dict(row)

    def user(self, bot_id, chat_id):
        with closing(self.db()) as db:
            row = db.execute(f"SELECT u.*, {USER_CREDIT_FIELDS} FROM bot_users u WHERE bot_id=? AND chat_id=?",
                             (bot_id, chat_id)).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _deletion_scope(db,bot_id,chat_id=None):
        where,args="bot_id=?",[bot_id]
        if chat_id is not None:
            where+=" AND chat_id=?"
            args.append(chat_id)
        rows=db.execute(f"SELECT * FROM bot_users WHERE {where} ORDER BY chat_id",args).fetchall()
        digest=hashlib.sha256()
        digest.update(str(bot_id).encode())
        for row in rows:
            digest.update(f";{row['chat_id']}:{row['first_seen']!r}".encode())
        return rows,digest.hexdigest(),where,args

    def deletion_preview(self,bot_id,chat_id=None):
        with closing(self.db()) as db:
            rows,fingerprint,_,_=self._deletion_scope(db,bot_id,chat_id)
            where,args="u.bot_id=?",[bot_id]
            if chat_id is not None:
                where+=" AND u.chat_id=?"
                args.append(chat_id)
            counts=db.execute(f"""SELECT COALESCE(SUM(d.state='pending'),0) pending,
                COALESCE(SUM(d.state='sending'),0) sending FROM message_deliveries d
                JOIN message_jobs j ON j.id=d.job_id JOIN bot_users u ON u.bot_id=j.bot_id AND u.chat_id=d.chat_id
                WHERE {where}""",args).fetchone()
            return {"count":len(rows),"fingerprint":fingerprint,"pending":counts["pending"],"sending":counts["sending"],
                    "user":dict(rows[0]) if chat_id is not None and rows else None}

    def delete_users(self,bot_id,fingerprint,chat_id=None):
        with closing(self.db()) as db:
            db.execute("BEGIN IMMEDIATE")
            rows,current,where,args=self._deletion_scope(db,bot_id,chat_id)
            if not secrets.compare_digest(current,fingerprint):
                raise BotError("فهرست کاربران تغییر کرده است. صفحه تأیید حذف را دوباره باز کنید.")
            deleted_at=time.time()
            db.executemany("""INSERT INTO bot_user_deletions (bot_id,chat_id,deleted_at,last_message_id) VALUES (?,?,?,?)
                ON CONFLICT(bot_id,chat_id) DO UPDATE SET deleted_at=excluded.deleted_at,
                    last_message_id=MAX(bot_user_deletions.last_message_id,excluded.last_message_id)""",
                           [(bot_id,row["chat_id"],deleted_at,row["last_message_id"]) for row in rows])
            # Keep the names attached to old delivery reports before removing profiles.
            db.executemany("""UPDATE message_deliveries SET recipient_first_name=?,recipient_last_name=?,recipient_username=?
                WHERE chat_id=? AND job_id IN (SELECT id FROM message_jobs WHERE bot_id=?)""",
                           [(row["first_name"],row["last_name"],row["username"],row["chat_id"],bot_id) for row in rows])
            db.execute(f"""UPDATE message_deliveries SET cancel_requested=1
                WHERE state IN ('pending','sending') AND job_id IN (SELECT id FROM message_jobs WHERE bot_id=?)
                AND chat_id IN (SELECT chat_id FROM bot_users WHERE {where})""",(bot_id,*args))
            db.execute(f"""UPDATE message_deliveries SET state='cancelled',error='کاربر از فهرست حذف شد.',updated_at=?
                WHERE state='pending' AND job_id IN (SELECT id FROM message_jobs WHERE bot_id=?)
                AND chat_id IN (SELECT chat_id FROM bot_users WHERE {where})""",(time.time(),bot_id,*args))
            db.execute(f"""UPDATE bot_credit_requests SET closed_at=? WHERE bot_id=? AND closed_at IS NULL
                AND chat_id IN (SELECT chat_id FROM bot_users WHERE {where})""", (deleted_at, bot_id, *args))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_image_requests'").fetchone():
                db.execute(f"""DELETE FROM bot_image_choices WHERE {where}""", args)
                db.execute(f"""UPDATE bot_image_requests SET state='rejected', image=NULL, error='کاربر از فهرست حذف شد.'
                    WHERE {where} AND state IN ('input','queued','generating','output')""", args)
            deleted=db.execute(f"DELETE FROM bot_users WHERE {where}",args).rowcount
            db.commit()
            return deleted

    def users(self, bot_id, query="", today=False, page=1, requested=False):
        where, args = "bot_id=?", [bot_id]
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += " AND (first_name LIKE ? ESCAPE '\\' OR last_name LIKE ? ESCAPE '\\' OR username LIKE ? ESCAPE '\\' OR CAST(chat_id AS TEXT) LIKE ? ESCAPE '\\')"
            args += [f"%{escaped}%"] * 4
        if today:
            start, end = self.today_bounds()
            where += " AND first_seen>=? AND first_seen<?"
            args += [start, end]
        if requested:
            where += f" AND {PENDING_CREDIT}"
        with closing(self.db()) as db:
            total = db.execute(f"SELECT COUNT(*) FROM bot_users u WHERE {where}", args).fetchone()[0]
            pages = max(1, (total + 24) // 25)
            page = max(1, min(page, pages))
            rows = db.execute(f"""SELECT u.*, {USER_CREDIT_FIELDS} FROM bot_users u WHERE {where}
                ORDER BY first_seen DESC, chat_id LIMIT 25 OFFSET ?""", (*args, (page-1)*25)).fetchall()
            return {"rows": [dict(row) for row in rows], "total": total, "page": page, "pages": pages}

    def jobs(self, bot_id):
        with closing(self.db()) as db:
            ids = db.execute("SELECT id FROM message_jobs WHERE bot_id=? ORDER BY created_at DESC LIMIT 8", (bot_id,)).fetchall()
        return [self.job(row["id"], bot_id) for row in ids]

    def job(self, job_id, bot_id):
        with closing(self.db()) as db:
            row = db.execute("SELECT * FROM message_jobs WHERE id=? AND bot_id=?", (job_id, bot_id)).fetchone()
            if not row:
                return None
            job = dict(row)
            counts = {state: 0 for state in ("pending", "sending", "sent", "failed", "unknown", "cancelled")}
            counts.update({item["state"]: item["n"] for item in db.execute("SELECT state, COUNT(*) n FROM message_deliveries WHERE job_id=? GROUP BY state", (job_id,))})
            job.update(counts)
            job["total"] = sum(counts.values())
            job["done"] = not (job["pending"] or job["sending"])
            return job

    def deliveries(self, job_id):
        with closing(self.db()) as db:
            return [dict(row) for row in db.execute("""SELECT d.*,
                COALESCE(NULLIF(d.recipient_first_name,''),u.first_name) first_name,
                COALESCE(NULLIF(d.recipient_last_name,''),u.last_name) last_name,
                COALESCE(NULLIF(d.recipient_username,''),u.username) username
                FROM message_deliveries d JOIN message_jobs j ON j.id=d.job_id
                LEFT JOIN bot_users u ON u.bot_id=j.bot_id AND u.chat_id=d.chat_id
                WHERE d.job_id=? ORDER BY d.updated_at DESC LIMIT 100""", (job_id,))]

    def job_coverage(self, job_id, bot_id):
        """Compare current users with this send's fixed recipient list."""
        with closing(self.db()) as db:
            return dict(db.execute("""SELECT COUNT(*) AS current_total,
                COALESCE(SUM(NOT EXISTS(SELECT 1 FROM message_deliveries d
                    WHERE d.job_id=? AND d.chat_id=u.chat_id)),0) AS outside_job
                FROM bot_users u WHERE u.bot_id=?""",(job_id,bot_id)).fetchone())


class MessageQueue:
    def __init__(self, store, client_for_bot, interval=.08, *, background_allowed=True):
        self.store, self.client_for_bot, self.interval = store, client_for_bot, interval
        self.background_allowed = background_allowed
        self.lock_path = Path(store.database).with_suffix(".outbox.lock")
        self._thread = None
        self._stop = threading.Event()
        self._mutex = threading.Lock()

    def enqueue(self, bot_id, audience, chat_id, text, request_key):
        text = text.replace("\r\n", "\n").strip()
        if not text or len(text) > 4096:
            raise BotError("پیام باید بین ۱ تا ۴۰۹۶ نویسه باشد.")
        if audience not in {"all", "single"} or not re.fullmatch(r"[a-f0-9]{32}", request_key):
            raise BotError("فرم ارسال معتبر نیست. صفحه را تازه کنید.")
        self.client_for_bot(bot_id)  # Validate configuration without sending a message.
        with closing(self.store.db()) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id, bot_id FROM message_jobs WHERE request_key=?", (request_key,)).fetchone()
            if existing:
                if existing["bot_id"] != bot_id:
                    raise BotError("ربات تغییر کرده است. صفحه را تازه کنید.")
                return existing["id"]
            if audience == "all":
                recipients = db.execute("SELECT chat_id,first_name,last_name,username FROM bot_users WHERE bot_id=? AND blocked=0", (bot_id,)).fetchall()
            else:
                recipients = db.execute("SELECT chat_id,first_name,last_name,username FROM bot_users WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchall()
            if not recipients:
                raise BotError("کاربری برای ارسال پیدا نشد. کاربران باید ابتدا ربات را Start کنند.")
            job_id = self._insert_job(db, bot_id, audience, recipients, text, request_key)
            db.commit()
        self.start()
        return job_id

    @staticmethod
    def _insert_job(db, bot_id, audience, recipients, text, request_key):
        job_id, now = uuid.uuid4().hex, time.time()
        db.execute("INSERT INTO message_jobs VALUES (?, ?, ?, ?, ?, ?)", (job_id, request_key, bot_id, audience, text, now))
        db.executemany("""INSERT INTO message_deliveries
            (job_id,chat_id,updated_at,recipient_first_name,recipient_last_name,recipient_username) VALUES (?,?,?,?,?,?)""",
                       [(job_id, row["chat_id"], now, row["first_name"], row["last_name"], row["username"]) for row in recipients])
        return job_id

    def enqueue_receipt(self, db, bot_id, chat_id, text, order_id):
        """Keep payment confirmation in the caller's transaction."""
        recipients = db.execute("""SELECT chat_id, first_name, last_name, username
            FROM bot_users WHERE bot_id=? AND chat_id=?""", (bot_id, chat_id)).fetchall()
        if recipients:
            self._insert_job(db, bot_id, "single", recipients, text, f"sep:{order_id}")

    def start(self):
        if not self.background_allowed:
            return
        with self._mutex:
            if self._thread and self._thread.is_alive():
                return
            try:
                lock = WorkerLock(self.lock_path)
            except BotError:
                return  # Another process owns the shared queue.
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, args=(lock,), daemon=True, name="bomia-outbox")
            try:
                self._thread.start()
            except Exception:
                lock.close()
                raise

    def shutdown(self):
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=18)

    def _finish(self, item, state, error="", retry_at=0):
        with closing(self.store.db()) as db:
            if state=="pending":
                db.execute("""UPDATE message_deliveries SET state=CASE WHEN cancel_requested THEN 'cancelled' ELSE 'pending' END,
                    error=CASE WHEN cancel_requested THEN 'کاربر از فهرست حذف شد.' ELSE ? END, updated_at=?,retry_at=?
                    WHERE job_id=? AND chat_id=? AND state!='cancelled'""",(error,time.time(),retry_at,item["job_id"],item["chat_id"]))
            else:
                db.execute("""UPDATE message_deliveries SET state=?, error=?, updated_at=?, retry_at=?
                    WHERE job_id=? AND chat_id=? AND state!='cancelled'""", (state, error, time.time(), retry_at, item["job_id"], item["chat_id"]))
            db.commit()

    def _run(self, lock):
        try:
            with closing(self.store.db()) as db:
                # A crash can happen after Telegram accepts a message; don't resend it blindly.
                db.execute("UPDATE message_deliveries SET state='unknown', error='نتیجه ارسال قبل از بسته‌شدن برنامه مشخص نشد.' WHERE state='sending'")
                db.commit()
            while not self._stop.is_set():
                with closing(self.store.db()) as db:
                    item = db.execute("""SELECT d.*, j.bot_id, j.text FROM message_deliveries d
                        JOIN message_jobs j ON j.id=d.job_id WHERE d.state='pending' AND d.retry_at<=?
                        ORDER BY j.created_at, d.chat_id LIMIT 1""", (time.time(),)).fetchone()
                    if item:
                        item = dict(item)
                        # Pace repeat direct messages to the same private chat.
                        latest = db.execute("""SELECT MAX(d.updated_at) FROM message_deliveries d JOIN message_jobs j ON j.id=d.job_id
                            WHERE j.bot_id=? AND d.chat_id=? AND d.state='sent'""", (item["bot_id"], item["chat_id"])).fetchone()[0]
                        wait = max(0, 1.1 - (time.time() - latest)) if latest else 0
                    else:
                        wait = 0
                if not item:
                    self._stop.wait(.3)
                    continue
                if wait and self._stop.wait(wait):
                    break
                try:
                    client = self.client_for_bot(item["bot_id"])
                except BotError as error:
                    self._finish(item, "failed", str(error))
                    continue
                with closing(self.store.db()) as db:
                    claimed=db.execute("UPDATE message_deliveries SET state='sending', attempts=attempts+1 WHERE job_id=? AND chat_id=? AND state='pending' AND cancel_requested=0", (item["job_id"], item["chat_id"])).rowcount
                    db.commit()
                if not claimed:
                    continue  # An admin may have deleted this queued recipient.
                try:
                    client.call("sendMessage", chat_id=item["chat_id"], text=item["text"])
                except BotError as error:
                    if error.code == 429 and item["attempts"] < 5:
                        retry = max(1, min(float(error.retry_after or 3), 3600))
                        if self.store.user(item["bot_id"],item["chat_id"]) is None:
                            self._finish(item,"cancelled","کاربر از فهرست حذف شد.")
                        else:
                            self._finish(item, "pending", "در انتظار رفع محدودیت تلگرام", time.time()+retry)
                            self._stop.wait(retry)
                    else:
                        uncertain = error.code == 0 or error.code >= 500
                        self._finish(item, "unknown" if uncertain else "failed", str(error))
                        if error.code == 403:
                            self.store.blocked(item["bot_id"], item["chat_id"])
                except Exception:
                    self._finish(item, "unknown", "نتیجه ارسال مشخص نشد؛ برای جلوگیری از تکرار، خودکار ارسال نمی‌شود.")
                else:
                    self._finish(item, "sent")
                    self.store.blocked(item["bot_id"], item["chat_id"], False)
                self._stop.wait(self.interval)
        finally:
            lock.close()
