"""Public Persian service showcase; the admin and bot remain independent."""
import re
from urllib.parse import urlencode

from flask import Blueprint, abort, redirect, render_template, request, url_for

from blog_locale import fa_digits
from gallery_examples import (
    BY_SLUG, BY_URL_SLUG, COLLECTION_DESCRIPTIONS, COLLECTIONS, GROUPS, GROUP_URL_SLUGS, HOME_FEATURED, HOME_ROTATION,
    gallery_examples,
)
from studio_thumbnails import studio_comparison
from web_images import STUDIO_UPLOAD_LIMIT_MB
from web_studio import start_context


STUDIO_SAMPLES = tuple(BY_SLUG[slug] for slug in
                       ("portrait-editorial", "birthday-lilac", "restoration-sepia", "product-ceramic"))
HOME_CINEMA = {slug: BY_SLUG[slug] for slug in
               ("cinema-epic", "cinema-noir", "cinema-science-fiction", "cinema-poster")}


OCCASIONS = ({'slug': 'birthday',
  'url_slug': 'عکس-تولد',
  'title': 'یک روز، فقط برای تو',
  'short': 'تولد و مناسبت\u200cها',
  'english': 'MAKE A WISH',
  'image': 'birthday-warm.jpg',
  'tag': 'تولد',
  'group': 'مناسبت\u200cها',
  'description': 'یک لبخند بی\u200cهوا، نور عصر و کیکی که منتظر آرزوی توست. برای قابی صمیمی از روزی که دوست داری به '
                 'یاد بماند.',
  'idea': 'یک پرتره تولد در کافه\u200cای با رنگ\u200cهای زیتونی و سفالی، کیک کاراملی و نور گرم پنجره؛ طبیعی و '
          'بی\u200cتکلف.',
  'styles': ('نور عصر', 'جشن صمیمی', 'رنگ\u200cهای گرم')},
 {'slug': 'children',
  'url_slug': 'آتلیه-کودک',
  'title': 'همان لبخندِ کودکانه',
  'short': 'آتلیه کودک',
  'english': 'LITTLE BIG DREAMS',
  'image': 'child-studio.jpg',
  'tag': 'آتلیه کودک',
  'group': 'آدم\u200cها',
  'description': 'برای ثبت آن نگاه کنجکاو و لبخندهای کوچکی که زود عوض می\u200cشوند؛ قاب\u200cهایی ساده، گرم و نزدیک به '
                 'دنیای واقعی کودکی.',
  'idea': 'پرتره آتلیه کودک با لباس جین، پس\u200cزمینه آبی و اخرایی و یک اسباب\u200cبازی چوبی؛ نور نرم و لبخندی طبیعی.',
  'styles': ('آتلیه طبیعی', 'بافت\u200cهای ساده', 'نور نرم')},
 {'slug': 'family',
  'url_slug': 'عکس-خانوادگی',
  'title': 'خوشیِ همین کنار هم بودن',
  'short': 'قاب خانوادگی',
  'english': 'OUR KIND OF TOGETHER',
  'image': 'family-warm.jpg',
  'tag': 'خانواده',
  'group': 'آدم\u200cها',
  'description': 'چند نسل، چند لبخند و یک حس آشنا؛ برای قاب کردن صمیمیت خانه و آدم\u200cهایی که دوستشان داریم.',
  'idea': 'سه نسل از یک خانواده کنار پنجره خانه، لباس\u200cهای کرم و زیتونی، چیدمانی راحت و نور طبیعی؛ با '
          'حال\u200cوهوای یک خاطره واقعی.',
  'styles': ('چند نسل', 'نور خانه', 'لباس\u200cهای هماهنگ')},
 {'slug': 'portrait',
  'url_slug': 'پرتره-چهره',
  'title': 'شخصیتت، در یک نگاه',
  'short': 'پرتره چهره',
  'english': 'YOUR OWN KIND OF ART',
  'image': 'portrait-warm.jpg',
  'tag': 'پرتره چهره',
  'group': 'آدم\u200cها',
  'description': 'یک نگاه آرام، یک نور حساب\u200cشده و تمام جزئیاتی که چهره را از هر چهره دیگری جدا می\u200cکند. ساده، '
                 'نزدیک و شخصیت\u200cمحور.',
  'idea': 'پرتره مردانه با پیراهن قهوه\u200cای تیره، پس\u200cزمینه زغالی و نور جانبی گرم؛ بافت واقعی پوست و نگاه '
          'مستقیم.',
  'styles': ('نور شخصیت\u200cمحور', 'پس\u200cزمینه تیره', 'پرتره طبیعی')},
 {'slug': 'eighties',
  'url_slug': 'پرتره-نوستالژیک',
  'title': 'رنگ\u200cوبوی یک دهه خاطره',
  'short': 'پرتره نوستالژیک',
  'english': 'A LITTLE ANALOG NOSTALGIA',
  'image': 'eighties-warm.jpg',
  'tag': 'استایل نوستالژیک',
  'group': 'نوستالژی',
  'description': 'نور آباژور، کتاب\u200cها و صدای خیالی یک نوار کاست؛ قابی از حال\u200cوهوای خانه\u200cهای قدیمی با '
                 'نگاهی تازه.',
  'idea': 'پرتره\u200cای در اتاقی با دیوار سبز تیره، تلویزیون قدیمی و نور گرم آباژور؛ با لباس خردلی و بافت عکس دهه '
          'هشتاد میلادی.',
  'styles': ('دهه ۸۰ میلادی', 'نور آباژور', 'بافت فیلم')},
 {'slug': 'seventies',
  'url_slug': 'عکس-دهه-هفتاد',
  'title': 'از لای یک آلبوم قدیمی',
  'short': 'حال\u200cوهوای دهه ۷۰',
  'english': 'A MEMORY FROM ANOTHER TIME',
  'image': 'seventies-warm.jpg',
  'tag': 'سفر به گذشته',
  'group': 'نوستالژی',
  'description': 'رنگ\u200cهای کمی محو، بافت فیلم و لباس\u200cهایی از یک روزگار دیگر. یک ایده برای وقتی که دلت هوای '
                 'عکس\u200cهای قدیمی می\u200cکند.',
  'idea': 'یک قاب دونفره با لباس\u200cهای خردلی و زیتونی کنار یک ون قدیمی در جاده روستایی؛ بافت عکس آنالوگ و '
          'حال\u200cوهوای دهه هفتاد میلادی.',
  'styles': ('دهه ۷۰ میلادی', 'عکس آنالوگ', 'رنگ\u200cهای محو')},
 {'slug': 'business',
  'url_slug': 'پرتره-حرفه-ای',
  'title': 'یک معرفی، بدون حرف',
  'short': 'پرتره حرفه\u200cای',
  'english': 'A CONFIDENT FIRST IMPRESSION',
  'image': 'business-warm.jpg',
  'tag': 'پرتره حرفه\u200cای',
  'group': 'آدم\u200cها',
  'description': 'یک قاب روشن، مرتب و بی\u200cحاشیه؛ برای تصور کردن پرتره\u200cای حرفه\u200cای که همچنان حس خودت را '
                 'دارد.',
  'idea': 'پرتره رسمی با کت زغالی و پیراهن روشن روی پس\u200cزمینه خاکستری گرم؛ نور یکدست، حالت طبیعی و تمرکز روی چهره.',
  'styles': ('استودیویی', 'ساده و مرتب', 'نور یکدست')},
 {'slug': 'coastal-car',
  'url_slug': 'عکس-ماشین-و-سفر',
  'title': 'جایی میان جاده و غروب',
  'short': 'ماشین و سفر',
  'english': 'TAKE THE SCENIC ROUTE',
  'image': 'coastal-car.jpg',
  'tag': 'ماشین و سفر',
  'group': 'آدم\u200cها',
  'description': 'یک جاده ساحلی، یک ماشین کلاسیک و نور آخر روز. برای خیال\u200cهایی که بوی سفر و کمی ماجراجویی '
                 'می\u200cدهند.',
  'idea': 'یک قاب سینمایی کنار خودروی سبز تیره در جاده ساحلی، لباس ساده، آسمان مسی و بازتاب غروب روی آب.',
  'styles': ('خودروی کلاسیک', 'غروب ساحلی', 'قاب سینمایی')},
 {'slug': 'couples',
  'url_slug': 'عکس-دونفره',
  'title': 'قصه\u200cای برای دو نفر',
  'short': 'قاب\u200cهای دونفره',
  'english': 'BETTER TOGETHER',
  'image': 'couples-modern.jpg',
  'tag': 'یک لحظه واقعی\u200cتر',
  'group': 'آدم\u200cها',
  'description': 'شاید بهترین قاب، همان خنده\u200cای باشد که برایش آماده نشده\u200cاید. یک گردش شهری، نور آخر روز و '
                 'قصه\u200cای که بین دو نفر جریان دارد.',
  'idea': 'یک قاب دونفره در خیابان، با لباس خردلی و زغالی، دیوار آجری و نور طلایی عصر؛ طبیعی، بی\u200cهوا و صمیمی.',
  'styles': ('عکاسی خیابانی', 'نور طلایی', 'لحظه\u200cهای بی\u200cهوا')},
 {'slug': 'product',
  'url_slug': 'عکاسی-محصول',
  'title': 'محصولت، قهرمانِ قاب',
  'short': 'تصویر محصول',
  'english': 'A DIFFERENT PERSPECTIVE',
  'image': 'product-modern.jpg',
  'tag': 'در چشم بمان',
  'group': 'محصول',
  'description': 'گاهی یک تضاد رنگی کافی\u200cست تا همه نگاه\u200cها به سمت محصول برگردد. چیدمان گرافیکی، شیشه و فلز؛ '
                 'برای ایده\u200cهای تصویری جسورتر.',
  'idea': 'شیشه عطر آبی روی پایه کبالت با پس\u200cزمینه سبز لیمویی، قوس فلزی و نور تند؛ یک قاب تبلیغاتی معاصر و '
          'پرکنتراست.',
  'styles': ('آبی و لیمویی', 'چیدمان گرافیکی', 'نور تند')},
 {'slug': 'nowruz',
  'url_slug': 'عکس-نوروز',
  'title': 'بهار، کنارِ عزیزترین\u200cها',
  'short': 'نوروز و خانواده',
  'english': 'MOMENTS THAT STAY',
  'image': 'nowruz.jpg',
  'tag': 'خاطره\u200cهای بهاری',
  'group': 'مناسبت\u200cها',
  'description': 'بوی بهار، سفره هفت\u200cسین و آدم\u200cهایی که کنارشان خانه معنای دیگری دارد. یک ایده برای قاب کردن '
                 'حسِ با هم بودن.',
  'idea': 'یک خانواده کنار هفت\u200cسین با جزئیات ایرانی، نور صبح بهاری و رنگ\u200cهای کرم و یاسی؛ گرم و بی\u200cتکلف.',
  'styles': ('نوروز', 'قاب خانوادگی', 'حس خانه')},
 {'slug': 'street-style',
  'url_slug': 'استایل-خیابانی',
  'title': 'شهر، استودیوی توست',
  'short': 'استایل خیابانی',
  'english': 'OWN THE STREET',
  'image': 'street-modern.jpg',
  'tag': 'یک کم جسورتر',
  'group': 'آدم\u200cها',
  'description': 'بتن، نور روز و یک انتخاب رنگی که همه\u200cچیز را عوض می\u200cکند. برای قاب\u200cهایی با انرژی شهر، '
                 'لباس\u200cهای امروزی و شخصیت خودت.',
  'idea': 'پرتره استایل با کت قرمز، عینک باریک و شلوار زغالی کنار معماری بتنی؛ زاویه کمی پایین و نور تیز روز.',
  'styles': ('قرمز و زغالی', 'استریت\u200cاستایل', 'زاویه متفاوت')},
 {'slug': 'cinematic',
  'url_slug': 'عکس-سینمایی',
  'title': 'انگار یک سکانس از زندگی',
  'short': 'قاب سینمایی',
  'english': 'LIFE IN A DIFFERENT LIGHT',
  'image': 'cinema-modern.jpg',
  'tag': 'در نورِ یک قصه',
  'group': 'آدم\u200cها',
  'description': 'پشت شیشه کافه، شهر به نورهای رنگی تبدیل می\u200cشود. یک لحظه آرام با سایه\u200cهای آبی و نور '
                 'کهربایی؛ درست شبیه حسی که از یک فیلم به یاد می\u200cماند.',
  'idea': 'پرتره شبانه از پشت شیشه کافه با بازتاب شهر، سایه\u200cهای آبی نفتی، نور گرم روی صورت و بوکه قرمز؛ با بافت '
          'ظریف فیلم.',
  'styles': ('آبی و کهربایی', 'نور شب', 'حال\u200cوهوای فیلم')},
 {'slug': 'poster-travel',
  'url_slug': 'پوستر-سفر',
  'title': 'یک جای تازه، یک حال تازه',
  'short': 'پوستر سفر',
  'english': 'A NEW PLACE. A NEW PERSPECTIVE.',
  'image': 'poster-desert.jpg',
  'tag': 'نمونه پوستر سفر',
  'group': 'پوستر',
  'kind': 'poster',
  'poster_style': 'travel',
  'description': 'ترکیب یک منظره چشم\u200cگیر با تیتر خوانا و فضای تنفس؛ یک ایده برای پوسترهای سفر و تجربه.',
  'idea': 'پوستر سفر با منظره کویر طلایی، جزئیات فیروزه\u200cای، تایپوگرافی درشت و چیدمانی خلوت؛ بدون قیمت یا ادعای '
          'تبلیغاتی واقعی.',
  'styles': ('چیدمان افقی', 'تیتر خوانا', 'منظره سینمایی')},
 {'slug': 'poster-yalda',
  'url_slug': 'پوستر-یلدا',
  'title': 'بلندترین شب، گرم\u200cترین قاب',
  'short': 'پوستر مناسبتی',
  'english': 'A NIGHT TO REMEMBER',
  'image': 'poster-yalda.jpg',
  'tag': 'نمونه پوستر یلدا',
  'group': 'پوستر',
  'kind': 'poster',
  'poster_style': 'season',
  'description': 'انار، نور شمع و رنگ\u200cهای عمیق زمستان؛ ایده\u200cای برای یک پوستر مناسبتی که از جزئیات آشنا الهام '
                 'می\u200cگیرد.',
  'idea': 'پوستر یلدا با چیدمان واقعی انار و هندوانه روی زمینه سبز تیره، نور گرم شمع و تیتر کرم\u200cرنگ.',
  'styles': ('سبز و اناری', 'طبیعت بی\u200cجان', 'پوستر مناسبتی')},
 {'slug': 'poster-brand',
  'url_slug': 'پوستر-تبلیغاتی',
  'title': 'ایده\u200cات را بلندتر بگو',
  'short': 'پوستر تبلیغاتی',
  'english': 'GIVE YOUR IDEA A VOICE',
  'image': 'product-modern.jpg',
  'tag': 'نمونه پوستر برند',
  'group': 'پوستر',
  'kind': 'poster',
  'poster_style': 'graphic',
  'description': 'فرم\u200cهای هندسی، تضاد رنگی و یک پیام روشن. برای ایده گرفتن از پوسترهایی که بدون شلوغی دیده '
                 'می\u200cشوند.',
  'idea': 'پوستر گرافیکی با فرم\u200cهای کاغذی هندسی، ترکیب آبی و نارنجی و تیتر کوتاه؛ یک نمونه هویت بصری معاصر.',
  'styles': ('هندسی', 'تضاد رنگ', 'تایپوگرافی')})

