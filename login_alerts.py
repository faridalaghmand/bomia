"""Deliver Bomia activity alerts through a dedicated Telegram bot."""

import json
import logging
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from bot_common import BotError
from image_requests import telegram_photo


LOGIN_ALERTS_CONFIG = "customer-login-telegram.json"
METHODS = {"sms": "پیامک", "telegram": "تلگرام"}
ALERT_TTL = 24 * 60 * 60
ALBUM_TIMEOUT = 20
TEHRAN = ZoneInfo("Asia/Tehran")
LOGGER = logging.getLogger(__name__)


def _read_destination(database):
    try:
        data = json.loads(Path(database).with_name(LOGIN_ALERTS_CONFIG).read_text(encoding="utf-8-sig"))
        token = data["bot_token"]
        chat = data["chat_id"]
        if (not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{20,200}", token)
                or type(chat) not in (str, int) or not re.fullmatch(r"-[1-9][0-9]{0,18}", str(chat))
                or int(chat) < -(2**63)):
            raise ValueError
        return token, int(chat)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        LOGGER.warning("Customer login alerts are unavailable. Check instance/%s.", LOGIN_ALERTS_CONFIG)
        return None


class LoginAlerts:
    def __init__(self, database, client, chat_id):
        self.database = database
        self.client = client
        self.chat_id = chat_id
        self._stop = threading.Event()
        self._thread = None
        with closing(self._connect()) as db, db:
            db.executescript("""CREATE TABLE IF NOT EXISTS telegram_activity_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                message TEXT NOT NULL, source_image BLOB, result_image BLOB, created_at REAL NOT NULL,
                due_at REAL NOT NULL, retries INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS telegram_activity_alerts_due
                ON telegram_activity_alerts(chat_id, due_at, id);
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {column["name"] for column in db.execute("PRAGMA table_info(telegram_activity_alerts)")}
            if "result_image" not in columns:
                db.execute("ALTER TABLE telegram_activity_alerts ADD COLUMN result_image BLOB")

    @classmethod
    def from_file(cls, database, client_factory):
        destination = _read_destination(database)
        if destination is None:
            return None
        token, chat_id = destination
        try:
            return cls(database, client_factory(token), chat_id)
        except sqlite3.Error:
            LOGGER.warning("Customer login alerts are unavailable. Check instance/%s.", LOGIN_ALERTS_CONFIG)
            return None

    def _connect(self, timeout=5):
        db = sqlite3.connect(self.database, timeout=timeout)
        db.row_factory = sqlite3.Row
        return db

    def enqueue(self, method, *, phone=None):
        message = f"بومیا | ورود موفق به حساب وب\nروش ورود با {METHODS[method]}"
        if phone:
            message += f"\nشمارهٔ موبایل: {phone}"
        try:
            with closing(self._connect(timeout=0.15)) as db, db:
                self._enqueue(db, message)
        except sqlite3.Error:
            LOGGER.warning("Could not queue a Telegram sign-in alert.")

    def enqueue_generation(self, db, *, job_id, style, source, result, telegram_id, account_id=None):
        channel = "وب‌سایت" if account_id is not None else "ربات تلگرام"
        identity = telegram_id if telegram_id is not None else "حساب تلگرام پیوند نخورده است"
        message = (f"بومیا | تصویر ساخته شد\nمسیر ساخت: {channel}\nسبک: {style}\n"
                   f"شناسهٔ تلگرام: {identity}\nشناسهٔ درخواست: {job_id}")
        if account_id is not None:
            message += f"\nشناسهٔ حساب بومیا: {account_id}"
        self._enqueue(db, message, source, result)

    def enqueue_payment(self, db, order, ref_id):
        amount = f"{order['amount_rials'] // 10:,}".replace(",", "٬")
        message = (f"بومیا | پرداخت موفق زرین‌پال\nمبلغ: {amount} تومان\nاعتبار اضافه‌شده: {order['credits']}\n"
                   f"شناسهٔ حساب بومیا: {order['account_id']}\nشناسهٔ سفارش: {order['id']}")
        if ref_id:
            message += f"\nشمارهٔ پیگیری زرین‌پال: {ref_id}"
        self._enqueue(db, message, strict=True)

    def _enqueue(self, db, message, source=None, result=None, *, strict=False):
        now = time.time()
        timestamp = datetime.fromtimestamp(now, TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
        try:
            db.execute("""INSERT INTO telegram_activity_alerts (chat_id,message,source_image,result_image,created_at,due_at)
                          SELECT ?,?,?,?,?,MAX(?,COALESCE(MAX(due_at),?)) FROM telegram_activity_alerts
                          WHERE chat_id=?""", (self.chat_id, f"{message}\nزمان تهران {timestamp}", source, result,
                                                now, now, now, self.chat_id))
        except sqlite3.Error:
            if strict:
                raise
            LOGGER.warning("Could not queue a Telegram activity alert.")

    def start(self):
        self._thread = threading.Thread(target=self._run, name="bomia-customer-login-alerts", daemon=True)
        self._thread.start()

    def shutdown(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=ALBUM_TIMEOUT + 2)

    def _run(self):
        next_prune = 0
        while not self._stop.is_set():
            try:
                if time.monotonic() >= next_prune:
                    with closing(self._connect()) as db, db:
                        db.execute("DELETE FROM telegram_activity_alerts WHERE created_at<=? OR chat_id<>?",
                                   (time.time() - ALERT_TTL, self.chat_id))
                    next_prune = time.monotonic() + 60
                self.deliver_next()
            except sqlite3.Error:
                LOGGER.warning("Could not process the Telegram activity alert queue.")
            self._stop.wait(1)

    def deliver_next(self):
        now = time.time()
        with closing(self._connect()) as db, db:
            alert = db.execute("""SELECT * FROM telegram_activity_alerts WHERE chat_id=? AND due_at<=?
                                  AND created_at>? ORDER BY due_at,id LIMIT 1""",
                               (self.chat_id, now, now - ALERT_TTL)).fetchone()
            if not alert:
                return
            # Claim before calling Telegram. A lost response cannot trigger a duplicate alert.
            claimed = db.execute("DELETE FROM telegram_activity_alerts WHERE id=? AND due_at<=?",
                                 (alert["id"], now)).rowcount
        if not claimed:
            return
        try:
            if alert["result_image"] is not None:
                media = [
                    {"type": "photo", "media": "attach://input_photo",
                     "caption": alert["message"] + "\nعکس اول: ورودی · عکس دوم: نتیجهٔ بومیا"},
                    {"type": "photo", "media": "attach://result_photo"},
                ]
                self.client.call("sendMediaGroup", chat_id=self.chat_id, media=media, protect_content=False,
                                 input_photo=telegram_photo(alert["source_image"], max_ratio=20),
                                 result_photo=telegram_photo(alert["result_image"], max_ratio=20),
                                 request_timeout=ALBUM_TIMEOUT)
            elif alert["source_image"] is not None:
                self.client.call("sendPhoto", chat_id=self.chat_id, photo=telegram_photo(alert["source_image"], max_ratio=20),
                                 caption=alert["message"], protect_content=False, request_timeout=12)
            else:
                self.client.call("sendMessage", chat_id=self.chat_id, text=alert["message"],
                                 protect_content=False, request_timeout=5)
        except BotError as error:
            if error.code == 429 and alert["retries"] < 3:
                retry_at = time.time() + max(1, error.retry_after)
                with closing(self._connect()) as db, db:
                    db.execute("UPDATE telegram_activity_alerts SET due_at=? WHERE chat_id=? AND due_at<?",
                               (retry_at, self.chat_id, retry_at))
                    db.execute("""INSERT INTO telegram_activity_alerts
                                  (chat_id,message,source_image,result_image,created_at,due_at,retries)
                                  VALUES (?,?,?,?,?,?,?)""", (self.chat_id, alert["message"], alert["source_image"],
                                                             alert["result_image"], alert["created_at"], retry_at,
                                                             alert["retries"] + 1))
            else:
                LOGGER.warning("Could not deliver a Telegram activity alert (code %s).", error.code)
        except (OSError, ValueError):
            LOGGER.warning("Could not prepare a Telegram activity photo.")

