"""Telegram settings and one background polling worker for the local Flask app."""

import json
import re
import sqlite3
import threading
import time
import secrets
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet, InvalidToken
from bot_common import BotError, PhotoStyleRequired, WorkerLock, telegram_chat_action
from audience import AudienceStore, DemoStage, MessageQueue
from blog_locale import fa_digits
from bot_credits import IMAGE_CREDIT_COST
from bot_menu import CategoryMenu, CREATE_IMAGE_BUTTON, DEMO_MENU_ACTION, DEMO_TRY_ACTION, default_welcome
from category_images import CategoryImages, PhotoUpload
from gallery_examples import category_for_payload
from customer_auth import pairing_code
from greeting_cards import CARD_FORMATS, CARD_TEXT_PROMPT, YALDA_TITLE, format_keyboard


MENU_ACTION_WAIT = 0.3  # Give the status a head start without waiting on a slow Telegram request.
PHOTO_DOCUMENT_TYPES = {'image/jpeg', 'image/jpg', 'image/pjpeg', 'image/png', 'image/x-png', 'image/webp'}
USER_MESSAGE_CONTENT = {
    'text', 'rich_message', 'animation', 'audio', 'document', 'live_photo', 'paid_media', 'photo',
    'sticker', 'story', 'video', 'video_note', 'voice', 'widget', 'checklist', 'contact', 'dice', 'game',
    'poll', 'venue', 'location',
}
CREDIT_TOPUP_KEYBOARD = {'inline_keyboard': [[{'text': 'درخواست اعتبار', 'callback_data': 'credits:topup'}]]}
ONLINE_TOPUP_KEYBOARD = {"inline_keyboard": [[{"text": "➕ افزودن اعتبار", "callback_data": "credits:topup"}]]}


class TelegramClient:
    def __init__(self, token):
        self._token = token

    def download_photo(self, file_id, limit):
        details = self.call("getFile", file_id=file_id) or {}
        if not isinstance(details, dict):
            raise BotError("اطلاعات عکس از تلگرام دریافت نشد.")
        size = details.get("file_size", 0)
        if isinstance(size, int) and size > limit:
            raise BotError("حجم تصویر باید حداکثر ۵ مگابایت باشد.")
        path = details.get("file_path", "")
        if not isinstance(path, str) or not re.fullmatch(
            r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)", path, re.IGNORECASE
        ):
            raise BotError("تصویر باید در قالب JPG، PNG یا WebP باشد.")
        try:
            with urlopen(f"https://api.telegram.org/file/bot{self._token}/{path}", timeout=15) as response:
                data = response.read(limit + 1)
        except (URLError, OSError, ValueError):
            raise BotError("عکس از تلگرام دریافت نشد. کمی بعد دوباره آن را بفرستید.") from None
        if len(data) > limit:
            raise BotError("حجم تصویر باید حداکثر ۵ مگابایت باشد.")
        return data, path.rsplit(".", 1)[1].lower()

    def call(self, method, *, request_timeout=None, **payload):
        if any(isinstance(value, PhotoUpload) for value in payload.values()):
            boundary="bomia-"+secrets.token_hex(16)
            parts=[]
            for key,value in payload.items():
                if isinstance(value, PhotoUpload):
                    header = (f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="preview.jpg"\r\n'
                              'Content-Type: image/jpeg\r\n\r\n')
                    parts.append(header.encode() + value.data + b"\r\n")
                else:
                    text=json.dumps(value,ensure_ascii=False) if isinstance(value,(dict,list,bool)) else str(value)
                    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{text}\r\n'.encode())
            parts.append(f"--{boundary}--\r\n".encode())
            data=b"".join(parts)
            content_type="multipart/form-data; boundary="+boundary
        else:
            data=json.dumps(payload).encode("utf-8")
            content_type="application/json"
        request = Request(
            f"https://api.telegram.org/bot{self._token}/{method}",
            data=data,
            headers={"Content-Type": content_type},
            method="POST",
        )
        timeout = request_timeout
        if timeout is None:
            timeout = 2 if method in {"sendChatAction", "answerCallbackQuery"} else 15
        try:
            try:
                with urlopen(request, timeout=timeout) as response:
                    result = json.loads(response.read(2 * 1024 * 1024))
            except HTTPError as error:
                with error:
                    result = json.loads(error.read(64 * 1024))
        except (URLError, OSError, ValueError):
            raise BotError("ارتباط با تلگرام برقرار نشد. اینترنت یا پراکسی سیستم را بررسی کنید.") from None
        if not isinstance(result, dict):
            raise BotError("پاسخ نامعتبر از تلگرام دریافت شد.")
        if not result.get("ok"):
            code = result.get("error_code", 0)
            messages = {
                401: "توکن ربات معتبر نیست یا لغو شده است.",
                404: "توکن ربات معتبر نیست.",
                403: "کاربر ربات را مسدود کرده یا اجازه دریافت پیام ندارد.",
                409: "ربات در برنامه دیگری فعال است یا وب‌هوک دارد. ابتدا آن اتصال را متوقف کنید.",
                429: "محدودیت درخواست تلگرام؛ کمی بعد دوباره تلاش کنید.",
            }
            raise BotError(messages.get(code, "تلگرام درخواست را نپذیرفت. تنظیمات را بررسی کنید."), code,
                           result.get("parameters", {}).get("retry_after", 0))
        return result.get("result")


