"""Curated comparisons made with fictional inputs and the Bomia image pipeline."""

import json
from dataclasses import dataclass
from pathlib import Path

from studio_thumbnails import studio_comparison


GROUPS = {
    'yalda': 'یلدا',
    'birthday': 'تولد و جشن',
    'portrait': 'پرتره آتلیه‌ای',
    'art': 'تصویرسازی هنری',
    'cinema': 'قاب سینمایی',
    'restoration': 'ترمیم عکس',
    'product': 'عکس محصول',
}
PAYLOAD_PREFIX = 'gallery_'
GROUP_URL_SLUGS = {
    'yalda': 'عکس-یلدا',
    'birthday': 'عکس-تولد',
    'portrait': 'پرتره',
    'restoration': 'ترمیم-عکس-قدیمی',
    'product': 'عکس-محصول',
    'art': 'تصویرسازی-هنری',
    'cinema': 'عکس-سینمایی',
}

COLLECTIONS = ('portrait', 'birthday', 'product', 'art', 'cinema', 'restoration')
COLLECTION_DESCRIPTIONS = {
    'portrait': 'نمونه‌های قبل و بعد پرتره با هوش مصنوعی، از عکس کاری و لباس محلی تا پرترهٔ سه‌نسلی در نور آتلیه.',
    'birthday': 'عکس تولد، یلدا، نوروز و جشن فارغ‌التحصیلی را با لباس، نورپردازی و چیدمان تازه مقایسه کن.',
    'product': 'تفاوت عکس ورودی با تصویر فروشگاهی را ببین، از پیراهن روی مدل تا عطر هنگام اسپری و ماگ در حال استفاده.',
    'art': 'نمونه‌های تبدیل عکس به نقاشی رنگ‌روغن، آبرنگ، طراحی سیاه‌قلم، کاریکاتور و تصویرسازی دیجیتال.',
    'cinema': 'نمونه‌های ساخت قاب سینمایی، پوستر فیلم و صحنه‌های علمی‌تخیلی با عکس ورودی و نتیجهٔ بومیا.',
    'restoration': 'نمونه‌های ترمیم عکس قدیمی و بهبود وضوح چاپ، با نمایش خط‌وخش و جزئیات قبل و بعد.',
    'yalda': 'نمونه‌های قبل و بعد عکس یلدا، با سفرهٔ انار، نور آباژور و چیدمان زمستانی.',
}


@dataclass(frozen=True)
class Example:
    slug: str
    url_slug: str
    group: str
    style: str
    title: str
    caption: str
    source_alt: str
    result_alt: str
    generated_in_studio: bool = True
    result_suffix: str = ''
    source_asset: str = ''
    result_asset: str = ''
    frame: str = 'portrait'

    @property
    def payload(self):
        return PAYLOAD_PREFIX + self.slug

    @property
    def source_image(self):
        return self.source_asset or f'images/comparisons/{self.slug}-before.webp'

    @property
    def preview_image(self):
        return f'images/gallery/{self.slug}.webp'

    @property
    def format(self):
        if self.group == 'product' and not self.result_asset:
            return 'square'
        return 'wide' if self.frame == 'landscape' else self.frame

    @property
    def result_image(self):
        if self.result_asset:
            return self.result_asset
        suffix = self.result_suffix or ("listing-v2-after" if self.group == "product" else "after")
        return f"images/comparisons/{self.slug}-{suffix}.webp"