FAQS = (
    ("بومیا چیست؟", "بومیا یک استودیوی تصویر با محوریت هوش مصنوعی است؛ جایی برای پیدا کردن ایده، انتخاب حال‌وهوا و کشف مسیرهای تازه برای عکس‌های شخصی، مناسبت‌ها و محصولات."),
    ("از کجا شروع کنم؟", "ویترین ایده‌ها را ببین، حال‌وهوای دلخواهت را انتخاب کن و روی «شروع با بومیا» بزن."),
    ("آیا همین الان می‌توانم عکس بارگذاری کنم و تصویر بسازم؟", "در حال حاضر، سایت برای دیدن نمونه‌ها و ربات برای انتخاب دسته‌ها آماده است. ارسال عکس و دریافت تصویر نهایی هنوز فعال نشده و در مرحله بعد اضافه می‌شود."),
    ("تصویرهای ویترین، نتیجه سفارش کاربران هستند؟", "خیر. این تصویرها نمونه‌های نمایشی ساخته‌شده با هوش مصنوعی‌اند تا حال‌وهوای هر دسته را نشان دهند. نتیجه هر درخواست می‌تواند متفاوت باشد."),
    ("هزینه ساخت تصویر چقدر است؟", "قیمت و بسته‌های سرویس پس از فعال شدن ساخت تصویر اعلام می‌شوند. در حال حاضر خرید یا پرداخت آنلاین در سایت فعال نیست."),
    ("برای شروع به تلگرام نیاز دارم؟", "استفاده از ربات به حساب تلگرام نیاز دارد. در صفحهٔ شروع، وضعیت ساخت تصویر در وب را می‌بینی."),
    ("چه عکسی برای شروع مناسب‌تر است؟", "وقتی ارسال عکس فعال شد، عکس روشن، واضح و بدون فیلتر شدید انتخاب بهتری خواهد بود. برای پرتره، چهره باید کامل و بدون پوشیدگی زیاد در قاب باشد."),
    ("اطلاعات من چطور استفاده می‌شود؟", "این سایت عکس بارگذاری نمی‌کند. وقتی ربات را شروع می‌کنی، شناسه تلگرام، نام و نام کاربری در صورت وجود، و زمان شروع و آخرین تعامل در سامانه ثبت می‌شود. جزئیات بیشتر را در صفحه حریم خصوصی بخوان."),
)

