"""Thumbnails and before-and-after examples for the website picker."""

import json
import unicodedata
from dataclasses import dataclass
from pathlib import Path


_PERSIAN_LETTERS = str.maketrans("يىك", "ییک", "\u200c\u200d")


def _title_key(title):
    return " ".join(unicodedata.normalize("NFKC", title).translate(_PERSIAN_LETTERS).split())


_THUMBNAILS = {
    _title_key(title): slug
    for title, slug in (
        ("تولد پرنسسی", "birthday-princess"),
        ("مینیمال و آتلیه‌ای", "birthday-minimal"),
        ("فضای باز", "birthday-garden"),
        ("شاد و پرانرژی", "birthday-colorful"),
        ("لوکس", "birthday-luxury"),
        ("کنار استخر", "birthday-poolside"),
        ("عکاسی فشن", "studio-fashion"),
        ("عکاسی تبلیغاتی", "studio-advertising"),
        ("عکاسی مدلینگ", "studio-modeling"),
        ("ورزشی", "sports"),
        ("خیابان‌های اروپایی", "travel-europe"),
        ("کافه و رستوران", "travel-cafe"),
        ("دنیای پری‌ها", "children-fairies"),
        ("قهرمانان کوچک", "children-heroes"),
        ("قصه‌های حیوانات", "children-animal-stories"),
        ("شاهزاده و پرنسس", "children-royal"),
        ("دنیای اسباب‌بازی‌ها", "children-toys"),
        ("ماجراجویی کودکانه", "children-adventure"),
        ("دنیای جادویی", "dream-magic"),
        ("کهکشان و فضا", "dream-space"),
        ("پریان و موجودات افسانه‌ای", "dream-fairy"),
        ("دنیای زیر آب", "dream-underwater"),
        ("سرزمین‌های خیالی", "dream-worlds"),
        ("رویاهای سورئال", "dream-surreal"),
        ("سبک نوستالژیک دهه ۶۰", "history-eighties"),
        ("عکس‌های قدیمی و کلاسیک", "history-classic"),
        ("دوران ویکتوریایی", "history-victorian"),
        ("سبک رترو", "history-retro"),
        ("خاطرات کودکی", "history-childhood"),
        ("ایران قدیم", "history-iran"),
        ("عشق و عاشقی", "couple-romance"),
        ("عکس نامزدی", "couple-engagement"),
        ("عروس و داماد", "couple-wedding"),
        ("سالگرد ازدواج", "couple-anniversary"),
        ("دوستی صمیمی", "couple-friends"),
        ("زوج در سفر", "couple-travel"),
        ("پرتره خانوادگی", "family-portrait"),
        ("مادر و فرزند", "family-mother"),
        ("پدر و فرزند", "family-father"),
        ("عکس سه‌نسلی", "family-generations"),
        ("دورهمی خانوادگی", "family-gathering"),
        ("خاطرات خانوادگی", "family-memories"),
        ("سبک انیمه", "cartoon-anime"),
        ("سبک دیزنی", "cartoon-fairytale"),
        ("کارتونی سه‌بعدی", "cartoon-3d"),
        ("سبک پیکسار", "cartoon-cinematic"),
        ("کاریکاتور", "cartoon-caricature"),
        ("آواتار فانتزی", "cartoon-avatar"),
        ("استایل کلاسیک", "fashion-classic"),
        ("استایل مدرن", "fashion-modern"),
        ("استایل خیابانی", "fashion-street"),
        ("لباس سنتی و محلی", "fashion-traditional"),
        ("استایل لاکچری", "fashion-luxury"),
        ("استایل فانتزی", "fashion-fantasy"),
        ("پرتره در طبیعت", "travel-nature"),
        ("کنار دریا", "travel-seaside"),
        ("کوهستان و جنگل", "travel-mountains"),
        ("مکان‌های تاریخی", "travel-historic"),
        ("حذف پس‌زمینه", "product-cutout"),
        ("تغییر پس‌زمینه", "product-background"),
        ("عکس دوستان صمیمی", "friends-portrait"),
        ("جشن تولد دوستانه", "friends-birthday"),
        ("خاطرات مدرسه و دانشگاه", "friends-school"),
        ("سفر دوستانه", "friends-trip"),
        ("گروه دوستان", "friends-group"),
        ("لحظات خنده و شادی", "friends-laughing"),
        ("جشن تولد", "celebration-birthday"),
        ("جشن فارغ‌التحصیلی", "celebration-graduation"),
        ("جشن عروسی", "celebration-wedding"),
        ("جشن سالگرد", "celebration-anniversary"),
        ("جشن نوروز", "celebration-nowruz"),
        ("افزایش کیفیت تصویر", "product-sharpness"),
        ("بهار و شکوفه‌ها", "season-spring"),
        ("تابستان و ساحل", "season-summer"),
        ("پاییز و برگ‌های رنگی", "season-autumn"),
        ("زمستان و برف", "season-winter"),
        ("طبیعت چهارفصل", "season-four-seasons"),
        ("گل‌ها و باغ‌های رنگارنگ", "season-garden"),
        ("حذف اشیای اضافی", "product-remove-objects"),
        ("تغییر رنگ و نور", "product-lighting"),
    )
}

