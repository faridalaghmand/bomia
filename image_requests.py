"""Private Telegram photo requests and their review/delivery lifecycle."""

import io
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from PIL import Image, ImageOps
from werkzeug.datastructures import FileStorage

from audience import DemoStage
from blog_locale import fa_digits
from bot_common import BotError, PhotoStyleRequired, WorkerLock, telegram_chat_action
from bot_credits import IMAGE_CREDIT_COST, CreditStore
from category_images import PhotoUpload
from codex_images import CodexImages, OUTPUT_SIZE, output_size_for_prompt
from greeting_cards import CARD_TEXT_PROMPT, YALDA_CARD_DIRECTION, YALDA_TITLE, add_yalda_overlay, clean_card_text
from image_safety import MAX_UPLOAD_BYTES, run_pipeline
from prompt_tests import PromptTests

REQUEST_TTL = 24 * 60 * 60
REQUEST_PRUNE_INTERVAL = 60
PREVIEW_SIZE = (900, 900)
PHOTO_DELIVERY_TIMEOUT = 60
PROGRESS_SLOW_AFTER = 120
RECEIPT_TIMEOUT = 5
RECEIPT_GRACE = 15
RECEIPT_TEXT = (
    "عکست رسید! ممنون که فرستادیش 📸\n"
    "درخواستت توی صف ساخت قرار گرفت 🎨\n"
    "⏱️ سعی می‌کنم در کمتر از ۲ دقیقه آماده‌اش کنم. گاهی ممکنه کمی بیشتر طول بکشه."
)
PROGRESS_TEXT = {
    'queued': RECEIPT_TEXT,
    'generating': '🎨 دارم تصویرت رو می‌سازم.',
    'ready': '📤 تصویرت آماده‌ست و توی صف ارساله.',
    'delivering': '📤 تصویرت آماده‌ست، دارم می‌فرستمش.',
    'delivered': '✨ تصویرت آماده‌ست! نتیجه رو همین‌جا فرستادم.',
    'failed': '⚠️ این بار ساخت یا ارسال تصویر کامل نشد. هزینه‌ای از اعتبارت کم نشد.',
    'delivery_unknown': '📤 تصویرت آماده‌ست. اگه هنوز توی گفت‌وگو نیومده، کمی صبر کن.',
}
PROGRESS_JOBS = """
    SELECT id, chat_id, state, created_at, status_message_id, progress_stage
    FROM bot_image_requests WHERE bot_id=? AND status_message_id>0 AND (
        state IN ('queued','generating','ready','delivering') OR
        (state IN ('delivered','failed','delivery_unknown') AND state<>progress_stage)
    )
"""
STATE_LABELS = {
    'input': 'در انتظار بررسی عکس', 'queued': 'در صف ساخت', 'generating': 'در حال ساخت',
    'output': 'در انتظار بررسی نتیجه', 'delivering': 'در حال ارسال',
    'ready': 'در صف ارسال', 'superseded': 'جایگزین شد',
    'rejected': 'رد شد', 'failed': 'ناموفق', 'delivered': 'ارسال شد',
    'delivery_unknown': 'ارسال تأیید نشد',
}
PREVIEW_BYTES = {
    'input': "COALESCE(source_preview, CASE WHEN state IN ('input','queued','generating') THEN image END)",
    'output': "COALESCE(result_preview, CASE WHEN state IN ('output','ready','delivering') THEN image END)",
}
PREVIEW_FLAGS = (f"{PREVIEW_BYTES['input']} IS NOT NULL AS has_input_preview, "
                 f"{PREVIEW_BYTES['output']} IS NOT NULL AS has_output_preview")


def website_generation_flag(database):
    return Path(database).with_name('website-generation.enabled')


def image_upload(data, extension):
    return FileStorage(stream=io.BytesIO(data), filename=f"image.{extension}")