GENERATION_ANSWERS = {
    "آیا همین الان می‌توانم عکس بارگذاری کنم و تصویر بسازم؟": "بله، در ربات تلگرام بومیا یک سبک فعال را انتخاب کن و عکس را در همان گفت‌وگو بفرست. ربات تصویر نهایی را همان‌جا می‌فرستد.",
    "هزینه ساخت تصویر چقدر است؟": "هزینه هر تصویر ۵ اعتبار است. موجودی را با دکمه «اعتبار من» ببین. درخواست افزایش اعتبار در ربات ثبت می‌شود.",
    "چه عکسی برای شروع مناسب‌تر است؟": "یک عکس روشن و واضح در قالب JPG، PNG یا WebP بفرست. برای پرتره، بهتر است چهره کامل در قاب باشد.",
}

WEB_GENERATION_ANSWERS = {
    "از کجا شروع کنم؟": "به صفحهٔ شروع برو، وارد حساب بومیا شو، سبک و عکس را انتخاب کن و روی «اعمال سبک و ساخت تصویر» بزن.",
    "آیا همین الان می‌توانم عکس بارگذاری کنم و تصویر بسازم؟": "بله. عکس را در صفحهٔ شروع بارگذاری کن. وضعیت درخواست و تصویر نهایی را همان‌جا می‌بینی.",
    "هزینه ساخت تصویر چقدر است؟": "هزینهٔ هر ساخت موفق ۵ اعتبار است. موجودی در صفحهٔ شروع و حساب بومیا نمایش داده می‌شود.",
    "برای شروع به تلگرام نیاز دارم؟": "با کد پیامکی وارد حساب بومیا شو و تصویرت را در سایت بساز و دانلود کن.",
    "اطلاعات من چطور استفاده می‌شود؟": "شمارهٔ موبایل برای ورود و عکس برای اعتبارسنجی و ساخت تصویر استفاده می‌شود. جزئیات را در صفحهٔ حریم خصوصی بخوان.",
}

