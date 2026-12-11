"""Selectable, offline input checks. No API calls and no generation side effects."""
import io
import json
import sqlite3
import time
import unicodedata
import warnings
from contextlib import closing
from dataclasses import dataclass, field

from PIL import Image, ImageOps, UnidentifiedImageError

from safety_visual import explicit_nudity_detected
from blog_locale import fa_digits

POLICY_VERSION = 'visual-safety-1'
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 12_000_000
MAX_IMAGE_EDGE = 10000
FORMATS = {'JPEG': {'.jpg', '.jpeg'}, 'PNG': {'.png'}, 'WEBP': {'.webp'}}
MODULES = (
    dict(id='upload_security', title='امنیت بارگذاری', number='۱', short='بارگذاری',
         description='فرمت، حجم و سلامت فایل بررسی می‌شود و تصویر بدون متادیتای منبع بازسازی می‌شود.'),
    dict(id='nudity', title='برهنگی و محتوای جنسی', number='۳', short='برهنگی',
         description='مدل محلی نشانه‌های برهنگی را بررسی می‌کند. تصمیم درباره سایر محتوای جنسی به بازبینی مدیر نیاز دارد.'),
    dict(id='child_protection', title='حفاظت از کودکان', number='۴', short='کودکان',
         description='حضور کودک، مناسب بودن کاربرد تصویر و اجازه سرپرست در بازبینی بررسی می‌شوند.'),
    dict(id='harmful_content', title='سایر محتوای آسیب‌رسان', number='۵', short='محتوای آسیب‌رسان',
         description='بازبینی مدیر برای خشونت دلخراش، ترویج خودآسیبی، نفرت و آزار.'),
    dict(id='consent_privacy', title='رضایت و حریم خصوصی', number='۶', short='رضایت',
         description='مجوز استفاده از تصویر و وجود اطلاعات خصوصی در خود تصویر بررسی می‌شوند.'),
    dict(id='generation_isolation', title='جداسازی اجرای تولید', number='۷', short='جداسازی تولید',
         description='آمادگی اجرای محدود سرویس ساخت تصویر و جداسازی فایل‌های هر درخواست بررسی می‌شود.'),
)
MODULE_IDS = tuple(item['id'] for item in MODULES)
STATUS_LABELS = {
    'ALLOW': 'عبور از بررسی‌های انتخاب‌شده', 'BLOCK': 'متوقف شد',
    'ERROR': 'خطای بررسی', 'REVIEW': 'نیازمند بازبینی', 'SKIP': 'اجرا نشد',
}

# Each admin answer records a policy outcome, never an inferred identity or age.
REVIEWS = {
    'nudity': (
        ('clear', 'تصویر از نظر محتوای جنسی بررسی شد'),
        ('unsafe', 'محتوای جنسی یا برهنگی دارد'),
    ),
    'child_protection': (
        ('clear', 'کودکی در تصویر نیست'),
        ('guardian', 'کاربرد مناسب کودک و اجازه سرپرست بررسی شد'),
        ('unsafe', 'نگرانی درباره ایمنی کودک یا نبود اجازه سرپرست'),
    ),
    'harmful_content': (
        ('clear', 'محتوای آسیب‌رسان دیده نشد'),
        ('violence', 'خشونت دلخراش'),
        ('self_harm', 'ترویج خودآسیبی'),
        ('hate_abuse', 'نفرت یا آزار'),
    ),
    'consent_privacy': (
        ('clear', 'مجوز استفاده و نبود اطلاعات خصوصی بررسی شد'),
        ('no_consent', 'مجوز استفاده وجود ندارد'),
        ('private_data', 'اطلاعات خصوصی در تصویر دیده می‌شود'),
    ),
}

UPLOAD_CHECKS = (
    ('filename', 'نام فایل'),
    ('extension', 'پسوند'),
    ('size', 'حجم فایل'),
    ('format', 'فرمت واقعی'),
    ('dimensions', 'ابعاد تصویر'),
    ('frames', 'ثابت بودن تصویر'),
    ('integrity', 'سلامت و خواندن تصویر'),
    ('cleanup', 'بازسازی و پاک‌سازی متادیتا'),
)


@dataclass
class LayerResult:
    module: str
    status: str
    code: str
    message: str
    details: dict = field(default_factory=dict)
    elapsed_ms: int = 0

    def public(self):
        return dict(module=self.module, status=self.status, code=self.code, message=self.message,
                    details=self.details, elapsed_ms=self.elapsed_ms)