def telegram_photo(clean, *, max_ratio=None):
    out = io.BytesIO()
    with Image.open(io.BytesIO(clean)) as image:
        image.thumbnail((2048, 2048))
        if 'A' in image.getbands():
            canvas = Image.new('RGB', image.size, 'white')
            canvas.paste(image, mask=image.getchannel('A'))
        else:
            canvas = image.convert('RGB')
        if max_ratio:
            width, height = canvas.size
            padded = (max(width, (height + max_ratio - 1) // max_ratio),
                      max(height, (width + max_ratio - 1) // max_ratio))
            if padded != canvas.size:
                canvas = ImageOps.pad(canvas, padded, color='white')
        canvas.save(out, format="JPEG", quality=92)
    return PhotoUpload(out.getvalue())


def normalize_result(clean, size, *, preserve_framing=False):
    with Image.open(io.BytesIO(clean)) as image:
        if image.size == size:
            return clean
        ratio_difference = (image.width / image.height) / (size[0] / size[1])
        lower, upper = (0.97, 1.03) if preserve_framing else (0.82, 1.22)
        if lower <= ratio_difference <= upper:
            result = ImageOps.fit(image, size, Image.Resampling.LANCZOS)
        else:
            result = ImageOps.pad(image, size, Image.Resampling.LANCZOS, color="white")
        out = io.BytesIO()
        result.save(out, format="WEBP", quality=90)
        return out.getvalue()


def request_preview(clean, *, size=PREVIEW_SIZE):
    """Make a compact admin copy of an already validated image."""
    try:
        with Image.open(io.BytesIO(clean)) as image, io.BytesIO() as output:
            image.thumbnail(size, Image.Resampling.LANCZOS)
            image.save(output, format='WEBP', quality=82)
            return output.getvalue()
    except (OSError, ValueError):
        return None


class ImageRequests:
    def __init__(self, bot, safety, generator=None):
        self.bot = bot
        self.safety = safety
        self.generator = generator or CodexImages()
        self.generation_lock = bot.lock_path.with_suffix('.generation.lock')
        self.delivery_lock = bot.lock_path.with_suffix('.generation-delivery.lock')
        self.progress_lock = bot.lock_path.with_suffix('.generation-progress.lock')
        self.progress_wakeup = threading.Event()
        self.next_prune = 0
        with closing(bot._db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bot_image_choices (
                    bot_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    category_id INTEGER NOT NULL, selected_at REAL NOT NULL,
                    card_token TEXT NOT NULL DEFAULT '',
                    greeting_card INTEGER NOT NULL DEFAULT 0,
                    card_text TEXT DEFAULT '',
                    from_demo INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (bot_id, chat_id)
                );
                CREATE TABLE IF NOT EXISTS bot_image_requests (
                    id TEXT PRIMARY KEY, bot_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL, category_id INTEGER NOT NULL,
                    title TEXT NOT NULL, prompt TEXT NOT NULL, state TEXT NOT NULL,
                    image BLOB, created_at REAL NOT NULL, error TEXT NOT NULL DEFAULT '',
                    UNIQUE (bot_id, chat_id, message_id)
                );
                BEGIN IMMEDIATE;
                CREATE UNIQUE INDEX IF NOT EXISTS one_processing_image_request
                    ON bot_image_requests(bot_id, chat_id)
                    WHERE state IN ('queued','generating','ready','delivering');
                DROP INDEX IF EXISTS one_pending_image_request;
                DROP INDEX IF EXISTS one_active_image_request;
                COMMIT;
            """)
            db.execute("BEGIN IMMEDIATE")
            choice_columns = {row['name'] for row in db.execute('PRAGMA table_info(bot_image_choices)')}
            if 'card_token' not in choice_columns:
                db.execute("ALTER TABLE bot_image_choices ADD COLUMN card_token TEXT NOT NULL DEFAULT ''")
            if 'greeting_card' not in choice_columns:
                db.execute("ALTER TABLE bot_image_choices ADD COLUMN greeting_card INTEGER NOT NULL DEFAULT 0")
            if 'card_text' not in choice_columns:
                db.execute("ALTER TABLE bot_image_choices ADD COLUMN card_text TEXT DEFAULT ''")
            if 'from_demo' not in choice_columns:
                db.execute("ALTER TABLE bot_image_choices ADD COLUMN from_demo INTEGER NOT NULL DEFAULT 0")
            columns = {row['name'] for row in db.execute('PRAGMA table_info(bot_image_requests)')}
            for name, definition in {
                'status_message_id': 'INTEGER DEFAULT 0',
                'progress_stage': "TEXT NOT NULL DEFAULT ''",
                'source_preview': 'BLOB',
                'result_preview': 'BLOB',
                'greeting_card': 'INTEGER NOT NULL DEFAULT 0',
                'card_text': "TEXT NOT NULL DEFAULT ''",
                'from_demo': 'INTEGER NOT NULL DEFAULT 0',
                'telegram_alert': 'INTEGER NOT NULL DEFAULT 0',
            }.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE bot_image_requests ADD COLUMN {name} {definition}')
        self.prompt_tests = PromptTests(self)

    @property
    def available(self):
        return self.bot.run_allowed and self.bot.background_allowed and bool(self.generator.executable())

    def select(self, bot_id, chat_id, category_id, *, allow_card=False, from_demo=False):
        if not bot_id:
            return
        token = secrets.token_urlsafe(9) if category_id is not None and allow_card else ''
        with closing(self.bot._db()) as db, db:
            if category_id is None:
                db.execute("DELETE FROM bot_image_choices WHERE bot_id=? AND chat_id=?", (bot_id, chat_id))
            else:
                db.execute("""INSERT INTO bot_image_choices
                    (bot_id,chat_id,category_id,selected_at,card_token,from_demo) VALUES (?,?,?,?,?,?)
                    ON CONFLICT(bot_id, chat_id) DO UPDATE SET category_id=excluded.category_id,
                    selected_at=excluded.selected_at,card_token=excluded.card_token,greeting_card=0,card_text='',
                    from_demo=excluded.from_demo""",
                           (bot_id, chat_id, category_id, time.time(), token, int(from_demo)))
        return token

    @staticmethod
    def _selected_style(db, bot_id, chat_id):
        return db.execute("""SELECT category_id,selected_at,card_token,greeting_card,card_text,from_demo FROM bot_image_choices
            WHERE bot_id=? AND chat_id=? AND selected_at>=?""",
                          (bot_id, chat_id, time.time() - REQUEST_TTL)).fetchone()

    @staticmethod
    def _choice_has_request(db, bot_id, chat_id, selected_at):
        return db.execute("""SELECT 1 FROM bot_image_requests WHERE bot_id=? AND chat_id=?
            AND (created_at>=? OR state IN ('queued','generating','ready','delivering')) LIMIT 1""",
                          (bot_id, chat_id, selected_at)).fetchone() is not None

    def expects_photo(self, bot_id, chat_id):
        with closing(self.bot._db()) as db:
            choice = self._selected_style(db, bot_id, chat_id)
            if not choice or choice['card_text'] is None or self._choice_has_request(db, bot_id, chat_id, choice['selected_at']):
                return False
        return bool(self.bot.menu.generation_option(choice['category_id'])) and self.available

    def set_card_format(self, bot_id, chat_id, token, *, mode):
        if not token or not self.available:
            return None
        with closing(self.bot._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            choice = self._selected_style(db, bot_id, chat_id)
            if not choice or choice['card_token'] != token:
                return None
            if self._choice_has_request(db, bot_id, chat_id, choice['selected_at']):
                return None
            option = self.bot.menu.generation_option(choice['category_id'])
            if not option or option['title'] != YALDA_TITLE:
                return None
            # NULL waits for custom text. An empty string uses the preset greeting.
            db.execute("UPDATE bot_image_choices SET greeting_card=?,card_text=? WHERE bot_id=? AND chat_id=?",
                       (int(mode != "portrait"), None if mode == "custom" else "", bot_id, chat_id))
            return option

    def expects_card_text(self, bot_id, chat_id):
        with closing(self.bot._db()) as db:
            choice = self._selected_style(db, bot_id, chat_id)
            return bool(choice and choice['card_text'] is None)

    def accept_card_text(self, bot_id, chat_id, text):
        with closing(self.bot._db()) as db, db:
            choice = self._selected_style(db, bot_id, chat_id)
            if not choice or choice["card_text"] is not None:
                return False
            cleaned = clean_card_text(text)
            return bool(db.execute("""UPDATE bot_image_choices SET card_text=?
                WHERE bot_id=? AND chat_id=? AND card_token=? AND card_text IS NULL""",
                                   (cleaned, bot_id, chat_id, choice["card_token"])).rowcount)

    def _prune(self, db):
        cutoff = time.time() - REQUEST_TTL
        db.execute("DELETE FROM bot_image_choices WHERE selected_at<?", (cutoff,))
        db.execute("DELETE FROM bot_image_requests WHERE created_at<? AND state NOT IN ('generating','delivering')",
                   (cutoff,))

    def _decision(self, upload, reviews=None, *, automated_only=False, isolated=None, max_upload_bytes=MAX_UPLOAD_BYTES):
        settings = self.safety.settings()
        # Photo validation and restricted execution are mandatory on this path.
        selected = set(settings['selected']) | {'upload_security', 'generation_isolation'}
        return run_pipeline(selected, upload, reviews=reviews,
                            isolated=self.available if isolated is None else isolated,
                            automated_only=automated_only, max_upload_bytes=max_upload_bytes)

    @staticmethod
    def _reason(decision):
        return next((layer.message for layer in decision.layers if layer.status == decision.status),
                    "تصویر از بررسی عبور نکرد.")

    def validate_source(self, upload, *, isolated=None, max_upload_bytes=MAX_UPLOAD_BYTES):
        decision = self._decision(upload, automated_only=True, isolated=isolated, max_upload_bytes=max_upload_bytes)
        if decision.status != 'ALLOW':
            raise BotError(self._reason(decision), 422)
        clean = decision.cleaned_image
        if not clean or len(clean) > max_upload_bytes:
            raise BotError('تصویر بازسازی‌شده از حد مجاز بزرگ‌تر است.', 422)
        return clean

    def generate_result(self, source, prompt, *, isolated=None, greeting_card=False, card_text=""):
        if greeting_card:
            prompt = f"{prompt}\n\n{YALDA_CARD_DIRECTION}"
        size = OUTPUT_SIZE if greeting_card else output_size_for_prompt(prompt)
        preserve_framing = size is None
        if preserve_framing:
            with Image.open(io.BytesIO(source)) as reference:
                size = output_size_for_prompt(prompt, reference.size)
        raw = self.generator.generate(telegram_photo(source).data, prompt)
        decision = self._decision(image_upload(raw, 'png'), automated_only=True, isolated=isolated)
        if decision.status != 'ALLOW':
            raise BotError(self._reason(decision))
        clean = (normalize_result(decision.cleaned_image, size, preserve_framing=preserve_framing)
                 if decision.cleaned_image else None)
        if clean and greeting_card:
            clean = add_yalda_overlay(clean, card_text)
        if not clean or len(clean) > MAX_UPLOAD_BYTES:
            raise BotError('اندازه تصویر نهایی قابل قبول نیست.')
        return clean

    def _credit_user(self, bot_id, chat_id):
        user = self.bot.audience.user(bot_id, chat_id)
        if not user or user["credit_balance"] < IMAGE_CREDIT_COST:
            raise BotError("اعتبار کافی نیست. برای ثبت درخواست افزایش اعتبار /buy را بفرستید.")

    def accept(self, client, bot_id, chat_id, message_id, file_id) -> bool:
        """Queue a validated upload, returning False for a replay."""
        self._recover_interrupted(bot_id)
        with closing(self.bot._db()) as db, db:
            self._prune(db)
            choice = self._selected_style(db, bot_id, chat_id)
            if db.execute("SELECT 1 FROM bot_image_requests WHERE bot_id=? AND chat_id=? AND message_id=?",
                          (bot_id, chat_id, message_id)).fetchone():
                return False
            if db.execute("""SELECT 1 FROM bot_image_requests WHERE bot_id=? AND chat_id=?
                    AND state IN ('queued','generating','ready','delivering')""", (bot_id, chat_id)).fetchone():
                raise BotError("یک درخواست تصویر در جریان است. منتظر نتیجه آن بمانید.")
        option = self.bot.menu.generation_option(choice["category_id"]) if choice else None
        if not option:
            raise PhotoStyleRequired("ابتدا از /menu یک سبک ساخت تصویر را انتخاب کنید.")
        greeting_card = choice["greeting_card"]
        if greeting_card and option["title"] != YALDA_TITLE:
            raise PhotoStyleRequired("این کارت دیگر در دسترس نیست. لطفاً از /menu دوباره یک سبک انتخاب کنید.")
        if choice["card_text"] is None:
            raise BotError(CARD_TEXT_PROMPT)
        if not self.available:
            raise BotError("ساخت تصویر در این ربات در دسترس نیست.")
        self._credit_user(bot_id, chat_id)
        with telegram_chat_action(client, chat_id, 'typing'):
            raw, extension = client.download_photo(file_id, MAX_UPLOAD_BYTES)
            clean = self.validate_source(image_upload(raw, extension))
        source_preview = request_preview(clean)
        job_id = secrets.token_hex(16)
        with closing(self.bot._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM bot_users WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)).fetchone():
                raise BotError("ابتدا /start را بفرستید.")
            pending = db.execute("""SELECT COUNT(*) FROM bot_image_requests WHERE bot_id=?
                AND state IN ('queued','generating','ready','delivering')""", (bot_id,)).fetchone()[0]
            if pending >= 30:
                raise BotError("صف ساخت تصویر پر است. کمی بعد دوباره تلاش کنید.")
            inserted = db.execute("""INSERT OR IGNORE INTO bot_image_requests
                (id,bot_id,chat_id,message_id,category_id,title,prompt,state,image,source_preview,created_at,
                 status_message_id,greeting_card,card_text,from_demo,telegram_alert)
                VALUES (?,?,?,?,?,?,?,'queued',?,?,?,NULL,?,?,?,?)""", (job_id, bot_id, chat_id, message_id,
                option["id"], self.bot.menu.label(option), option["generation_prompt"],
                clean, source_preview, time.time(), greeting_card, choice["card_text"], choice["from_demo"],
                int(self.bot.activity_alerts is not None))).rowcount
            if not inserted:
                if db.execute("SELECT 1 FROM bot_image_requests WHERE bot_id=? AND chat_id=? AND message_id=?",
                              (bot_id, chat_id, message_id)).fetchone():
                    return False
                raise BotError("یک درخواست تصویر در جریان است. منتظر نتیجه آن بمانید.")
            if choice["from_demo"]:
                self.bot.audience.advance_demo_stage(db, bot_id, chat_id, DemoStage.PHOTO_ACCEPTED)
            if choice["card_token"]:
                db.execute("""UPDATE bot_image_choices SET card_token='',greeting_card=0,card_text=''
                    WHERE bot_id=? AND chat_id=? AND card_token=?""", (bot_id, chat_id, choice["card_token"]))
            db.execute("""UPDATE bot_image_requests SET state='superseded',image=NULL
                WHERE bot_id=? AND chat_id=? AND state IN ('input','output')""", (bot_id, chat_id))
        try:
            receipt = client.call('sendMessage', chat_id=chat_id, text=RECEIPT_TEXT, request_timeout=RECEIPT_TIMEOUT)
        except BotError:
            receipt = None
        receipt_id = receipt.get('message_id') if isinstance(receipt, dict) else None
        if not isinstance(receipt_id, int) or receipt_id < 1:
            receipt_id = 0
        with closing(self.bot._db()) as db, db:
            db.execute("""UPDATE bot_image_requests SET status_message_id=?,progress_stage='queued'
                WHERE id=? AND state='queued'""", (receipt_id, job_id))
        return True

    def _finish(self, job, state, error='', image=None, *, preview=None, refund=False):
        source_preview, result_preview = (preview, None) if state in ('queued', 'generating') else (None, preview)
        with closing(self.bot._db()) as db, db:
            updated = db.execute("""UPDATE bot_image_requests SET state=?,error=?,image=?,
                source_preview=COALESCE(?,source_preview), result_preview=COALESCE(?,result_preview)
                WHERE id=? AND bot_id=? AND state=?""",
                (state, error, image, source_preview, result_preview,
                 job["id"], job["bot_id"], job["state"])).rowcount
            if updated and refund:
                CreditStore.restore_generation(db, job['bot_id'], job['chat_id'], job['id'])
            if updated and state == 'ready' and job['state'] == 'generating' and job['telegram_alert']:
                alerts = self.bot.activity_alerts
                if alerts:
                    alerts.enqueue_generation(db, job_id=job['id'], style=job['title'],
                                              source=job['image'], result=image, telegram_id=job['chat_id'])
            if updated and state == 'delivered' and job['from_demo']:
                self.bot.audience.advance_demo_stage(db, job['bot_id'], job['chat_id'], DemoStage.RESULT_DELIVERED)
        if updated:
            self.progress_wakeup.set()
        return updated

    def _recover(self, bot_id, lock_path, before, after, error):
        with closing(self.bot._db()) as db:
            interrupted = db.execute("SELECT 1 FROM bot_image_requests WHERE bot_id=? AND state=? LIMIT 1",
                                     (bot_id, before)).fetchone()
            if interrupted is None:
                return
            try:
                lock = WorkerLock(lock_path)
            except BotError:
                return
            with lock, db:
                db.execute("""UPDATE bot_image_requests SET state=?,error=?,image=NULL
                    WHERE bot_id=? AND state=?""", (after, error, bot_id, before))

    def _recover_interrupted(self, bot_id):
        self._recover(bot_id, self.generation_lock, 'generating', 'failed', 'ساخت تصویر متوقف شد.')
        self._recover(bot_id, self.delivery_lock, 'delivering', 'delivery_unknown', 'ارسال تلگرام تأیید نشد.')

    def list(self, bot_id):
        self._recover_interrupted(bot_id)
        with closing(self.bot._db()) as db, db:
            self._prune(db)
            return db.execute(f"""SELECT id,chat_id,title,state,error,created_at,{PREVIEW_FLAGS} FROM bot_image_requests
                WHERE bot_id=? ORDER BY state NOT IN ('input','output'), created_at DESC LIMIT 50""",
                              (bot_id,)).fetchall()

    def get(self, bot_id, job_id):
        with closing(self.bot._db()) as db, db:
            self._prune(db)
            return db.execute(f"SELECT *,{PREVIEW_FLAGS} FROM bot_image_requests WHERE bot_id=? AND id=?",
                              (bot_id, job_id)).fetchone()

    def get_preview(self, bot_id, job_id, kind):
        column = PREVIEW_BYTES.get(kind)
        if not column:
            return None
        with closing(self.bot._db()) as db:
            row = db.execute(f"""SELECT {column} FROM bot_image_requests
                WHERE bot_id=? AND id=? AND created_at>=?""",
                (bot_id, job_id, time.time() - REQUEST_TTL)).fetchone()
        return row[0] if row else None

    def _notify(self, job, text):
        if job['status_message_id']:
            return  # The progress worker updates this request's existing receipt.
        try:
            self.bot._messaging_client(job["bot_id"]).call("sendMessage", chat_id=job["chat_id"], text=text)
        except BotError:
            pass

    def _locked_review(self, job, claimed_state, reviews, reject):
        current = self.get(job["bot_id"], job["id"])
        if current is None or current["state"] != job["state"] or not current["image"]:
            raise BotError("درخواست قبلاً بررسی شده یا دیگر در صف نیست.", 409)
        if reject:
            self._finish(current, 'rejected')
            self._notify(current, "درخواست ساخت تصویر تأیید نشد. اعتباری کم نشد.")
            return None
        self._credit_user(current["bot_id"], current["chat_id"])
        if job["state"] == 'input':
            style = self.bot.menu.generation_option(current["category_id"])
            if not style or style["generation_prompt"] != current["prompt"]:
                raise BotError("دستور این سبک تغییر کرده است. درخواست را رد کنید تا کاربر عکس تازه بفرستد.")
        decision = self._decision(image_upload(current["image"], 'webp'), reviews)
        if decision.status != 'ALLOW' or not decision.cleaned_image:
            raise BotError(self._reason(decision))
        if not self._finish(current, claimed_state, image=decision.cleaned_image,
                            preview=request_preview(decision.cleaned_image)):
            raise BotError("درخواست دیگر در صف نیست.", 409)
        claimed = dict(current)
        claimed.update(state=claimed_state, image=decision.cleaned_image)
        return claimed

    def review(self, job, reviews, *, reject=False):
        if job["state"] not in {"input", "output"}:
            raise BotError("این درخواست آماده بازبینی نیست.", 409)
        lock_path = self.generation_lock if job["state"] == 'input' else self.delivery_lock
        with WorkerLock(lock_path, "درخواست دیگری در حال پردازش است. کمی بعد دوباره تلاش کنید."):
            claimed = self._locked_review(job, 'queued' if job["state"] == 'input' else 'delivering',
                                          reviews, reject)
            if claimed and job["state"] == 'output':
                self._deliver(claimed, retry_state='output')
        if claimed and job["state"] == 'input':
            self.kick(job["bot_id"])

    def kick(self, bot_id):
        if not bot_id:
            return
        self._recover_interrupted(bot_id)
        with closing(self.bot._db()) as db, db:
            if time.monotonic() >= self.next_prune:
                self._prune(db)
                self.next_prune = time.monotonic() + REQUEST_PRUNE_INTERVAL
            progress = db.execute(PROGRESS_JOBS + ' LIMIT 1', (bot_id,)).fetchone()
            pending = db.execute("SELECT 1 FROM bot_image_requests WHERE bot_id=? AND state IN ('queued','ready')",
                                 (bot_id,)).fetchone()
        if progress:
            self.progress_wakeup.set()
            self.start_worker(self.progress_lock, self._progress, 'bomia-image-progress', bot_id)
        if pending and self.available:
            self.start_worker(self.generation_lock, self._work, 'bomia-codex-image', bot_id)
        self.prompt_tests.kick()

    @staticmethod
    def start_worker(lock_path, target, name, *args):
        try:
            lock = WorkerLock(lock_path)
        except BotError:
            return
        try:
            threading.Thread(target=target, args=(*args, lock), name=name, daemon=True).start()
        except Exception:
            lock.close()
            raise

    def _progress(self, bot_id, lock):
        with lock:
            try:
                client = self.bot._messaging_client(bot_id)
            except BotError:
                return
            while True:
                self.progress_wakeup.clear()
                with closing(self.bot._db()) as db:
                    jobs = db.execute(PROGRESS_JOBS, (bot_id,)).fetchall()
                active = False
                now = time.time()
                for job in jobs:
                    state = job['state']
                    in_progress = state in {'queued', 'generating', 'ready', 'delivering'}
                    active |= in_progress
                    already_late = job['progress_stage'].endswith(':late')
                    late = in_progress and (already_late or now - job['created_at'] >= PROGRESS_SLOW_AFTER)
                    stage = f'{state}:late' if late else state
                    if stage == job['progress_stage']:
                        continue
                    text = '📸 عکست هنوز توی صف ساخت قرار داره.' if late and state == 'queued' else PROGRESS_TEXT[state]
                    if late and not already_late:
                        text += '\n⏳ بیشتر از دو دقیقه گذشته. درخواستت هنوز در جریانه.'
                    try:
                        client.call('editMessageText', chat_id=job['chat_id'], message_id=job['status_message_id'],
                                    text=text, request_timeout=4)
                    except BotError:
                        pass  # A status edit is optional, including when its receipt was deleted.
                    with closing(self.bot._db()) as db, db:
                        db.execute('UPDATE bot_image_requests SET progress_stage=? WHERE id=?', (stage, job['id']))
                if not active:
                    return
                self.progress_wakeup.wait(1)

    def _work(self, bot_id, lock):
        with lock:
            while True:
                with closing(self.bot._db()) as db, db:
                    self._prune(db)
                    row = db.execute("""SELECT * FROM bot_image_requests WHERE bot_id=? AND state IN ('queued','ready')
                        AND (status_message_id IS NOT NULL OR created_at<?)
                        ORDER BY state != 'ready', created_at LIMIT 1""", (bot_id, time.time() - RECEIPT_GRACE)).fetchone()
                    if row is None:
                        return
                job = dict(row)
                if job['state'] == 'ready':
                    try:
                        delivery_lock = WorkerLock(self.delivery_lock)
                    except BotError:
                        return  # Leave the result in the queue for the next poll.
                    with delivery_lock:
                        preview = None if job['result_preview'] else request_preview(job['image'])
                        if self._finish(job, 'delivering', image=job['image'], preview=preview):
                            job['state'] = 'delivering'
                            try:
                                self._deliver(job)
                            except BotError:
                                pass  # Delivery already recorded the outcome.
                else:
                    preview = None if job['source_preview'] else request_preview(job['image'])
                    if self._finish(job, 'generating', image=job['image'], preview=preview):
                        job['state'] = 'generating'
                        self._generate(job)

    def _generate(self, job):
        try:
            client = self.bot._messaging_client(job['bot_id'])
            self._credit_user(job["bot_id"], job["chat_id"])
            with telegram_chat_action(client, job['chat_id'], 'typing'):
                clean = self.generate_result(job['image'], job['prompt'], greeting_card=bool(job['greeting_card']),
                                             card_text=job['card_text'])
            self._finish(job, 'ready', image=clean, preview=request_preview(clean))
        except (BotError, OSError, sqlite3.Error, ValueError) as error:
            reason = str(error) if isinstance(error, BotError) else "ساخت یا بررسی تصویر کامل نشد."
            if self._finish(job, 'failed', reason):
                self._notify(job, "ساخت تصویر کامل نشد. اعتباری کم نشد. می‌توانید دوباره تلاش کنید.")

    def _deliver(self, job, *, retry_state=None):
        bot_id, chat_id = job["bot_id"], job["chat_id"]
        try:
            client = self.bot._messaging_client(bot_id)
            size = OUTPUT_SIZE if job["greeting_card"] else output_size_for_prompt(job["prompt"])
            photo = telegram_photo(normalize_result(job["image"], size) if size else job["image"])
            menu = self.bot.menu.next_image_keyboard()
            balance, _ = self.bot.audience.credits.charge_success(bot_id, chat_id, job["id"])
        except (BotError, OSError, sqlite3.Error) as error:
            reason = str(error) if isinstance(error, BotError) else "آماده‌سازی ارسال کامل نشد."
            if retry_state:
                self._finish(job, retry_state, reason, image=job['image'])
            elif self._finish(job, 'failed', reason):
                self._notify(job, "آماده‌سازی ارسال تصویر کامل نشد. اعتباری کم نشد.")
            raise BotError(reason) from None
        try:
            result_label = "کارت تبریکت 💌" if job['greeting_card'] else "تصویرت 🎨"
            with telegram_chat_action(client, chat_id, 'upload_photo'):
                sent = client.call("sendPhoto", chat_id=chat_id, photo=photo, request_timeout=PHOTO_DELIVERY_TIMEOUT,
                                   caption=(f"✨ آماده شد! اینم {result_label}\n💳 اعتبار باقی‌مانده: {fa_digits(balance)}"
                                            "\n\nبرای ساخت عکس بعدی، دکمهٔ زیر رو بزن. 🌱"),
                                   reply_markup=menu)
            if not isinstance(sent, dict) or not sent.get("message_id"):
                raise BotError("تلگرام ارسال تصویر را تأیید نکرد.")
        except BotError as error:
            if 400 <= error.code < 500:
                if self._finish(job, 'failed', str(error), refund=True):
                    self._notify(job, "تلگرام تصویر را نپذیرفت. هزینه ساخت به موجودی‌ات برگشت.")
            else:
                # A lost response can still mean Telegram accepted the photo.
                self._finish(job, 'delivery_unknown', str(error))
            raise
        self._finish(job, 'delivered')