website = Blueprint("website", __name__)
GALLERY_CATEGORIES = {GROUP_URL_SLUGS[group]: group for group in (*COLLECTIONS, 'yalda')}
STUDIO_GUIDE_SLUG = "ساخت-عکس-آتلیه-با-هوش-مصنوعی"
PROFILE_PHOTO_GUIDE_SLUG = "ساخت-عکس-پروفایل-کاری-با-هوش-مصنوعی"
NO_PROMPT_GUIDE_SLUG = "ساخت-عکس-هوش-مصنوعی-بدون-پرامپت"
IMAGE_CREATION_GUIDE_SLUG = "ساخت-تصویر-با-هوش-مصنوعی"
VERTICAL_FRAMING_GUIDE_SLUG = "کادر-تصویر-عمودی"
RESTORATION_GUIDE_SLUG = "ترمیم-عکس-های-قدیمی-با-هوش-مصنوعی"
GALLERY_LANDINGS = {
    "product": {
        "title": "عکس محصول با هوش مصنوعی برای فروشگاه اینترنتی",
        "description": "از عکس موبایلی محصول، تصویر فروشگاهی بساز. نمونه‌های قبل و بعد لباس روی مدل، اسپری عطر و ماگ در حال استفاده را ببین.",
        "try_label": "امتحان با عکس محصولم",
        "guide": "website/product_photo_guide.html",
        "starting_example": BY_SLUG["product-ceramic"],
        "notes": {
            "product-dress-model": "برای نشان دادن قد لباس، فرم آستین و افت پارچه، یک عکس تمام‌قد از لباس روی تن بگیر.",
            "product-perfume-spraying": "برای عکس تکمیلی عطر، بطری و افشانه را هنگام اسپری در قاب بگذار تا کاربرد و اندازهٔ محصول مشخص باشد.",
            "product-ceramic-sipping": "یک عکس از ماگ هنگام نوشیدن، اندازهٔ آن را در دست و شکل دسته را بهتر نشان می‌دهد.",
        },
    },
    "birthday": {
        "title": "ساخت عکس تولد با هوش مصنوعی با عکس خودم",
        "description": "از یک عکس معمولی، عکس تولد بساز. نمونه‌های قبل و بعد تولد مینیمال در آتلیه، جشن در باغ و تولد رنگی را ببین و سبک دلخواهت را امتحان کن.",
        "try_label": "امتحان با عکس خودم",
        "guide": "website/birthday_photo_guide.html",
        "starting_example": BY_SLUG["birthday-minimal"],
        "notes": {
            "birthday-minimal": "نور نرم، زمینهٔ ساده و کیک کوچک، تمرکز را روی چهره نگه می‌دارند. این سبک برای عکس تولد آتلیه‌ای با چیدمان خلوت مناسب است.",
            "birthday-garden": "گل‌ها و نور روز دور میز کیک دیده می‌شوند. قاب بازتر برای وقتی مناسب است که می‌خواهی فضای جشن هم در عکس دیده شود.",
            "birthday-colorful": "کیک، روبان و بادبزن‌های کاغذی آبی و نارنجی، یک عکس ساده را به قابی رنگی برای تبریک تولد تبدیل می‌کنند.",
        },
    },
    "portrait": {
        "title": "ساخت عکس آتلیه‌ای با هوش مصنوعی",
        "description": "برای تبدیل عکس معمولی به عکس آتلیه‌ای با هوش مصنوعی، نمونه‌های قبل و بعد را مقایسه کن و سبک پروفایل کاری یا پرترهٔ مجله‌ای را با عکس خودت امتحان کن.",
        "try_label": "امتحان با عکس خودم",
        "guide": "website/portrait_photo_guide.html",
        "starting_example": BY_SLUG["portrait-profile"],
        "notes": {
            "portrait-profile": "برای ساخت عکس پروفایل کاری، این نمونه یک عکس روزمره را با کت، نور نرم و پس‌زمینهٔ ساده بازآفرینی می‌کند.",
            "portrait-editorial": "نور گرم، کت زغالی و چرخش شانه به یک عکس ساده حال‌وهوای پرترهٔ مجله‌ای می‌دهند.",
            "studio-modeling": "در این نمونه نور متمرکز و ژست تازه به عکسی معمولی حال‌وهوای پرترهٔ آتلیه‌ای می‌دهند.",
        },
    },
    "restoration": {
        "title": "ترمیم عکس قدیمی با هوش مصنوعی آنلاین",
        "description": "نمونه‌های قبل و بعد ترمیم عکس قدیمی را ببین. خط‌وخش، رنگ‌پریدگی و وضوح چهره را مقایسه کن و ترمیم را با عکس خودت در بومیا امتحان کن.",
        "try_label": "ترمیم با عکس خودم",
        "guide": "website/restoration_photo_guide.html",
        "starting_example": BY_SLUG["restoration-courtyard"],
        "notes": {
            "restoration-courtyard": "در عکس حیاط، ترک‌های حاشیه و جزئیات دیوار را مقایسه کن. جای سوژه، کادر و بافت لباس در هر دو تصویر قابل مشاهده‌اند.",
            "restoration-sepia": "در پرترهٔ دونفره، کاهش لکه‌ها را در لبه‌ها ببین و حالت تک‌رنگ، حالت چهره‌ها و جزئیات لباس را با عکس ورودی مقایسه کن.",
        },
    },
}