EXAMPLES = (
    Example('yalda-lamplight', 'عکس-یلدا-کنار-سفره-انار', 'yalda', 'جشن شب یلدا', 'یلدا کنار سفرهٔ انار',
            'ژست تازه، پلیور سرمه‌ای و نور آباژور کنار سفرهٔ انار و هندوانه.',
            'مرد با پیراهن سرمه‌ای در نور پنجره', 'همان مرد نشسته کنار سفرهٔ یلدا و آباژور روشن'),
    Example('birthday-lilac', 'عکس-تولد-یاسی', 'birthday', 'تولد پرنسسی', 'تولد با نور شمع و رنگ یاسی',
            'پرتره‌ای خانگی در فضایی یاسی با جزئیات یک جشن تولد.',
            'زن با لباس آجری در یک قاب خانگی', 'همان زن در چیدمان تولد با رنگ یاسی'),
    Example('portrait-profile', 'عکس-پروفایل-کاری', 'portrait', 'پرتره حرفه‌ای', 'یک عکس برای معرفی کاری',
            'کت سرمه‌ای، چرخش ملایم شانه و پس‌زمینهٔ ساده برای عکس کاری.',
            'زن با پیراهن راه‌راه در نور روز', 'همان زن با کت سرمه‌ای در پس‌زمینهٔ خنثی'),
    Example('yalda-window', 'عکس-یلدا-کنار-پنجره', 'yalda', 'جشن شب یلدا', 'چای یلدا کنار پنجره',
            'ژست ایستاده با استکان چای، بافت زرشکی و نور گرم کنار پنجرهٔ زمستانی.',
            'زن با پلیور طوسی در آشپزخانه', 'همان زن با استکان چای کنار پنجره و سفرهٔ یلدا'),
    Example('birthday-amber', 'عکس-تولد-کهربایی', 'birthday', 'لوکس', 'تولد در نور کهربایی',
            'پرترهٔ تازه با لباس رسمی‌تر و چیدمان شام تولد.',
            'مرد با عینک و پیراهن قهوه‌ای در خانه', 'همان مرد در چیدمان تولد با نور گرم'),
    Example('portrait-editorial', 'پرتره-مجله-ای', 'portrait', 'پرتره مجله‌ای', 'پرتره‌ای با حال‌وهوای مجله',
            'زاویهٔ تازهٔ شانه، کت زغالی و نور گرم برای یک پرترهٔ مجله‌ای.',
            'مرد با تی‌شرت سبز در برابر دیوار ساده', 'همان مرد با کت زغالی و پس‌زمینهٔ کهربایی'),
    Example('restoration-sepia', 'ترمیم-عکس-دونفره-قدیمی', 'restoration', 'ترمیم عکس‌های قدیمی', 'ترمیم یک پرترهٔ دونفرهٔ قدیمی',
            'خراش‌ها و لکه‌های چاپ کمتر شده‌اند و چیدمان اصلی حفظ شده است.',
            'چاپ قدیمی و آسیب‌دیده از دو زن روی نیمکت', 'نسخهٔ ترمیم‌شدهٔ پرترهٔ دونفره'),
    Example('restoration-courtyard', 'ترمیم-عکس-قدیمی-حیاط', 'restoration', 'ترمیم عکس‌های قدیمی', 'ترمیم عکس قدیمی حیاط',
            'بهبود وضوح و رنگ عکس همراه با کاهش خط‌وخش چاپ.',
            'چاپ رنگ‌پریدهٔ پرترهٔ زن سالمند در حیاط', 'نسخهٔ ترمیم‌شدهٔ همان پرتره در حیاط'),
    Example('product-perfume-spraying', 'عکاسی-اسپری-عطر', 'product', 'عکاسی محصول', 'لحظهٔ اسپری عطر',
            'نمای تکمیلی که شیشهٔ عطر، افشانه و پاشیدن عطر روی مچ را در یک قاب نشان می‌دهد.',
            'زنی در حال اسپری عطر آبی روی مچ در عکس موبایلی', 'همان زن در حال اسپری عطر آبی روی مچ در نور استودیویی'),
    Example('product-ceramic', 'عکاسی-ماگ-سرامیکی', 'product', 'عکاسی محصول', 'عکس فروشگاهی ماگ سرامیکی',
            'نور جانبی روی زمینهٔ روشن، لعاب، شیارها و فرم کامل دسته را برجسته می‌کند.',
            'ماگ عاجی شیاردار روی میز چوبی', 'ماگ عاجی شیاردار با دسته و بافت لعاب در نور استودیویی'),
    Example('product-ceramic-sipping', 'عکاسی-ماگ-در-استفاده', 'product', 'عکاسی محصول', 'نوشیدن قهوه از ماگ سرامیکی',
            'نمای تکمیلی که هنگام نوشیدن، اندازهٔ ماگ، حالت دسته و بافت لعاب آن را نشان می‌دهد.',
            'مردی در حال نوشیدن قهوه از ماگ سرامیکی در عکس موبایلی', 'همان مرد در نمای بازتر در حال نوشیدن از همان ماگ در نور نرم',
            result_suffix='listing-v3-after'),
    Example('product-dress', 'عکاسی-لباس-فروشگاهی', 'product', 'عکاسی محصول', 'عکس فروشگاهی پیراهن زنانه',
            'نمای از بالا، رنگ پارچه، دکمه‌ها، کمربند و برش کامل لباس را نشان می‌دهد.',
            'پیراهن سبزآبی آستین‌بلند روی چوب‌لباسی', 'همان پیراهن سبزآبی به‌صورت تخت روی زمینهٔ روشن استودیویی'),
    Example('product-dress-model', 'عکاسی-لباس-روی-مدل', 'product', 'عکاسی محصول', 'پیراهن زنانه روی مدل',
            'عکس تکمیلی برای صفحهٔ محصول که قد لباس، فرم آستین‌ها و افت پارچه را روی تن نشان می‌دهد.',
            'مدل با پیراهن سبزآبی در عکس تمام‌قد با موبایل', 'همان مدل با پیراهن سبزآبی در عکس استودیویی تمام‌قد'),
)
FEATURED = EXAMPLES[:3]