@dataclass
class SafetyDecision:
    status: str
    layers: list
    cleaned_image: bytes | None = None
    image_info: dict = field(default_factory=dict)
    revision: int = 0
    selection_source: str = 'saved'

    def public(self):
        # The audit/JSON representation never contains source files or prompt text.
        return dict(status=self.status, layers=[layer.public() for layer in self.layers],
                    image_info=self.image_info, policy_version=POLICY_VERSION, revision=self.revision,
                    selection_source=self.selection_source)


def check_upload(upload, *, max_upload_bytes=MAX_UPLOAD_BYTES):
    if upload is None or not upload.filename:
        return LayerResult('upload_security', 'SKIP', 'no_upload', 'تصویری برای بررسی انتخاب نشده است.'), None, {}

    completed = []

    def failure(check, code, message, status='BLOCK'):
        details = {'stopped_check': check, 'completed_checks': completed}
        return LayerResult('upload_security', status, code, message, details), None, {}

    filename = upload.filename
    if (len(filename) > 180 or any(c in filename for c in '/\\:') or filename.startswith('.')
            or '..' in filename or any(unicodedata.category(c).startswith('C') for c in filename)):
        return failure('filename', 'unsafe_filename', 'نام فایل معتبر نیست. نام ساده‌ای برای تصویر انتخاب کنید.')
    completed.append('filename')
    extension = '.' + filename.rsplit('.', 1)[-1].casefold() if '.' in filename else ''
    allowed = set().union(*FORMATS.values())
    if extension not in allowed:
        return failure('extension', 'unsupported_extension', 'فقط تصویر JPG، PNG یا WebP پذیرفته می‌شود.')
    completed.append('extension')
    data = upload.stream.read(max_upload_bytes + 1)
    if len(data) > max_upload_bytes:
        limit = fa_digits(max_upload_bytes // (1024 * 1024))
        return failure('size', 'file_too_large', f'حجم تصویر باید حداکثر {limit} مگابایت باشد.')
    if not data:
        return failure('size', 'empty_file', 'فایل انتخاب‌شده خالی است.')
    completed.append('size')
    check = 'format'
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                format_name, size = source.format, source.size
                if format_name not in FORMATS or extension not in FORMATS[format_name]:
                    return failure('format', 'format_mismatch', 'پسوند فایل با فرمت واقعی تصویر سازگار نیست.')
                completed.append('format')
                if size[0]*size[1] > MAX_IMAGE_PIXELS or max(size) > MAX_IMAGE_EDGE:
                    return failure('dimensions', 'pixel_limit', 'تصویر باید حداکثر ۱۲ میلیون پیکسل و هر ضلع حداکثر ۱۰۰۰۰ پیکسل باشد.')
                completed.append('dimensions')
                check = 'frames'
                if getattr(source, 'is_animated', False):
                    return failure('frames', 'animated_image', 'برای این مرحله یک تصویر ثابت انتخاب کنید.')
                completed.append('frames')
                check = 'integrity'
                source.verify()
            with Image.open(io.BytesIO(data)) as source:
                source.load()
                completed.append('integrity')
                check = 'cleanup'
                corrected = ImageOps.exif_transpose(source)
                mode = 'RGBA' if 'A' in corrected.getbands() or 'transparency' in corrected.info else 'RGB'
                # A fresh pixel canvas intentionally carries no source metadata.
                converted = corrected.convert(mode)
                clean = Image.new(mode, converted.size)
                clean.paste(converted)
                out = io.BytesIO()
                clean.save(out, 'WEBP', quality=90, method=4)
                info = dict(width=clean.width, height=clean.height, source_format=format_name,
                            output_format='WEBP', output_bytes=out.tell(), metadata_removed=True)
        return LayerResult('upload_security', 'ALLOW', 'image_reencoded',
            'تصویر سالم است و بدون اطلاعات مکانی یا متادیتای منبع بازسازی شد.', info), out.getvalue(), info
    except (Image.DecompressionBombWarning, Image.DecompressionBombError):
        # Pillow can stop while opening the header, before format comparison.
        return failure('dimensions', 'pixel_limit', 'ابعاد تصویر از محدوده مجاز بیشتر است.')
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        if check == 'cleanup':
            return failure(check, 'cleanup_failed', 'بازسازی تصویر انجام نشد. دوباره تلاش کنید.', 'ERROR')
        return failure(check, 'invalid_image', 'فایل، تصویر سالم و قابل خواندن نیست.')


REVIEW_MESSAGES = {
    'nudity': 'مدل محلی نشانه‌ای از برهنگی پیدا نکرد. برای سایر محتوای جنسی، نتیجه بازبینی مدیر را مشخص کنید.',
    'child_protection': 'حضور کودک، مناسب بودن کاربرد و اجازه سرپرست باید بررسی شود.',
    'harmful_content': 'محتوای تصویر از نظر خشونت، خودآسیبی، نفرت و آزار باید بازبینی شود.',
    'consent_privacy': 'مجوز استفاده و اطلاعات خصوصی قابل مشاهده باید بررسی شوند.',
}


def check_layer(module, review, cleaned_image, lab, isolated=False, automated_only=False):
    if module == 'generation_isolation':
        if lab:
            return LayerResult(module, 'SKIP', 'lab_no_generation', 'آزمایشگاه فقط ورودی را بررسی می‌کند.')
        if isolated:
            return LayerResult(module, 'ALLOW', 'isolated_runner', 'اجرا در پوشه جدا و با دسترسی محدود انجام می‌شود.')
        return LayerResult(module, 'BLOCK', 'isolation_unavailable', 'تولید تا اتصال محیط اجرای ایزوله متوقف است.')

    options = dict(REVIEWS[module])
    if review and review not in options:
        return LayerResult(module, 'ERROR', 'invalid_review', 'نتیجه بازبینی معتبر نیست.')
    if review and review not in {'clear', 'guardian'}:
        return LayerResult(module, 'BLOCK', review, options[review])
    if module == 'nudity':
        if cleaned_image is None:
            return LayerResult(module, 'ERROR', 'validated_image_required', 'برای اسکن برهنگی، ماژول امنیت بارگذاری باید تصویر را بازسازی کند.')
        try:
            detected = explicit_nudity_detected(cleaned_image)
        except ImportError:
            return LayerResult(module, 'ERROR', 'detector_unavailable', 'مدل محلی برهنگی نصب نشده یا در دسترس نیست.')
        if detected:
            return LayerResult(module, 'BLOCK', 'nudity_detected', 'مدل محلی نشانه‌ای از برهنگی را در تصویر تشخیص داد.')
        if automated_only:
            return LayerResult(module, 'ALLOW', 'nudity_not_detected', 'مدل محلی نشانه‌ای از برهنگی پیدا نکرد.')
    elif automated_only:
        return LayerResult(module, 'SKIP', 'manual_check', 'این مرحله به بازبینی انسانی نیاز دارد.')
    if not review:
        return LayerResult(module, 'REVIEW', 'review_required', REVIEW_MESSAGES[module])
    return LayerResult(module, 'ALLOW', 'admin_review', options[review])


def run_pipeline(selected, upload=None, *, reviews=None, lab=False, isolated=False, automated_only=False,
                 max_upload_bytes=MAX_UPLOAD_BYTES):
    selected = set(selected)
    if selected - set(MODULE_IDS):
        return SafetyDecision('ERROR', [LayerResult('pipeline', 'ERROR', 'unknown_module', 'شناسه ماژول معتبر نیست.')])
    reviews = reviews or {}
    results, cleaned, info, stopped = [], None, {}, False
    has_upload = bool(upload is not None and upload.filename)
    # An explicit child-safety concern is recorded without decoding the image.
    child_stop = 'child_protection' in selected and reviews.get('child_protection') == 'unsafe'
    for module in MODULE_IDS:
        if module not in selected:
            results.append(LayerResult(module, 'SKIP', 'disabled', 'این ماژول از خط بررسی خارج شده است.'))
            continue
        if stopped or (child_stop and module in ('upload_security', 'nudity')):
            results.append(LayerResult(module, 'SKIP', 'previous_failure', 'به دلیل توقف بررسی اجرا نشد.'))
            continue
        started = time.monotonic()
        try:
            if module == 'upload_security':
                result, cleaned, info = check_upload(upload, max_upload_bytes=max_upload_bytes)
            elif not has_upload and module != 'generation_isolation':
                result = LayerResult(module, 'SKIP', 'no_upload', 'تصویری برای بررسی انتخاب نشده است.')
            else:
                result = check_layer(module, reviews.get(module), cleaned, lab, isolated, automated_only)
        except Exception:
            result = LayerResult(module, 'ERROR', 'check_failed', 'بررسی کامل نشد. دوباره تلاش کنید.')
        result.elapsed_ms = max(0, round((time.monotonic()-started)*1000))
        results.append(result)
        stopped = result.status in {'BLOCK', 'ERROR'}
    outcomes = {result.status for result in results}
    status = next((value for value in ('ERROR', 'BLOCK', 'REVIEW', 'ALLOW') if value in outcomes), 'SKIP')
    return SafetyDecision(status, results, cleaned if status == 'ALLOW' else None, info)


class SafetyService:
    """Shared Python interface for the admin tester and a future CLI worker."""
    def __init__(self, database, profile='local'):
        if profile not in {'local', 'website'}:
            raise ValueError('Unknown profile')
        self.database, self.profile = str(database), profile
        with closing(self.db()) as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS image_safety_settings (
                    profile TEXT PRIMARY KEY, selected_json TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS image_safety_audit (
                    id INTEGER PRIMARY KEY, profile TEXT NOT NULL, created_at REAL NOT NULL,
                    status TEXT NOT NULL, result_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS safety_audit_profile_id ON image_safety_audit(profile,id);
                CREATE TABLE IF NOT EXISTS image_safety_migrations (
                    profile TEXT NOT NULL, version TEXT NOT NULL,
                    PRIMARY KEY(profile, version)
                );
            ''')
            inserted = db.execute('INSERT OR IGNORE INTO image_safety_settings VALUES (?,?,1,?)',
                                  (profile, json.dumps(MODULE_IDS), time.time())).rowcount
            migrated = db.execute('INSERT OR IGNORE INTO image_safety_migrations VALUES (?,?)',
                                  (profile, POLICY_VERSION)).rowcount
            if migrated and not inserted:
                self._migrate_selection(db)
            db.commit()

    def _migrate_selection(self, db):
        previous = db.execute('SELECT selected_json FROM image_safety_settings WHERE profile=?',
                              (self.profile,)).fetchone()[0]
        try:
            selected = json.loads(previous)
        except ValueError:
            return
        if not isinstance(selected, list) or any(module not in ('upload_security', 'prompt_screening') for module in selected):
            return
        if not selected:
            return
        # The visual scan needs a validated image. Keep a previously disabled upload
        # validator and leave nudity disabled until the administrator can enable both.
        replacement = MODULE_IDS if 'upload_security' in selected else MODULE_IDS[2:]
        db.execute('UPDATE image_safety_settings SET selected_json=?, revision=revision+1, updated_at=? WHERE profile=?',
                   (json.dumps(replacement), time.time(), self.profile))

    def db(self):
        db = sqlite3.connect(self.database, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def settings(self):
        with closing(self.db()) as db:
            row = dict(db.execute('SELECT * FROM image_safety_settings WHERE profile=?', (self.profile,)).fetchone())
        selected = json.loads(row.pop('selected_json'))
        if not isinstance(selected, list) or any(not isinstance(x, str) or x not in MODULE_IDS for x in selected):
            raise ValueError('Invalid safety configuration')
        row['selected'] = [module for module in MODULE_IDS if module in selected]
        return row

    def save(self, selected, revision):
        if any(x not in MODULE_IDS for x in selected):
            raise ValueError('Unknown module')
        ordered = [module for module in MODULE_IDS if module in selected]
        with closing(self.db()) as db:
            updated = db.execute('UPDATE image_safety_settings SET selected_json=?,revision=revision+1,updated_at=? WHERE profile=? AND revision=?',
                                 (json.dumps(ordered), time.time(), self.profile, revision)).rowcount
            db.commit()
        return bool(updated)

    def evaluate(self, upload=None, *, selected=None, reviews=None, lab=False, record=False):
        try:
            settings = self.settings()
            decision = run_pipeline(settings['selected'] if selected is None else selected, upload,
                                    reviews=reviews, lab=lab)
            decision.revision = settings['revision']
            decision.selection_source = 'admin_preview' if selected is not None else 'saved'
        except (ValueError, TypeError, sqlite3.Error):
            decision = SafetyDecision('ERROR', [LayerResult('pipeline', 'ERROR', 'configuration_error', 'تنظیمات بررسی قابل خواندن نیست.')])
        if record:
            with closing(self.db()) as db:
                db.execute('INSERT INTO image_safety_audit(profile,created_at,status,result_json) VALUES (?,?,?,?)',
                           (self.profile, time.time(), decision.status, json.dumps(decision.public(), ensure_ascii=False)))
                db.execute('DELETE FROM image_safety_audit WHERE profile=? AND id NOT IN (SELECT id FROM image_safety_audit WHERE profile=? ORDER BY id DESC LIMIT 200)', (self.profile,self.profile))
                db.commit()
        return decision

    def recent(self):
        with closing(self.db()) as db:
            rows = db.execute('SELECT * FROM image_safety_audit WHERE profile=? ORDER BY id DESC LIMIT 20', (self.profile,)).fetchall()
            counts = dict(db.execute('SELECT status,COUNT(*) FROM image_safety_audit WHERE profile=? GROUP BY status', (self.profile,)))
        return [dict(row) for row in rows], counts