def find_occasion(slug):
    return next((item for item in OCCASIONS if slug in (item['slug'], item['url_slug'])), None)


def permanent_redirect(endpoint, *, drop=(), **values):
    query = urlencode([(key, value) for key, value in request.args.items(multi=True) if key not in drop])
    path = url_for(endpoint, **values)
    return redirect(path + ('?' + query if query else ''), code=301)


@website.get('/gallery')
def legacy_gallery():
    return redirect_gallery()


def redirect_gallery(category=None):
    example = request.args.get('example', '')
    category = category or GROUP_URL_SLUGS.get(example, example if example in GALLERY_CATEGORIES else None)
    return permanent_redirect('website.gallery', category=category, drop=('example',))


@website.get('/ویترین')
@website.get('/ویترین/<category>')
def gallery(category=None):
    if category and category not in GALLERY_CATEGORIES:
        abort(404)
    if 'example' in request.args:
        return redirect_gallery(category)
    group = request.args.get("group", "all")
    if group not in {"all", "مناسبت‌ها", "آدم‌ها", "محصول", "نوستالژی", "پوستر"}:
        group = "all"
    query = request.args.get("q", "").strip()[:100]
    defaults = tuple(name for name, redundant in (("group", request.args.get("group") in {"", "all"}), ("q", not query))
                     if name in request.args and redundant)
    if defaults:
        return permanent_redirect("website.gallery", category=category, drop=defaults)

    def normalize_filter(text):
        return re.sub(r"\s+", " ", text.lower().translate(str.maketrans("يك\u200c\u200f", "یک  "))).strip()

    words = normalize_filter(query).split()
    visible_ideas = {item["slug"] for item in OCCASIONS if (group == "all" or item["group"] == group)
                     and all(word in normalize_filter(" ".join((item["title"], item["short"], item["description"],
                                                               *item["styles"]))) for word in words)}
    collection = GALLERY_CATEGORIES.get(category)
    filters = [(GROUP_URL_SLUGS[key], GROUPS[key]) for key in COLLECTIONS]
    if collection == 'yalda':
        filters.append((category, GROUPS[collection]))
    comparisons = gallery_examples(collection)
    landing = GALLERY_LANDINGS.get(collection)
    if landing:
        notes = landing['notes']
        comparisons = tuple(BY_SLUG[slug] for slug in notes) + tuple(
            example for example in comparisons if example.slug not in notes
        )
    guide_article_url = None
    guide_slug = {"portrait": PROFILE_PHOTO_GUIDE_SLUG, "restoration": RESTORATION_GUIDE_SLUG}.get(collection)
    if guide_slug:
        from weblog import connection

        row = connection().execute("SELECT slug FROM blog_posts WHERE status='published' AND slug=?",
                                   (guide_slug,)).fetchone()
        if row:
            guide_article_url = url_for("blog.article", slug=row["slug"])
    return render_template('website/gallery.html', selected_group=group, query=query,
                           visible_ideas=visible_ideas, guide_article_url=guide_article_url,
                           comparisons=comparisons, comparison_filters=filters, comparison_group=category,
                           comparison_title=landing['title'] if landing else GROUPS.get(collection),
                           comparison_description=landing['description'] if landing else COLLECTION_DESCRIPTIONS.get(collection),
                           collection_landing=landing)