def catalog_examples():
    path = Path(__file__).resolve().parent / 'content/gallery-catalog.json'
    for row in json.loads(path.read_text(encoding='utf-8')):
        sample = studio_comparison(title=row['style'])
        yield Example(
            row['slug'], row['url_slug'], row['group'], row['style'],
            row.get('title', sample.title), row['caption'], sample.source_alt, sample.result_alt,
            source_asset=sample.before, result_asset=sample.after, frame=sample.frame,
        )


EXAMPLES += tuple(catalog_examples())
BY_SLUG = {example.slug: example for example in EXAMPLES}
BY_URL_SLUG = {example.url_slug: example for example in EXAMPLES}
BY_SLUG['product-perfume'] = BY_SLUG['product-perfume-spraying']
BY_SLUG['product-perfume-in-hand'] = BY_SLUG['product-perfume-spraying']
BY_SLUG['product-ceramic-in-use'] = BY_SLUG['product-ceramic-sipping']
BY_URL_SLUG['عکاسی-شیشه-عطر'] = BY_SLUG['product-perfume-spraying']
BY_URL_SLUG['عکاسی-عطر-در-دست'] = BY_SLUG['product-perfume-spraying']
GALLERY_FEATURED = tuple(BY_SLUG[slug] for slug in (
    'family-portrait', 'birthday-colorful', 'product-dress-model',
    'art-oil', 'restoration-courtyard', 'cinema-science-fiction',
))
HOME_FEATURED = tuple(BY_SLUG[slug] for slug in (
    'birthday-lilac', 'birthday-minimal', 'product-dress-model',
    'art-oil', 'restoration-courtyard', 'cinema-science-fiction',
))
HOME_ROTATION = HOME_FEATURED + tuple(example for example in EXAMPLES if example not in HOME_FEATURED)


def gallery_examples(group=None):
    ordered = GALLERY_FEATURED + tuple(example for example in EXAMPLES if example not in GALLERY_FEATURED)
    if not group:
        return ordered
    included = {'birthday', 'yalda'} if group == 'birthday' else {group}
    return tuple(example for example in ordered if example.group in included)


def category_for_payload(payload, menu):
    if not payload.startswith(PAYLOAD_PREFIX):
        return None
    example = BY_SLUG.get(payload.removeprefix(PAYLOAD_PREFIX))
    if not example:
        return None
    for category in menu.all_categories():
        if category['title'] == example.style and menu.generation_option(category['id']):
            return category
    return None
