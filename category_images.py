"""Private, validated category images, usable by a bot running on localhost."""
import io
import re
import secrets
import sqlite3
import warnings
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from bot_common import BotError

MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_NAME = re.compile(r"[a-f0-9]{32}\.jpg\Z")


@dataclass(frozen=True)
class PhotoUpload:
    data: bytes = field(repr=False)
    filename: str = "preview.jpg"


class CategoryImages:
    def __init__(self, database):
        self.database = str(Path(database).resolve())
        self.directory = Path(database).resolve().parent / "category-images"
        with closing(self._db()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_photo_cache (
                bot_id INTEGER NOT NULL, image_file TEXT NOT NULL, file_id TEXT NOT NULL,
                PRIMARY KEY (bot_id, image_file)
            )""")

    def _db(self):
        return sqlite3.connect(self.database, timeout=10)

    def _cached_file_id(self, bot_id, name):
        try:
            with closing(self._db()) as db:
                row = db.execute("SELECT file_id FROM telegram_photo_cache WHERE bot_id=? AND image_file=?",
                                 (bot_id, name)).fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None  # Cache failure must not prevent ordinary uploading.

    def _forget_file_id(self, bot_id, name, file_id):
        try:
            with closing(self._db()) as db, db:
                db.execute("DELETE FROM telegram_photo_cache WHERE bot_id=? AND image_file=? AND file_id=?",
                           (bot_id, name, file_id))
        except sqlite3.Error:
            pass

    def _remember_photo(self, bot_id, name, message):
        photos = message.get("photo", []) if isinstance(message, dict) else []
        if not isinstance(photos, list):
            return
        candidates = [photo for photo in photos if isinstance(photo, dict)
                      and isinstance(photo.get("file_id"), str) and 0 < len(photo["file_id"]) <= 4096]
        if not candidates:
            return
        photo = max(candidates, key=lambda item: (item.get("width", 0) * item.get("height", 0),
                                                 item.get("file_size", 0)))
        try:
            with closing(self._db()) as db, db:
                db.execute("""INSERT INTO telegram_photo_cache(bot_id,image_file,file_id) VALUES (?,?,?)
                    ON CONFLICT(bot_id,image_file) DO UPDATE SET file_id=excluded.file_id""",
                           (bot_id, name, photo["file_id"]))
        except sqlite3.Error:
            pass  # The message already arrived; never retry it due to a cache write.

    def send_photo(self, client, bot_id, name, **payload):
        # Uploaded assets have immutable random names. A replacement naturally
        # has a new key, and Telegram file_ids are valid only for the same bot.
        self.path(name)
        file_id = self._cached_file_id(bot_id, name) if bot_id else None
        if file_id:
            try:
                return client.call("sendPhoto", photo=file_id, **payload)
            except BotError as error:
                if error.code != 400:
                    raise  # Never re-upload on timeouts, blocked users or rate limits.
                self._forget_file_id(bot_id, name, file_id)
        message = client.call("sendPhoto", photo=self.photo(name), **payload)
        if bot_id:
            self._remember_photo(bot_id, name, message)
        return message

    def path(self, name):
        if not IMAGE_NAME.fullmatch(name or ""):
            raise BotError("تصویر ذخیره‌شده معتبر نیست.")
        path = self.directory / name
        if path.resolve().parent != self.directory.resolve():
            raise BotError("مسیر تصویر معتبر نیست.")
        return path

    def save(self, upload):
        data = upload.stream.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise BotError("حجم تصویر باید حداکثر ۵ مگابایت باشد.")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(data)) as source:
                    width, height = source.size
                    if (source.format not in {"JPEG", "PNG", "WEBP"}
                            or min(width, height) < 1 or width * height > 24_000_000
                            or max(width, height) / min(width, height) > 20):
                        raise BotError("یک تصویر JPG، PNG یا WebP با ابعاد معمولی و حداکثر ۲۴ مگاپیکسل انتخاب کنید.")
                    source.load()
                    image = ImageOps.exif_transpose(source).convert("RGBA")
                    image.thumbnail((2560, 2560))
                    background = Image.new("RGB", image.size, "white")
                    background.paste(image, mask=image.getchannel("A"))
                    output = io.BytesIO()
                    for quality in (90, 80, 70):
                        output.seek(0)
                        output.truncate()
                        background.save(output, format="JPEG", quality=quality, optimize=True)
                        if output.tell() <= MAX_IMAGE_BYTES:
                            break
                    else:
                        raise BotError("تصویر بزرگ است؛ نسخه کوچک‌تری انتخاب کنید.")
        except (UnidentifiedImageError, OSError, ValueError,
                Image.DecompressionBombWarning, Image.DecompressionBombError):
            raise BotError("فایل انتخاب‌شده یک تصویر سالم و پشتیبانی‌شده نیست.") from None
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = secrets.token_hex(16) + ".jpg"
        with self.path(name).open("xb") as saved:
            saved.write(output.getvalue())
        return name

    def photo(self, name):
        try:
            return PhotoUpload(self.path(name).read_bytes())
        except OSError:
            raise BotError("تصویر این دسته پیدا نشد. آن را دوباره در پنل بارگذاری کنید.",400) from None

    def discard_uncommitted(self, name):
        self.path(name).unlink(missing_ok=True)