@website.get('/ویترین/نمونه/<slug>')
def gallery_example(slug):
    example = BY_URL_SLUG.get(slug)
    if example is None:
        abort(404)
    if slug != example.url_slug:
        return permanent_redirect('website.gallery_example', slug=example.url_slug)
    collection = 'birthday' if example.group == 'yalda' else example.group
    next_examples = tuple(item for item in gallery_examples(collection) if item != example)[:3]
    return render_template('website/gallery_example.html', example=example, related_comparisons=next_examples,
                           collection_url=GROUP_URL_SLUGS[collection], collection_title=GROUPS[collection])


@website.get('/occasions/<slug>')
def legacy_occasion(slug):
    item = find_occasion(slug)
    if item is None:
        abort(404)
    return permanent_redirect('website.occasion', slug=item['url_slug'])


@website.get('/ایده/<slug>')
def occasion(slug):
    item = find_occasion(slug)
    if item is None:
        abort(404)
    if slug != item['url_slug']:
        return permanent_redirect('website.occasion', slug=item['url_slug'])
    return render_template("website/occasion.html", occasion=item,
                           related=sorted((other for other in OCCASIONS if other != item), key=lambda other: other["group"] != item["group"])[:3])


@website.get('/راهنمای-شروع')
def how_it_works():
    return render_template("website/how.html")