_STUDIO_BIRTHDAY_RESULTS = {
    "birthday-lilac": "birthday-princess-after.webp",
    "birthday-amber": "birthday-luxury-after.webp",
}


@dataclass(frozen=True)
class StudioComparison:
    title: str
    before: str
    after: str
    source_alt: str
    result_alt: str
    frame: str = "portrait"
    uncropped: bool = False

    @property
    def wide(self):
        return self.frame == "wide"


_STYLE_COLLECTION = json.loads((Path(__file__).resolve().parent / "content/cinematic-and-art-styles.json").read_text(encoding="utf-8"))
_STYLE_EXAMPLES = {
    _title_key(style["title"]): (
        f"images/style-thumbnails/{style['asset']}-preview.webp",
        StudioComparison(style["caption"], _STYLE_COLLECTION["reference"],
                         f"images/style-thumbnails/{style['asset']}-after.webp",
                         _STYLE_COLLECTION["reference_alt"], style["alt"],
                         frame="wide" if style["frame"] == "16:9" else "portrait"),
    )
    for style in _STYLE_COLLECTION["styles"]
}

_CATALOG_PREVIEWS = {
    _title_key(sample["title"]).replace(" ", ""): (
        sample["thumbnail"],
        StudioComparison(sample["caption"], sample["before"], sample["after"],
                         sample["source_alt"], sample["result_alt"], frame=sample["shape"], uncropped=True),
    )
    for sample in json.loads((Path(__file__).resolve().parent / "content/studio-style-previews.json").read_text(encoding="utf-8"))
}


_STUDIO_BIRTHDAY_EXAMPLES = {
    _title_key(title): StudioComparison(
        caption,
        f"images/comparisons/{source}-before.webp",
        f"images/style-thumbnails/birthday-{slug}-after.webp",
        source_alt,
        result_alt,
    )
    for title, slug, source, caption, source_alt, result_alt in (
        ("مینیمال و آتلیه‌ای", "minimal", "birthday-amber", "تولد مینیمال در آتلیه",
         "مرد با عینک و پیراهن قهوه‌ای در خانه", "همان مرد در آتلیه با کیک کوچک و نور پنجره"),
        ("فضای باز", "garden", "birthday-lilac", "تولد در باغ",
         "زن با لباس آجری در یک قاب خانگی", "همان زن کنار گل‌ها و میز تولد در باغ"),
        ("شاد و پرانرژی", "colorful", "portrait-editorial", "تولد با رنگ‌های شاد",
         "مرد با تی‌شرت سبز در برابر دیوار ساده", "همان مرد با روبان و کیک در چیدمان آبی و نارنجی"),
        ("کنار استخر", "poolside", "portrait-editorial", "تولد کنار استخر",
         "مرد با تی‌شرت سبز در برابر دیوار ساده", "همان مرد کنار استخر با چتر راه‌راه و کیک تولد"),
    )
}


def thumbnail_for_style(title):
    key = _title_key(title)
    collection = _CATALOG_PREVIEWS.get(key.replace(" ", "")) or _STYLE_EXAMPLES.get(key)
    if collection:
        return collection[0]
    slug = _THUMBNAILS.get(key)
    return f"images/style-thumbnails/{slug}.webp" if slug else None


def studio_comparison(example=None, *, title=""):
    if example is None:
        key = _title_key(title)
        collection = _CATALOG_PREVIEWS.get(key.replace(" ", "")) or _STYLE_EXAMPLES.get(key)
        return collection[1] if collection else _STUDIO_BIRTHDAY_EXAMPLES.get(key)
    birthday_result = _STUDIO_BIRTHDAY_RESULTS.get(example.slug)
    after = (f"images/style-thumbnails/{birthday_result}" if birthday_result
             else example.result_image)
    return StudioComparison(example.title, example.source_image, after, example.source_alt, example.result_alt,
                            frame=example.format, uncropped=example.format != "portrait" or bool(example.result_asset))
