"""Queue private website images through the existing image safety and generation pipeline."""
import logging
import sqlite3
import time
from contextlib import closing

from bot_common import BotError
from bot_credits import CreditStore, IMAGE_CREDIT_COST
from customer_credits import WEBSITE_WALLET, account_wallet, customer_balance
from image_requests import REQUEST_PRUNE_INTERVAL, REQUEST_TTL

STUDIO_UPLOAD_LIMIT_MB = 8
STUDIO_MAX_UPLOAD_BYTES = STUDIO_UPLOAD_LIMIT_MB * 1024 * 1024
JOB_LABELS = {"queued": "در صف ساخت", "generating": "در حال ساخت", "ready": "آماده دانلود", "failed": "ناموفق"}
VISIBLE_JOBS = "(state='ready' OR COALESCE(finished_at, created_at)>?)"


class WebImages:
    def __init__(self, image_requests):
        self.pipeline = image_requests
        self.db = image_requests.bot._db
        self.next_prune = 0
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS web_image_jobs (
                    id TEXT PRIMARY KEY, account_id INTEGER NOT NULL, style TEXT NOT NULL,
                    prompt TEXT NOT NULL, state TEXT NOT NULL, image BLOB,
                    created_at REAL NOT NULL, finished_at REAL, error TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS web_image_owner ON web_image_jobs(account_id, created_at);
                CREATE INDEX IF NOT EXISTS web_image_queue ON web_image_jobs(state, created_at);
                CREATE INDEX IF NOT EXISTS web_image_expiry ON web_image_jobs(COALESCE(finished_at, created_at))
                    WHERE state NOT IN ('generating','ready');
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {column['name'] for column in db.execute("PRAGMA table_info(web_image_jobs)")}
            if "telegram_alert" not in columns:
                db.execute("ALTER TABLE web_image_jobs ADD COLUMN telegram_alert INTEGER NOT NULL DEFAULT 0")

    def balance(self, account_id):
        return customer_balance(self.db, account_id)

    def styles(self):
        menu = self.pipeline.bot.menu
        categories = menu.all_categories()
        parents = {row["id"]: row for row in categories}
        return [
            {"id": item["id"], "title": item["title"], "label": menu.label(item),
             "group_id": item["parent_id"], "group": menu.label(parents[item["parent_id"]])}
            for item in categories if item["generation_prompt"] and not item.get("shortcut_target_id")
            and menu.generation_option(item["id"])
        ]

    def submit(self, account_id, job_id, category_id, upload):
        if self.job(account_id, job_id):
            return
        option = self.pipeline.bot.menu.generation_option(category_id)
        if not option:
            raise BotError("یک سبک در دسترس انتخاب کنید.", 400)
        if self.balance(account_id) < IMAGE_CREDIT_COST:
            raise BotError("اعتبار کافی نیست.", 409)
        if not upload or not upload.filename:
            raise BotError("عکس خود را انتخاب کنید.", 400)
        clean = self.pipeline.validate_source(upload, isolated=True, max_upload_bytes=STUDIO_MAX_UPLOAD_BYTES)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            account_wallet(db, account_id)
            existing = db.execute("SELECT account_id FROM web_image_jobs WHERE id=?", (job_id,)).fetchone()
            if existing:
                if existing["account_id"] == account_id:
                    return
                raise BotError("درخواست معتبر نیست. صفحه را تازه‌سازی کنید.", 400)
            pending = db.execute("""SELECT COUNT(*), COALESCE(SUM(account_id=?), 0) FROM web_image_jobs
                WHERE state IN ('queued','generating') AND created_at>?""", (account_id, time.time() - REQUEST_TTL)).fetchone()
            if pending[1]:
                raise BotError("یک تصویر در حال ساخت است. منتظر نتیجه بمانید.", 409)
            if pending[0] >= 30:
                raise BotError("صف ساخت تصویر پر است. کمی بعد دوباره تلاش کنید.", 429)
            db.execute("""INSERT INTO web_image_jobs(id, account_id, style, prompt, state, image, created_at, telegram_alert)
                VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)""",
                       (job_id, account_id, option["title"], option["generation_prompt"], clean, time.time(),
                        int(self.pipeline.bot.activity_alerts is not None)))

    def job(self, account_id, job_id):
        with closing(self.db()) as db:
            return db.execute(f"""SELECT id, style, prompt, state, created_at, error FROM web_image_jobs
                WHERE account_id=? AND id=? AND {VISIBLE_JOBS}""",
                              (account_id, job_id, time.time() - REQUEST_TTL)).fetchone()

    def recent(self, account_id, *, limit=6, offset=0):
        with closing(self.db()) as db:
            return db.execute(f"""SELECT id, style, state FROM web_image_jobs
                WHERE account_id=? AND {VISIBLE_JOBS}
                ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?""",
                              (account_id, time.time() - REQUEST_TTL, limit, offset)).fetchall()

    def previous_results(self, account_id, job_id, *, limit=12):
        with closing(self.db()) as db:
            return db.execute("""SELECT id, style FROM web_image_jobs
                WHERE account_id=? AND id<>? AND state='ready' AND image IS NOT NULL
                ORDER BY created_at DESC, id DESC LIMIT ?""", (account_id, job_id, limit)).fetchall()

    def result(self, account_id, job_id):
        with closing(self.db()) as db:
            row = db.execute("""SELECT image FROM web_image_jobs WHERE account_id=? AND id=?
                AND state='ready'""", (account_id, job_id)).fetchone()
            return row["image"] if row else None

    def kick(self):
        with closing(self.db()) as db, db:
            if time.monotonic() >= self.next_prune:
                db.execute("""DELETE FROM web_image_jobs WHERE state NOT IN ('generating','ready')
                    AND COALESCE(finished_at, created_at)<=?""", (time.time() - REQUEST_TTL,))
                self.next_prune = time.monotonic() + REQUEST_PRUNE_INTERVAL
            pending = db.execute("SELECT 1 FROM web_image_jobs WHERE state IN ('queued','generating') LIMIT 1").fetchone()
        if pending and self.pipeline.available:
            self.pipeline.start_worker(self.pipeline.generation_lock, self._work, "bomia-website-image")

    def _work(self, lock):
        with lock:
            # Holding the shared lock proves no previous generator is still using these uploads.
            with closing(self.db()) as db, db:
                db.execute("""UPDATE web_image_jobs SET state='failed', image=NULL, finished_at=?,
                    error='ساخت تصویر متوقف شد. دوباره تلاش کنید.' WHERE state='generating'""", (time.time(),))
            while True:
                with closing(self.db()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    job = db.execute("""SELECT * FROM web_image_jobs WHERE state='queued' AND created_at>?
                        ORDER BY created_at, id LIMIT 1""", (time.time() - REQUEST_TTL,)).fetchone()
                    if not job:
                        return
                    db.execute("UPDATE web_image_jobs SET state='generating' WHERE id=?", (job["id"],))
                self._generate(job)

    def _generate(self, job):
        try:
            result = self.pipeline.generate_result(job["image"], job["prompt"])
            with closing(self.db()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT account_id FROM web_image_jobs WHERE id=? AND state='generating'",
                                     (job["id"],)).fetchone()
                if not current:
                    return
                wallet = account_wallet(db, current["account_id"])
                if wallet[0] == WEBSITE_WALLET:
                    CreditStore.grant_starting(db, *wallet)
                CreditStore.charge_web(db, *wallet, job["id"])
                db.execute("UPDATE web_image_jobs SET state='ready', image=?, finished_at=? WHERE id=?",
                           (result, time.time(), job["id"]))
                alerts = self.pipeline.bot.activity_alerts
                if alerts and job["telegram_alert"]:
                    alerts.enqueue_generation(db, job_id=job["id"], style=job["style"], source=job["image"], result=result,
                                              account_id=current["account_id"],
                                              telegram_id=wallet[1] if wallet[0] != WEBSITE_WALLET else None)
        except (BotError, OSError, ValueError, sqlite3.Error) as error:
            # Do not expose model or worker details in a customer-visible status page.
            message = "اعتبار کافی نیست." if isinstance(error, BotError) and error.code == 409 else "ساخت یا بررسی تصویر کامل نشد."
            if isinstance(error, sqlite3.Error):
                logging.getLogger(__name__).exception("Could not complete a website image job")
            with closing(self.db()) as db, db:
                db.execute("""UPDATE web_image_jobs SET state='failed', image=NULL, finished_at=?, error=?
                    WHERE id=? AND state='generating'""", (time.time(), message, job["id"]))