@website.get('/درباره-بومیا')
def about():
    return render_template("website/about.html")


@website.get('/پرسش-های-متداول')
def faq():
    return render_template("website/faq.html")


@website.get('/تماس-با-ما')
def contact():
    return render_template("website/contact.html")


@website.get('/حریم-خصوصی')
def privacy():
    return render_template("website/privacy.html")


@website.get('/how-it-works', defaults={'target': 'website.how_it_works'})
@website.get('/about', defaults={'target': 'website.about'})
@website.get('/faq', defaults={'target': 'website.faq'})
@website.get('/contact', defaults={'target': 'website.contact'})
@website.get('/privacy', defaults={'target': 'website.privacy'})
def legacy_page(target):
    return permanent_redirect(target)


def redirect_start(example=None, occasion=None):
    if not (example or occasion):
        example, occasion = request.args.get('example'), request.args.get('occasion')
    comparison = BY_URL_SLUG.get(example) or BY_SLUG.get(example)
    selected = find_occasion(occasion)
    values = {}
    if comparison:
        values['example'] = comparison.url_slug
    elif selected:
        values['occasion'] = selected['url_slug']
    return permanent_redirect('website.start', drop=('example', 'occasion'), **values)


@website.get('/start')
def legacy_start():
    return redirect_start()