class BotService:
    ACTIVE_STATES = {"starting", "running", "reconnecting", "stopping"}
    LABELS = {"unconfigured": "تنظیم نشده", "stopped": "متوقف", "starting": "در حال راه‌اندازی",
              "running": "در حال اجرا", "reconnecting": "تلاش برای اتصال", "stopping": "در حال توقف", "error": "خطای اتصال"}

    def __init__(self, database, client_factory=TelegramClient, *, run_allowed=True, background_allowed=True):
        self.database = str(Path(database).resolve())
        self.run_allowed = run_allowed
        self.background_allowed = background_allowed
        self.identity_guard = lambda bot_id: None
        self.key_path = Path(self.database).with_suffix(".bot.key")
        self.lock_path = Path(self.database).with_suffix(".bot.lock")
        self.settings_lock_path = Path(self.database).with_suffix(".bot-settings.lock")
        self.client_factory = client_factory
        self._thread = None
        self._stop = threading.Event()
        self._mutex = threading.Lock()
        self._resume_attempted = False
        with closing(self._db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bot_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    token_ciphertext TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    bot_id INTEGER,
                    update_offset INTEGER NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO bot_settings (id) VALUES (1);
                CREATE TABLE IF NOT EXISTS bot_runtime (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    should_run INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'stopped',
                    last_error TEXT NOT NULL DEFAULT '',
                    last_success REAL
                );
                INSERT OR IGNORE INTO bot_runtime (id) VALUES (1);
            """)
            # Upgrade existing installations without replacing accounts or tokens.
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(bot_settings)")}
            for column, definition in {
                "description": "TEXT NOT NULL DEFAULT ''",
                "welcome_message": "TEXT NOT NULL DEFAULT ''",
                "messages_configured": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if column not in columns:
                    db.execute(f"ALTER TABLE bot_settings ADD COLUMN {column} {definition}")
            runtime_columns = {row["name"] for row in db.execute("PRAGMA table_info(bot_runtime)")}
            if "enabled" not in runtime_columns:
                db.execute("ALTER TABLE bot_runtime ADD COLUMN enabled INTEGER NOT NULL DEFAULT 0")
                db.execute("UPDATE bot_runtime SET enabled=should_run")
            db.commit()

        self.audience = AudienceStore(self.database)
        self.messenger = MessageQueue(self.audience, self._messaging_client, background_allowed=background_allowed)
        self.menu = CategoryMenu(self.database)
        self.images = CategoryImages(self.database)
        self.image_requests = None
        self.activity_alerts = None
        self.sep_payments = None
        self.zarinpal_payments = None
        self.customer_accounts = None
        # Upgrade only the previous built-in/sample greeting; keep custom prose.
        settings = self._settings()
        old_default = f"سلام! به {settings['display_name'] or 'بومیا'} خوش آمدید.\nربات فعال است و قابلیت‌های جدید به‌زودی اضافه می‌شوند."
        old_sample = "سلام! به بومیا خوش آمدید 👋\n\nبرای آشنایی با ربات، دکمه «راهنما» را بزنید."
        old_menu_welcome = (f"سلام! به {settings['display_name'] or 'بومیا'} خوش اومدی 👋\n\n"
                            "هر عکس می‌تونه شروع یک داستان تازه باشه؛ اینجا با هم برای قاب بعدی‌ات ایده پیدا می‌کنیم. 🎨\n\n"
                            "از دسته‌های پایین شروع کن و حال‌وهوایی رو که دوست داری انتخاب کن. ✨")
        if settings["welcome_message"] in {old_default, old_sample, old_menu_welcome}:
            with closing(self._db()) as db:
                db.execute("UPDATE bot_settings SET welcome_message='' WHERE id=1")
                db.commit()

    def _messaging_client(self, expected_bot_id):
        self._require_execution()
        settings = self._settings()
        if not expected_bot_id or settings["bot_id"] != expected_bot_id:
            raise BotError("ربات انتخاب‌شده تغییر کرده است. صفحه کاربران را تازه کنید.", 400)
        return self.client_factory(self._token(settings))

    def _require_execution(self):
        if not self.run_allowed:
            raise BotError("این ربات متعلق به محیط دیگر است و از این نسخه اجرا نمی‌شود.")
        self.identity_guard(self._settings()["bot_id"])

    def _db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _settings(self):
        with closing(self._db()) as db:
            return dict(db.execute("SELECT * FROM bot_settings WHERE id = 1").fetchone())

    def messages(self):
        settings = self._settings()
        name = settings["display_name"] or "بومیا"
        return {
            "description": settings["description"],
            "welcome_message": settings["welcome_message"] or default_welcome(name),
        }

    @staticmethod
    def _clean_welcome(welcome_message):
        welcome_message = welcome_message.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not welcome_message or len(welcome_message) > 4096:
            raise BotError("پیام بعد از شروع باید بین ۱ تا ۴۰۹۶ نویسه باشد.")
        return welcome_message

    def save_welcome(self, welcome_message):
        welcome_message = self._clean_welcome(welcome_message)
        with self._mutex, WorkerLock(self.settings_lock_path, "متن‌ها در حال ذخیره هستند. کمی بعد دوباره تلاش کنید."):
            with closing(self._db()) as db:
                db.execute("UPDATE bot_settings SET welcome_message=? WHERE id=1", (welcome_message,))
                db.commit()

    def save_messages(self, description, welcome_message):
        description = description.replace("\r\n", "\n").replace("\r", "\n").strip()
        welcome_message = self._clean_welcome(welcome_message)
        if len(description) > 512:
            raise BotError("متن قبل از شروع نباید بیشتر از ۵۱۲ نویسه باشد.")
        with self._mutex, WorkerLock(self.settings_lock_path, "متن‌ها در حال ذخیره هستند. کمی بعد دوباره تلاش کنید."):
            settings = self._settings()
            applied = bool(settings["token_ciphertext"])
            if applied:
                client = self.client_factory(self._token(settings))
                if client.call("setMyDescription", description=description) is not True:
                    raise BotError("متن معرفی در تلگرام ذخیره نشد. دوباره تلاش کنید.")
            with closing(self._db()) as db:
                db.execute("""UPDATE bot_settings SET description = ?, welcome_message = ?,
                    messages_configured = 1 WHERE id = 1""", (description, welcome_message))
                db.commit()
            return applied

    def _runtime(self, **changes):
        with closing(self._db()) as db:
            if changes:
                fields = ", ".join(f"{key} = ?" for key in changes)
                db.execute(f"UPDATE bot_runtime SET {fields} WHERE id = 1", tuple(changes.values()))
                db.commit()
            return dict(db.execute("SELECT * FROM bot_runtime WHERE id = 1").fetchone())

    def _cipher(self):
        if not self.key_path.exists():
            try:
                with self.key_path.open("xb") as file:
                    file.write(Fernet.generate_key())
            except FileExistsError:
                pass
        try:
            return Fernet(self.key_path.read_bytes())
        except (ValueError, OSError):
            raise BotError("کلید ذخیره توکن قابل خواندن نیست. فایل کلید را از نسخه پشتیبان بازیابی کنید.") from None

    def _token(self, settings):
        if not settings["token_ciphertext"]:
            raise BotError("ابتدا توکن و نام ربات را ذخیره کنید.")
        # Never generate a replacement key when an encrypted token already exists.
        if not self.key_path.exists():
            raise BotError("کلید ذخیره توکن پیدا نشد. فایل کلید را بازیابی یا توکن را دوباره وارد کنید.")
        try:
            return self._cipher().decrypt(settings["token_ciphertext"].encode()).decode()
        except InvalidToken:
            raise BotError("توکن ذخیره‌شده قابل خواندن نیست. توکن را دوباره وارد و ذخیره کنید.") from None

    def _locked(self):
        try:
            with WorkerLock(self.lock_path):
                return False
        except BotError:
            return True

    def status(self):
        settings, runtime = self._settings(), self._runtime()
        active = runtime["state"] in self.ACTIVE_STATES and self._locked()
        state = runtime["state"]
        if state in self.ACTIVE_STATES and not active:
            state = "stopped"
        if not settings["token_ciphertext"]:
            state = "unconfigured"
        stamp = runtime["last_success"]
        return {
            "configured": bool(settings["token_ciphertext"]),
            "name": settings["display_name"], "username": settings["username"],
            "bot_id": settings["bot_id"], "state": state, "label": self.LABELS[state],
            "active": active, "last_error": runtime["last_error"],
            "enabled": bool(runtime["enabled"]),
            "can_run": self.run_allowed,
            "last_success": datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else None,
        }

    def save(self, token, name):
        token, name = token.strip(), name.strip()
        if not name or len(name) > 64:
            raise BotError("نام ربات باید بین ۱ تا ۶۴ نویسه باشد.")
        if token and not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{20,200}", token):
            raise BotError("ساختار توکن درست نیست. توکن کامل BotFather را وارد کنید.")
        with self._mutex, WorkerLock(self.settings_lock_path, "تنظیمات در حال ذخیره هستند. کمی بعد دوباره تلاش کنید."), WorkerLock(self.lock_path):
            old = self._settings()
            token = token or self._token(old)
            client = self.client_factory(token)
            me = client.call("getMe")
            if not isinstance(me, dict) or not me.get("is_bot"):
                raise BotError("این توکن متعلق به یک ربات معتبر نیست.")
            self.identity_guard(me["id"])
            encrypted = self._cipher().encrypt(token.encode()).decode()
            if client.call("setMyName", name=name) is not True:
                raise BotError("نام ربات در تلگرام ذخیره نشد. دوباره تلاش کنید.")
            if old["messages_configured"] and client.call("setMyDescription", description=old["description"]) is not True:
                raise BotError("متن معرفی در تلگرام ذخیره نشد. دوباره تلاش کنید.")
            offset = old["update_offset"] if old["bot_id"] == me["id"] else 0
            with closing(self._db()) as db:
                db.execute("""UPDATE bot_settings SET token_ciphertext = ?, display_name = ?,
                    username = ?, bot_id = ?, update_offset = ? WHERE id = 1""",
                           (encrypted, name, me.get("username", ""), me["id"], offset))
                db.commit()
            self._runtime(state="stopped", should_run=0, enabled=0, last_error="", last_success=None)

    def start(self):
        self._require_execution()
        with self._mutex:
            lock = WorkerLock(self.lock_path)
            try:
                settings = self._settings()
                client = self.client_factory(self._token(settings))
                client.call("getMe")
                webhook = client.call("getWebhookInfo")
                if webhook.get("url"):
                    raise BotError("برای این ربات وب‌هوک فعال است. قبل از اجرا در این برنامه، وب‌هوک قبلی را غیرفعال کنید.")
                self._runtime(should_run=1, enabled=1, state="starting", last_error="")
                if not self.background_allowed:
                    # The dedicated worker observes the shared Start choice.
                    lock.close()
                    return
                self._stop.clear()
                self._thread = threading.Thread(target=self._poll, args=(client, lock), name="bomia-polling", daemon=True)
                self._thread.start()
                self._resume_attempted = True
            except Exception:
                lock.close()
                raise

    def stop(self):
        # Shared SQLite flag allows stopping a worker from another Flask process.
        with self._mutex:
            active = self.status()["active"]
            self._runtime(should_run=0, enabled=0, state="stopping" if active else "stopped")
            self._stop.set()

    def resume_enabled(self):
        """Restore an admin-enabled bot once per application startup."""
        if not self.run_allowed or not self.background_allowed:
            return
        with self._mutex:
            if self._resume_attempted:
                return
            if not self._runtime()["enabled"]:
                return
            try:
                lock = WorkerLock(self.lock_path)
            except BotError:
                return  # Another process is already receiving this bot's updates.
            self._resume_attempted = True
            try:
                self._require_execution()
                client = self.client_factory(self._token(self._settings()))
                self._runtime(should_run=1, state="starting", last_error="")
                self._stop.clear()
                self._thread = threading.Thread(target=self._poll, args=(client,lock,True), name="bomia-polling", daemon=True)
                self._thread.start()
            except BotError as error:
                self._runtime(should_run=0, state="error", last_error=str(error))
                lock.close()
            except Exception:
                lock.close()
                raise

    def shutdown(self):
        self.messenger.shutdown()
        # Only stop a worker owned by this process during its shutdown.
        if self._thread and self._thread.is_alive():
            # Closing Flask pauses the worker, not the administrator's Start choice.
            with self._mutex:
                self._runtime(should_run=0,state="stopping")
                self._stop.set()
            self._thread.join(timeout=18)

    def _should_run(self):
        return not self._stop.is_set() and bool(self._runtime()["should_run"])

    def _reply(self, client, update):
        bot_id = self._settings()["bot_id"]
        membership = update.get("my_chat_member")
        if membership and membership.get("chat", {}).get("type") == "private":
            self.audience.blocked(bot_id, membership["chat"]["id"],
                                  membership.get("new_chat_member", {}).get("status") == "kicked")
            return
        if update.get("callback_query"):
            self._menu_callback(client, update["callback_query"], bot_id)
            return
        message = update.get("message", {})
        if message.get("chat", {}).get("type") != "private":
            return
        text = (message.get("text") or "").strip()
        command_parts = text.split(maxsplit=1)
        command = command_parts[0].split("@")[0] if command_parts else ""
        recorded = self.audience.record(bot_id, message, starting=command == "/start")
        if recorded is False:
            return
        chat_id = message["chat"]["id"]
        if command == "/start" and command_parts[1:] == ["balance"]:
            self._send_credits(client, bot_id, chat_id)
            return
        if self.customer_accounts and command == "/start" and len(command_parts) == 2 and command_parts[1].startswith("acct_"):
            token = command_parts[1][5:]
            if recorded and self.customer_accounts.can_review_telegram(token, bot_id, chat_id):
                keyboard = {"inline_keyboard": [[{"text": "تأیید در تلگرام", "callback_data": f"acct:{token}"}]]}
                client.call("sendMessage", chat_id=chat_id,
                            text=f"کد اتصال بومیا: {pairing_code(token)}\nاگر همین کد در مرورگر شماست، درخواست را تأیید کنید.",
                            reply_markup=keyboard)
            else:
                client.call("sendMessage", chat_id=chat_id, text="این درخواست معتبر نیست. از سایت بومیا دوباره تلاش کنید.")
            return
        if self.sep_payments and (command == "/website" or command == "/start" and command_parts[1:] == ["website"]):
            link = self.sep_payments.issue_link(bot_id, chat_id) if recorded else None
            if link:
                client.call("sendMessage", chat_id=chat_id, text="با این پیوند یک‌بارمصرف، حساب تلگرام خود را در سایت بومیا متصل کنید.",
                            reply_markup={"inline_keyboard": [[{"text": "اتصال به سایت بومیا", "url": link}]]})
            else:
                client.call("sendMessage", chat_id=chat_id, text="برای اتصال حساب، ابتدا /start را بفرستید.")
            return
        writing_card = bool(text and self.image_requests and self.image_requests.expects_card_text(bot_id, chat_id))
        if command == "/start":
            if self.image_requests and message.get('message_id') and len(command_parts) == 2:
                category = category_for_payload(command_parts[1], self.menu)
                if category:
                    self._send_menu_step(client, bot_id, chat_id, f"category:{category['id']}",
                                         category, message['message_id'])
                    return
            if self.image_requests:
                self.image_requests.select(bot_id, chat_id, None)
            # Read on each /start so edits take effect without restarting the bot.
            reply = self.messages()["welcome_message"]
            with telegram_chat_action(client, chat_id, "typing", start_timeout=MENU_ACTION_WAIT):
                client.call("sendMessage", chat_id=chat_id, text=reply, reply_markup=self._welcome_keyboard())
            self.audience.set_menu_step(bot_id, chat_id, "menu:welcome")
            return
        elif command == "/menu" or (not writing_card and text in {"دسته‌بندی‌ها", "ساخت تصویر", CREATE_IMAGE_BUTTON}):
            if self.image_requests:
                self.image_requests.select(bot_id, chat_id, None)
            if text in {"ساخت تصویر", CREATE_IMAGE_BUTTON}:
                self._send_demo(client, bot_id, chat_id)
            else:
                with telegram_chat_action(client, chat_id, "typing", start_timeout=MENU_ACTION_WAIT):
                    self._send_menu(client, chat_id)
                self.audience.set_menu_step(bot_id, chat_id, "menu:home")
            return
        elif command in {"/credit", "/credits", "/buy"}:
            request_ref = None
            if command == "/buy" and message.get("message_id"):
                request_ref = f"message:{chat_id}:{message['message_id']}"
            self._send_credits(client, bot_id, chat_id, request_ref)
            return
        elif (self.image_requests and message.get("message_id")
              and not (message.get("animation") or message.get("live_photo"))):
            photo = next(reversed(message.get("photo") or []), {})
            document = message.get("document") or {}
            file_id = photo.get("file_id")
            if not file_id and (document.get("mime_type") or "").casefold() in PHOTO_DOCUMENT_TYPES:
                file_id = document.get("file_id")
            if file_id:
                try:
                    accepted = self.image_requests.accept(client, bot_id, chat_id, message["message_id"], file_id)
                except PhotoStyleRequired as error:
                    if not self._send_menu_reminder(client, bot_id, chat_id):
                        client.call("sendMessage", chat_id=chat_id, text=str(error))
                except BotError as error:
                    client.call("sendMessage", chat_id=chat_id, text=str(error))
                else:
                    if accepted:
                        self.image_requests.kick(bot_id)
                return
        if command == "/help" or (not writing_card and text == "راهنما"):
            reply = ("دکمه «ساخت تصویر» زیر خوش‌آمدگویی رو بزن یا /menu رو بفرست و موضوع دلخواهت رو انتخاب کن. 🌱\n"
                     "برای دیدن اعتبار، /credit و برای دیدن دوباره خوش‌آمدگویی، /start رو بفرست.")
            if self.sep_payments:
                reply += "\nبرای اتصال حساب تلگرام به سایت بومیا، /website رو بفرست."
            client.call("sendMessage", chat_id=chat_id, text=reply, reply_markup=self._welcome_keyboard())
        elif message.get("message_id") and USER_MESSAGE_CONTENT.intersection(message):
            if writing_card or (not text and self.image_requests and self.image_requests.expects_card_text(bot_id, chat_id)):
                reply = CARD_TEXT_PROMPT
                if text:
                    try:
                        if self.image_requests.accept_card_text(bot_id, chat_id, text):
                            reply = "متن کارت ذخیره شد. حالا عکست رو بفرست. 📸"
                    except BotError as error:
                        reply = str(error)
                client.call("sendMessage", chat_id=chat_id, text=reply)
                return
            if self._send_menu_reminder(client, bot_id, chat_id):
                return
            if self.image_requests and self.image_requests.expects_photo(bot_id, chat_id):
                client.call("sendMessage", chat_id=chat_id, parse_mode="HTML",
                            text="📸 برای شروع ساخت تصویر، یک <b>عکس</b> لازم دارم. لطفاً عکست رو همین‌جا بفرست.")

    def _send_menu_reminder(self, client, bot_id, chat_id):
        step = self.audience.menu_step(bot_id, chat_id)
        if step == "menu:welcome":
            text, keyboard = "👇 برای شروع، دکمهٔ «ساخت تصویر» رو بزن.", self._welcome_keyboard()
        elif step == DEMO_MENU_ACTION and self._available_demo():
            text, keyboard = "👇 برای ساخت یک پرتره با عکس خودت، «همین سبک رو امتحان کن» رو بزن.", self.menu.demo_keyboard()
        elif step == "credits:balance":
            text = ("👇 برای افزودن اعتبار، دکمهٔ زیر رو بزن." if self.zarinpal_payments
                    else "👇 برای ثبت درخواست اعتبار، دکمهٔ زیر رو بزن.")
            keyboard = self._topup_keyboard()
        elif step == "menu:home" or step.startswith("category:"):
            category = self.menu.category(int(step.partition(':')[2]), active_only=True) if step.startswith("category:") else None
            keyboard = self.menu.category_keyboard(category) if category else self.menu.keyboard()
            text = ("👇 برای ادامه، یکی از دکمه‌های زیر رو بزن." if len(keyboard['inline_keyboard']) > 1
                    else "↩️ برای دیدن گزینه‌های دیگر، دکمهٔ «بازگشت» رو بزن.")
        else:
            return False
        client.call("sendMessage", chat_id=chat_id, text=text, reply_markup=keyboard)
        return True

    def _send_menu(self, client, chat_id):
        client.call("sendMessage", chat_id=chat_id, text=self.menu.content(), reply_markup=self.menu.keyboard())

    def _available_demo(self):
        if not self.image_requests or not self.image_requests.available:
            return None
        demo = self.menu.demo()
        return demo if demo and self.images.path(demo["image_file"]).is_file() else None

    def _send_demo(self, client, bot_id, chat_id):
        demo = self._available_demo()
        if demo:
            try:
                with telegram_chat_action(client, chat_id, "upload_photo", start_timeout=MENU_ACTION_WAIT):
                    sent = self.images.send_photo(
                        client, bot_id, demo["image_file"], chat_id=chat_id,
                        caption="با یک عکس معمولی، این پرترهٔ حرفه‌ای رو ساختیم. ✨\n"
                                "برای امتحان همین سبک با عکس خودت، دکمهٔ زیر رو بزن.",
                        reply_markup=self.menu.demo_keyboard(),
                    )
                if isinstance(sent, dict) and sent.get("message_id"):
                    self.audience.track_demo_stage(bot_id, chat_id, DemoStage.SAMPLE_SENT)
                self.audience.set_menu_step(bot_id, chat_id, DEMO_MENU_ACTION)
                return
            except BotError as error:
                if error.code not in (400, 404):
                    raise
        with telegram_chat_action(client, chat_id, "typing", start_timeout=MENU_ACTION_WAIT):
            self._send_menu(client, chat_id)
        self.audience.set_menu_step(bot_id, chat_id, "menu:home")

    def _topup_keyboard(self):
        return ONLINE_TOPUP_KEYBOARD if self.zarinpal_payments else CREDIT_TOPUP_KEYBOARD

    def _welcome_keyboard(self):
        keyboard = self.menu.welcome_keyboard()
        if self.zarinpal_payments:
            keyboard["inline_keyboard"] += self._topup_keyboard()["inline_keyboard"]
        return keyboard

    def _send_credits(self, client, bot_id, chat_id, topup_reference=None):
        if topup_reference and not self.zarinpal_payments:
            self.audience.credits.request_topup(bot_id, chat_id, topup_reference)
        user = self.audience.user(bot_id, chat_id)
        if user is None:
            client.call("sendMessage", chat_id=chat_id, text="برای دیدن اعتبار، ابتدا /start را بفرستید.")
            return
        balance = fa_digits(user["credit_balance"])
        cost = fa_digits(IMAGE_CREDIT_COST)
        text = f"💳 موجودی شما: {balance} اعتبار\nهزینه هر تصویر موفق: {cost} اعتبار"
        if self.zarinpal_payments:
            link = self.zarinpal_payments.checkout.issue_link(bot_id, chat_id) if topup_reference else None
            if link:
                text += "\n\nبسته‌ات را در سایت بومیا انتخاب کن. اعتبار پس از تأیید پرداخت به همین حساب اضافه می‌شود."
                keyboard = {"inline_keyboard": [[{"text": "افزودن اعتبار در سایت بومیا", "url": link}]]}
            else:
                text += "\n\nبرای خرید بستهٔ اعتبار، «افزودن اعتبار» را بزن."
                keyboard = self._topup_keyboard()
            client.call("sendMessage", chat_id=chat_id, text=text, reply_markup=keyboard)
            self.audience.set_menu_step(bot_id, chat_id, "credits:balance")
        elif user["credit_requested"]:
            text += "\n\nدرخواست افزایش اعتبار شما ثبت شده و منتظر بررسی مدیر است."
            client.call("sendMessage", chat_id=chat_id, text=text)
            self.audience.set_menu_step(bot_id, chat_id, "")
        else:
            text += "\n\nدرخواست افزایش اعتبار را برای بررسی مدیر ثبت کنید."
            client.call("sendMessage", chat_id=chat_id, text=text, reply_markup=CREDIT_TOPUP_KEYBOARD)
            self.audience.set_menu_step(bot_id, chat_id, "credits:balance")

    @staticmethod
    def _answer_callback(client, answer):
        try:
            client.call("answerCallbackQuery", **answer)
        except BotError:
            pass  # An expired button acknowledgement should not discard its reply.

    def _image_format_callback(self, client, bot_id, chat_id, message_id, query):
        token, _, mode = query["data"].removeprefix("format:").partition(":")
        option = None
        if self.image_requests and message_id and mode in CARD_FORMATS:
            option = self.image_requests.set_card_format(bot_id, chat_id, token, mode=mode)
        if option is None:
            self._answer_callback(client, {"callback_query_id": query["id"],
                                          "text": "برای انتخاب قالب، دوباره سبک یلدا رو باز کن."})
            return
        answer = {"callback_query_id": query["id"]}
        if mode != "custom":
            label = "کارت تبریک" if mode == "card" else "عکس معمولی"
            answer["text"] = f"«{label}» انتخاب شد. عکست رو بفرست."
        self._answer_callback(client, answer)
        if mode == "custom":
            client.call("sendMessage", chat_id=chat_id, text=CARD_TEXT_PROMPT)
        try:
            client.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                        reply_markup=format_keyboard(self.menu.category_keyboard(option), token, mode=mode))
        except BotError as error:
            if error.code != 400:
                raise

    def _menu_callback(self, client, query, bot_id):
        message = query.get("message") or {}
        chat = message.get("chat", {})
        if chat.get("type") != "private" or query.get("from", {}).get("id") != chat.get("id"):
            client.call("answerCallbackQuery", callback_query_id=query["id"], text="این منو برای گفت‌وگوی خصوصی با ربات است.")
            return
        data = query.get("data", "")
        if data.startswith("acct:"):
            confirmed = self.customer_accounts and self.customer_accounts.approve_telegram(data[5:], bot_id, chat["id"])
            notice = "تأیید شد. به صفحه بومیا در مرورگر خود برگردید." if confirmed else "این درخواست دیگر قابل تأیید نیست."
            self._answer_callback(client, {"callback_query_id": query["id"], "text": notice, "show_alert": True})
            return
        if data.startswith("format:"):
            self._image_format_callback(client, bot_id, chat["id"], message.get("message_id"), query)
            return
        category = None
        if data == DEMO_TRY_ACTION:
            demo = self._available_demo()
            if demo:
                category = self.menu.category(demo["category_id"], active_only=True)
        if data.startswith("category:"):
            category_id = data.partition(":")[2]
            category = self.menu.category(int(category_id), active_only=True) if category_id.isascii() and category_id.isdigit() and len(category_id)<15 else None
        notice = "این دسته دیگر فعال نیست؛ منو تازه شد." if data.startswith("category:") and category is None else None
        answer = {"callback_query_id":query["id"]}
        if notice:
            answer["text"] = notice
        threading.Thread(target=self._answer_callback, args=(client, answer),
                         name="bomia-telegram-callback", daemon=True).start()
        chat_id = chat["id"]
        self.audience.record(bot_id, {"chat":chat,"from":query.get("from",{})}, starting=False)
        if data in {"credits:balance", "credits:topup"}:
            reference = f"callback:{query['id']}" if data == "credits:topup" else None
            with telegram_chat_action(client, chat_id, "typing", start_timeout=MENU_ACTION_WAIT):
                self._send_credits(client, bot_id, chat_id, reference)
            return
        if data == DEMO_MENU_ACTION and message.get("message_id"):
            if self.image_requests:
                self.image_requests.select(bot_id, chat_id, None)
            self._send_demo(client, bot_id, chat_id)
            return
        self._send_menu_step(client, bot_id, chat_id, data, category, message.get('message_id'))

    def _send_menu_step(self, client, bot_id, chat_id, data, category, message_id):
        card_token = None
        user = None
        can_upload = False
        if self.image_requests and message_id:
            option = self.menu.generation_option(category["id"]) if category else None
            ready = option and self.image_requests.available
            if ready:
                user = self.audience.user(bot_id, chat_id)
                can_upload = user is not None and user["credit_balance"] >= IMAGE_CREDIT_COST
                if data == DEMO_TRY_ACTION:
                    self.audience.track_demo_stage(bot_id, chat_id, DemoStage.TRIAL_SELECTED)
            card_token = self.image_requests.select(
                bot_id, chat_id, option["id"] if can_upload else None,
                allow_card=bool(can_upload and option["title"] == YALDA_TITLE),
                from_demo=can_upload and data == DEMO_TRY_ACTION,
            )
        else:
            option = ready = None
        if data == "menu:welcome":
            step = "menu:welcome"
            text, markup = self.messages()["welcome_message"], self._welcome_keyboard()
        elif category:
            step = "" if ready else f"category:{category['id']}"
            text = self.menu.response(category)
            markup = self.menu.category_keyboard(category)
            if option:
                text = self.menu.label(category)
                if category["response_text"]:
                    text += "\n\n" + category["response_text"]
                if data == DEMO_TRY_ACTION:
                    markup = {"inline_keyboard": [[{"text": "↩️ بازگشت", "callback_data": DEMO_MENU_ACTION}]]}
                cost = fa_digits(IMAGE_CREDIT_COST)
                if can_upload:
                    instruction = (
                        "برای ساخت این پرتره اعتبار کافی داری. یه عکس واضح از چهره‌ات بفرست. 📸"
                        if data == DEMO_TRY_ACTION else "برای ساخت این تصویر اعتبار کافی داری. عکست رو همین‌جا بفرست."
                    )
                    text += f"\n\n{instruction}\nهزینهٔ ساخت موفق: {cost} اعتبار."
                    if self.activity_alerts:
                        text += "\nپس از ساخت موفق، عکس ورودی، نتیجه، سبک و شناسهٔ تلگرام به گروه خصوصی تیم بومیا ارسال می‌شوند."
                    if card_token:
                        text += "\nاگه کارت تبریک یلدا می‌خوای، دکمهٔ «کارت تبریک» رو بزن."
                        markup = format_keyboard(markup, card_token)
                elif ready and user is not None:
                    balance = fa_digits(user["credit_balance"])
                    text += f"\n\n💳 موجودی تو: {balance} اعتبار\nبرای ساخت این تصویر {cost} اعتبار لازم داری."
                    if user["credit_requested"] and not self.zarinpal_payments:
                        text += "\nدرخواست اعتبارت ثبت شده و در انتظار بررسیه."
                    else:
                        markup = {"inline_keyboard": self._topup_keyboard()["inline_keyboard"] + markup["inline_keyboard"]}
                        step = "credits:balance"
                elif ready:
                    text += "\n\nبرای شروع، اول /start رو بفرست."
                else:
                    text += "\n\nساخت تصویر در حال حاضر در دسترس نیست."
        else:
            step = "menu:home"
            text, markup = self.menu.content(), self.menu.keyboard()
        if data != "menu:welcome" and not message_id:
            return
        if category and (category["image_file"] or category["image_url"]):
            try:
                short_caption = len(text.encode("utf-16-le"))//2 <= 1024
                payload = {"chat_id": chat_id}
                if short_caption:
                    payload.update(caption=text, reply_markup=markup)
                with telegram_chat_action(client, chat_id, "upload_photo", start_timeout=MENU_ACTION_WAIT):
                    if category["image_file"]:
                        self.images.send_photo(client, bot_id, category["image_file"], **payload)
                    else:
                        client.call("sendPhoto", photo=category["image_url"], **payload)
                if short_caption:
                    self.audience.set_menu_step(bot_id, chat_id, step)
                    return
            except BotError as error:
                if error.code != 400:
                    raise
        # Keep every previous step and its buttons in the conversation history.
        with telegram_chat_action(client, chat_id, "typing", start_timeout=MENU_ACTION_WAIT):
            client.call("sendMessage", chat_id=chat_id, text=text, reply_markup=markup)
        self.audience.set_menu_step(bot_id, chat_id, step)

    def _poll(self, client, lock, verify=False):
        failed = False
        delay = 2
        try:
            settings = self._settings()
            offset = settings["update_offset"]
            while self._should_run():
                try:
                    if verify:
                        client.call("getMe")
                        if client.call("getWebhookInfo").get("url"):
                            raise BotError("برای ربات وب‌هوک فعال است؛ اتصال قبلی را بررسی کنید.",409)
                        verify=False
                    updates = client.call("getUpdates", offset=offset, timeout=5, limit=20, allowed_updates=["message", "my_chat_member", "callback_query"])
                    if not self._should_run():
                        break
                    self._runtime(state="running", last_error="", last_success=time.time())
                    if self.image_requests:
                        self.image_requests.kick(settings["bot_id"])
                    delay = 2
                    for update in updates:
                        if not self._should_run():
                            break
                        try:
                            self._reply(client, update)
                        except BotError as error:
                            # A blocked/deleted private chat must not stop the bot.
                            if error.code not in {400, 403}:
                                raise
                        offset = update["update_id"] + 1
                        with closing(self._db()) as db:
                            db.execute("UPDATE bot_settings SET update_offset = ? WHERE id = 1", (offset,))
                            db.commit()
                except BotError as error:
                    if not self._should_run():
                        break
                    if error.code in {401, 404, 409}:
                        self._runtime(state="error", should_run=0, last_error=str(error))
                        failed = True
                        break
                    self._runtime(state="reconnecting", last_error=str(error))
                    wait_until = time.monotonic() + max(delay, min(error.retry_after, 300))
                    while self._should_run() and time.monotonic() < wait_until:
                        self._stop.wait(.25)
                    delay = min(delay * 2, 30)
        except Exception:
            self._runtime(state="error", should_run=0, last_error="اجرای ربات با خطا متوقف شد. دوباره آن را راه‌اندازی کنید.")
            failed = True
        finally:
            try:
                if not failed:
                    self._runtime(state="stopped", should_run=0)
            finally:
                lock.close()