@website.get('/شروع')
@website.get('/شروع/<example>')
@website.get('/شروع/ایده/<occasion>')
def start(example=None, occasion=None):
    selected = find_occasion(occasion) if occasion else None
    comparison = (BY_URL_SLUG.get(example) or BY_SLUG.get(example)) if example else None
    if (example and not comparison) or (occasion and not selected):
        abort(404)
    if ((comparison and example != comparison.url_slug) or (selected and occasion != selected['url_slug'])
            or 'example' in request.args or 'occasion' in request.args):
        return redirect_start(example, occasion)
    studio = start_context(comparison)
    public_landing = (studio["studio_available"] and not studio["studio_account"]
                      and not (comparison or selected) and not {"style", "q", "group"}.intersection(request.args))
    studio_guides = []
    if public_landing:
        from weblog import connection

        guides = connection().execute(
            "SELECT slug, title FROM blog_posts WHERE status='published' AND slug IN (?, ?, ?, ?, ?) ORDER BY published_at DESC",
            (STUDIO_GUIDE_SLUG, PROFILE_PHOTO_GUIDE_SLUG, NO_PROMPT_GUIDE_SLUG, IMAGE_CREATION_GUIDE_SLUG,
             VERTICAL_FRAMING_GUIDE_SLUG),
        )
        studio_guides = [(guide["title"], url_for("blog.article", slug=guide["slug"])) for guide in guides]
    style = studio.get("selected_style")
    showcase = style["example"] if style else studio_comparison(comparison or STUDIO_SAMPLES[0])
    return render_template('website/start.html', occasion=selected, comparison=comparison,
                           showcase=showcase, studio_samples=STUDIO_SAMPLES, public_landing=public_landing,
                           page_noindex=not public_landing, studio_guides=studio_guides,
                           public_upload_limit=STUDIO_UPLOAD_LIMIT_MB, **studio)


def register_public_site(app, bot):
    app.register_blueprint(website)

    @app.context_processor
    def public_context():
        if request.endpoint not in {"index", "blog.preview"} and not ((request.endpoint or "").startswith(("website.", "blog.")) and not request.path.startswith('/admin')):
            return {}
        fallback = "BomiaAIBot" if app.config["BOT_ENVIRONMENT"] == "website" else ""
        username = bot.status()["username"] or fallback
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
            username = fallback
        photo_examples = [find_occasion(slug) for slug in ("birthday", "children", "family", "portrait", "eighties", "seventies", "business", "coastal-car")]
        featured = photo_examples[:4]
        photo_generation = app.config["BOT_ENVIRONMENT"] == "website" and app.config["WEBSITE_IMAGE_GENERATION"]
        web_generation = "web_images" in app.extensions
        answers = GENERATION_ANSWERS | WEB_GENERATION_ANSWERS if web_generation else GENERATION_ANSWERS if photo_generation else {}
        faqs = [(question, answers.get(question, answer)) for question, answer in FAQS]
        return {"occasions": OCCASIONS, "featured_occasions": featured, "photo_examples": photo_examples,
                'featured_comparisons': HOME_FEATURED if request.endpoint == 'index' else (),
                'rotating_comparisons': HOME_ROTATION if request.endpoint == 'index' else (),
                'cinema_examples': HOME_CINEMA if request.endpoint == 'index' else {},
                'all_comparisons_count': len(gallery_examples()), 'comparison_digits': fa_digits,
                "poster_examples": [item for item in OCCASIONS if item.get("kind") == "poster"], "faqs": faqs,
                "photo_generation": photo_generation, "web_generation": web_generation,
                "telegram_url": f"https://t.me/{username}" if username else "", "telegram_username": username}
