"""Admin-managed category buttons for Bomia's Telegram menu."""
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from bot_common import BotError
from category_images import IMAGE_NAME

MENU_INTRO = "حال‌وهوای عکس بعدی‌ات چیه؟ 🌱\n\nیک مسیر رو از دکمه‌های زیر انتخاب کن؛ هر دسته، دنیای خودش رو داره."
CREATE_IMAGE_BUTTON = "🎨 ساخت تصویر"
DEMO_MENU_ACTION = "menu:demo"
DEMO_TRY_ACTION = "demo:try"
CHOOSE_STYLE_TEXT = "برای شروع، یکی از سبک‌های زیر رو انتخاب کن و عکست رو بفرست. ✨"
GOTHIC_STOP_MOTION_TITLE = "عروسک استاپ‌موشن گوتیک"
GOTHIC_STOP_MOTION_PROMPT = Path(__file__).with_name("content") / "gothic-stop-motion-prompt.txt"
DEFAULT_CATEGORIES = [
    ("ایده‌ی دلخواه", "✍️", True),
    ("قاب سینمایی", "🎬", False), ("تصویرسازی هنری", "🖌️", False),
    ("دنیای کودکانه", "🧸", False), ("پرتره استودیویی", "📸", False),
    ("خیال و رویا", "🌈", False), ("رد پای گذشته", "🕰️", False),
    ("قاب‌های دونفره", "💛", False), ("قصه‌های خانوادگی", "🏡", False),
    ("چهره کارتونی", "🪄", False), ("استایل و پوشش", "🧥", False),
    ("سفر در یک قاب", "🧭", False), ("دوستان پشمالو", "🐾", False),
    ("ویترین محصول", "🛍️", False), ("جشن و خاطره", "🎈", False),
    ("رنگ فصل‌ها", "🍃", True),
]
DEFAULT_DESCRIPTIONS = {
    "ایده‌ی دلخواه": "ایده‌ات لازم نیست توی یک قالب جا بشه. این مسیر برای خیال‌هایی‌ه که دوست داری با زبان خودت تعریفشون کنی. ✍️",
    "قاب سینمایی": "نور، رنگ و کادربندی می‌تونن یک عکس رو شبیه لحظه‌ای از یک فیلم کنن. اینجا سراغ حال‌وهوای داستانی و قاب‌های پرحس می‌ریم. 🎬",
    "تصویرسازی هنری": "وقتی عکس، نقطه شروع یک اثر هنری می‌شه. این دسته برای کشف رنگ‌ها، بافت‌ها و نگاه‌های متفاوت به یک تصویر است. 🖌️",
    "دنیای کودکانه": "قاب‌هایی با حس بازی، کشف و قصه؛ برای ایده گرفتن از دنیای شیرین و پررنگ کودکی. 🧸",
    "پرتره استودیویی": "یک چهره، یک نور حساب‌شده و یک قاب تمیز. این مسیر روی شخصیت، نگاه و حس پرتره تمرکز داره. 📸",
    "خیال و رویا": "جایی برای رنگ‌های ناممکن، فضاهای رویایی و قصه‌هایی که در عکس‌های روزمره جا نمی‌شن. 🌈",
    "رد پای گذشته": "گاهی یک رنگ کهنه یا بافت کاغذ، تمام حس یک خاطره رو زنده می‌کنه. این دسته حال‌وهوای قاب‌های قدیمی رو دنبال می‌کنه. 🕰️",
    "قاب‌های دونفره": "یک قاب برای دو نفر و داستانی که بینشونه؛ از لحظه‌های صمیمی تا ایده‌های متفاوت برای کنار هم بودن. 💛",
    "قصه‌های خانوادگی": "برای خاطره‌هایی که با کنار هم بودن ساخته می‌شن؛ قاب‌هایی با حس خانه، صمیمیت و آدم‌های عزیز. 🏡",
    "چهره کارتونی": "همون شخصیت آشنا با یک نگاه بازیگوش و تصویرسازی‌شده؛ این مسیر به دنیای چهره‌های کارتونی سر می‌زنه. 🪄",
    "استایل و پوشش": "رنگ، جنس و ترکیب لباس‌ها هر کدوم بخشی از یک داستان‌اند. این دسته برای ایده گرفتن از حال‌وهوای پوشش و استایل است. 🧥",
    "سفر در یک قاب": "گاهی یک تصویر، حس یک سفر رو با خودش میاره؛ از خیابان‌های ناآشنا تا چشم‌اندازهایی که دوست داریم ببینیم. 🧭",
    "دوستان پشمالو": "نگاه‌های کنجکاو، شیطنت‌های کوچک و شخصیت‌های دوست‌داشتنی؛ این مسیر مخصوص ایده‌های تصویری با همراهان حیوانی ماست. 🐾",
    "ویترین محصول": "وقتی یک محصول، قهرمان قاب می‌شه؛ این دسته به نور، پس‌زمینه و جزئیاتی فکر می‌کنه که آن را بهتر معرفی می‌کنند. 🛍️",
    "جشن و خاطره": "برای لحظه‌هایی که ارزش ثبت شدن دارن؛ ایده‌هایی با حال‌وهوای جشن، مناسبت و یادگاری‌های شخصی. 🎈",
    "رنگ فصل‌ها": "هر فصل، نور و رنگ خودش رو داره. اینجا از شکوفه‌های بهار تا آرامش قاب‌های زمستانی الهام می‌گیریم. 🍃",
}


def default_welcome(name="بومیا"):
    return (f"سلام! به {name} خوش اومدی 👋\n\n"
            "اینجا هر عکس می‌تونه شروع یک داستان تازه باشه. ✨\n\n"
            "برای کدوم قاب ایده داری؟\n"
            "🧑‍🎨 پرتره‌ای با حال‌وهوای خودت\n"
            "🏡 خاطره‌ای کنار آدم‌های عزیزت\n"
            "🧸 یک دنیای خیالی برای کوچولوها\n"
            "🛍 نمایی تازه برای محصولت\n\n"
            "برای انتخاب سبک و دیدن دسته‌ها، «ساخت تصویر» رو بزن. 🌱")


class CategoryMenu:
    @staticmethod
    def welcome_keyboard():
        return {"inline_keyboard": [
            [{"text": CREATE_IMAGE_BUTTON, "callback_data": DEMO_MENU_ACTION}],
            [{"text": "💳 اعتبار من", "callback_data": "credits:balance"}],
        ]}

    def __init__(self, database):
        self.database = str(database)
        with closing(self.db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bot_menu_settings (
                    id INTEGER PRIMARY KEY CHECK(id=1), intro TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bot_menu_demo (
                    id INTEGER PRIMARY KEY CHECK(id=1), category_id INTEGER NOT NULL, image_file TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bot_categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                    emoji TEXT NOT NULL DEFAULT '', response_text TEXT NOT NULL DEFAULT '',
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    full_width INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS bot_menu_migrations (name TEXT PRIMARY KEY);
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(bot_categories)")}
            for name, definition in {"parent_id": "INTEGER", "image_url": "TEXT NOT NULL DEFAULT ''",
                                     "image_file": "TEXT NOT NULL DEFAULT ''", "generation_prompt": "TEXT NOT NULL DEFAULT ''",
                                     "shortcut_target_id": "INTEGER"}.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE bot_categories ADD COLUMN {name} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS category_parent_order ON bot_categories(parent_id,sort_order,id)")
            fresh = db.execute("INSERT OR IGNORE INTO bot_menu_settings VALUES (1, ?)", (MENU_INTRO,)).rowcount
            if fresh:
                db.executemany("INSERT INTO bot_categories (title,emoji,sort_order,full_width) VALUES (?,?,?,?)",
                               [(title, emoji, index*10, int(full)) for index,(title,emoji,full) in enumerate(DEFAULT_CATEGORIES)])
            # Fill only empty built-in descriptions, once; retain all custom text.
            if db.execute("INSERT OR IGNORE INTO bot_menu_migrations VALUES ('descriptions_v1')").rowcount:
                db.executemany("UPDATE bot_categories SET response_text=? WHERE title=? AND response_text=''",
                               [(description,title) for title,description in DEFAULT_DESCRIPTIONS.items()])
            if db.execute("INSERT OR IGNORE INTO bot_menu_migrations VALUES ('hierarchy_v1')").rowcount:
                first = db.execute("SELECT id FROM bot_categories WHERE parent_id IS NULL AND enabled=1 ORDER BY sort_order,id LIMIT 1").fetchone()
                if first:
                    child = db.execute("INSERT INTO bot_categories(title,emoji,response_text,sort_order,full_width,parent_id) VALUES (?,?,?,?,?,?)",
                                       ("پرتره‌ای با سلیقه تو", "📸", "برای قاب بعدی‌ات، یکی از حال‌وهواهای زیر رو انتخاب کن. 🌱", 0, 1, first["id"])).lastrowid
                    db.executemany("INSERT INTO bot_categories(title,emoji,response_text,sort_order,parent_id) VALUES (?,?,?,?,?)",
                                   [(title, emoji, "این حال‌وهوا انتخاب شد. قابلیت ارسال عکس و ساخت تصویر در مرحله بعد فعال می‌شود.", index*10, child)
                                    for index, (title,emoji) in enumerate([("نور نرم روز","🌤️"),("کنتراست سینمایی","🎞️"),("پس‌زمینه ساده","🤍")])])
            if db.execute("INSERT OR IGNORE INTO bot_menu_migrations VALUES ('gothic_stop_motion_v1')").rowcount:
                parent = db.execute("""SELECT id FROM bot_categories
                    WHERE parent_id IS NULL AND title=? ORDER BY sort_order,id LIMIT 1""", ("چهره کارتونی",)).fetchone()
                if parent:
                    db.execute("""INSERT INTO bot_categories
                        (title, response_text, sort_order, parent_id, generation_prompt)
                        SELECT ?, ?, COALESCE(MAX(sort_order), -10) + 10, ?, ?
                        FROM bot_categories WHERE parent_id=?
                        HAVING COUNT(*) < 60 AND COUNT(CASE WHEN title=? THEN 1 END)=0
                        """, (GOTHIC_STOP_MOTION_TITLE,
                              "عکست رو بفرست تا به یک صحنهٔ استاپ‌موشن با عروسک دست‌ساز و دکور مینیاتوری تبدیلش کنیم.",
                              parent["id"], self._clean_prompt(GOTHIC_STOP_MOTION_PROMPT.read_text(encoding="utf-8")),
                              parent["id"], GOTHIC_STOP_MOTION_TITLE))
            db.commit()

    def db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def intro(self):
        with closing(self.db()) as db:
            return db.execute("SELECT intro FROM bot_menu_settings WHERE id=1").fetchone()[0]

    def save_intro(self, text):
        text = text.strip()
        if not text or len(text) > 1500:
            raise BotError("متن بالای منو باید بین ۱ تا ۱۵۰۰ نویسه باشد.")
        with closing(self.db()) as db:
            db.execute("UPDATE bot_menu_settings SET intro=? WHERE id=1", (text,))
            db.commit()

    def categories(self, active_only=False, parent_id=None):
        with closing(self.db()) as db:
            where = "WHERE parent_id IS ?" + (" AND enabled=1" if active_only else "")
            return [dict(row) for row in db.execute(f"SELECT * FROM bot_categories {where} ORDER BY sort_order,id", (parent_id,))]

    def all_categories(self):
        with closing(self.db()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM bot_categories ORDER BY sort_order,id")]

    def path(self, category_id):
        items = {item["id"]:item for item in self.all_categories()}
        path, seen = [], set()
        while category_id is not None:
            if category_id in seen or category_id not in items:
                return []
            seen.add(category_id)
            item = items[category_id]
            path.insert(0,item)
            category_id = item["parent_id"]
        return path

    def category(self, category_id, active_only=False):
        with closing(self.db()) as db:
            row = db.execute("SELECT * FROM bot_categories WHERE id=?" + (" AND enabled=1" if active_only else ""), (category_id,)).fetchone()
        if row and active_only:
            path = self.path(category_id)
            if not path or not all(item["enabled"] for item in path):
                return None
            if row["shortcut_target_id"] and not self.generation_option(category_id):
                return None
        return dict(row) if row else None

    @staticmethod
    def label(category):
        return f"{category['emoji']} {category['title']}".strip()

    def response(self, category):
        text = category["response_text"]
        if not text and self.rows(category["id"]):
            text = CHOOSE_STYLE_TEXT
        return f"{self.label(category)}\n\n{text}" if text else self.label(category)

    def demo(self):
        with closing(self.db()) as db:
            row = db.execute("SELECT category_id,image_file FROM bot_menu_demo WHERE id=1").fetchone()
        if row and IMAGE_NAME.fullmatch(row["image_file"]) and self.generation_option(row["category_id"]):
            return dict(row)
        return None

    @staticmethod
    def demo_keyboard():
        return {"inline_keyboard": [
            [{"text": "📸 همین سبک رو امتحان کن", "callback_data": DEMO_TRY_ACTION}],
            [{"text": "🎨 دیدن همهٔ سبک‌ها", "callback_data": "menu:home"}],
        ]}

    @staticmethod
    def next_image_keyboard():
        return {"inline_keyboard": [[
            {"text": "🎨 یه سبک دیگه امتحان کن", "callback_data": "menu:home"},
        ]]}

    @staticmethod
    def _clean_prompt(prompt):
        return prompt.replace("\r\n", "\n").replace("\r", "\n").strip()

    def save_generation_prompt(self, category_id, prompt, previous):
        prompt = self._clean_prompt(prompt)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT leaf.generation_prompt FROM bot_categories leaf
                JOIN bot_categories parent ON parent.id=leaf.parent_id
                WHERE leaf.id=? AND leaf.shortcut_target_id IS NULL AND NOT EXISTS (
                    SELECT 1 FROM bot_categories child WHERE child.parent_id=leaf.id
                )""", (category_id,)).fetchone()
            if row is None:
                raise BotError("این سبک نهایی پیدا نشد.", 404)
            if self._clean_prompt(row["generation_prompt"]) != self._clean_prompt(previous):
                raise BotError("پرامپت در صفحه دیگری تغییر کرده است. صفحه را تازه کنید.", 409)
            db.execute("UPDATE bot_categories SET generation_prompt=? WHERE id=?", (prompt, category_id))
        return prompt

    def save(self, category_id, title, emoji, response_text, sort_order, full_width, enabled,
             parent_id=None, image_url="", image_file=None, generation_prompt=None):
        title, emoji, response_text = title.strip(), emoji.strip(), response_text.strip()
        if not title or len(title)>48 or len(emoji)>16 or len(response_text)>3500:
            raise BotError("عنوان تا ۴۸، نماد تا ۱۶ و متن پاسخ تا ۳۵۰۰ نویسه مجاز است.")
        try:
            order = int(sort_order)
            if not -9999 <= order <= 9999:
                raise ValueError
        except (TypeError, ValueError):
            raise BotError("ترتیب باید عددی بین منفی ۹۹۹۹ تا ۹۹۹۹ باشد.") from None
        image_url = image_url.strip()
        try:
            image = urlsplit(image_url)
        except ValueError:
            raise BotError("نشانی تصویر معتبر نیست.") from None
        if image_url and (len(image_url)>2048 or image.scheme!="https" or not image.hostname or image.username or image.password or any(c.isspace() for c in image_url)):
            raise BotError("برای تصویر، یک نشانی مستقیم HTTPS معتبر وارد کنید.")
        try:
            parent_id = int(parent_id) if parent_id not in (None, "") else None
        except (TypeError,ValueError):
            raise BotError("دسته بالاتر معتبر نیست.") from None
        with closing(self.db()) as db:
            db.execute("BEGIN IMMEDIATE")
            items = {row["id"]:dict(row) for row in db.execute("SELECT * FROM bot_categories")}
            if category_id is not None and category_id not in items:
                raise BotError("دسته پیدا نشد. صفحه را تازه کنید.")
            shortcut_target = items[category_id]["shortcut_target_id"] if category_id else None
            if (parent_id is None and shortcut_target) or (parent_id in items and items[parent_id]["shortcut_target_id"]):
                raise BotError("میان‌بر باید داخل یک منو باشد و زیرمجموعه ندارد.")
            image_file = image_file if image_file is not None else (items[category_id]["image_file"] if category_id else "")
            if image_file and not IMAGE_NAME.fullmatch(image_file):
                raise BotError("تصویر ذخیره‌شده معتبر نیست.")
            parent, ancestors = parent_id, set()
            while parent is not None:
                if parent == category_id or parent in ancestors or parent not in items:
                    raise BotError("دسته بالاتر معتبر نیست؛ دسته نمی‌تواند زیرمجموعه خودش باشد.")
                ancestors.add(parent)
                parent = items[parent]["parent_id"]
            def subtree_height(node):
                return 1 + max((subtree_height(item["id"]) for item in items.values() if item["parent_id"]==node), default=0)
            height = subtree_height(category_id) if category_id else 1
            if len(ancestors) + height > 3:
                raise BotError("منوی ربات حداکثر سه سطح دارد: دسته، زیردسته و گزینه نهایی.")
            if generation_prompt is None:
                generation_prompt = items[category_id]["generation_prompt"] if category_id else ""
            generation_prompt = self._clean_prompt(generation_prompt)
            if not ancestors or height > 1 or shortcut_target:
                generation_prompt = ""
            siblings = sum(item["parent_id"]==parent_id and item["id"]!=category_id for item in items.values())
            if siblings>=60 or (category_id is None and len(items)>=300):
                raise BotError("حداکثر ۶۰ گزینه در هر منو و ۳۰۰ گزینه در کل مجاز است.")
            values = (title, emoji, response_text, order, int(full_width), int(enabled), parent_id, image_url, image_file, generation_prompt)
            if category_id is None:
                category_id = db.execute("""INSERT INTO bot_categories
                    (title,emoji,response_text,sort_order,full_width,enabled,parent_id,image_url,image_file,generation_prompt)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""", values).lastrowid
            else:
                if not db.execute("""UPDATE bot_categories SET title=?,emoji=?,response_text=?,sort_order=?,full_width=?,
                    enabled=?,parent_id=?,image_url=?,image_file=?,generation_prompt=? WHERE id=?""", (*values,category_id)).rowcount:
                    raise BotError("دسته پیدا نشد. صفحه را تازه کنید.")
            db.commit()
        return category_id

    def generation_option(self, category_id):
        with closing(self.db()) as db:
            row = db.execute("""WITH enabled_leaves AS (
                    SELECT leaf.* FROM bot_categories leaf
                    JOIN bot_categories parent ON parent.id=leaf.parent_id
                    LEFT JOIN bot_categories root ON root.id=parent.parent_id
                    WHERE leaf.enabled AND parent.enabled
                      AND (parent.parent_id IS NULL OR (root.enabled AND root.parent_id IS NULL))
                      AND NOT EXISTS (SELECT 1 FROM bot_categories child WHERE child.parent_id=leaf.id)
                )
                SELECT target.* FROM enabled_leaves choice JOIN enabled_leaves target
                  ON target.id=COALESCE(choice.shortcut_target_id, choice.id)
                WHERE choice.id=? AND target.shortcut_target_id IS NULL AND target.generation_prompt<>''
                """, (category_id,)).fetchone()
            return dict(row) if row else None

    def save_image(self, category_id, image_file):
        if image_file and not IMAGE_NAME.fullmatch(image_file):
            raise BotError("تصویر ذخیره‌شده معتبر نیست.")
        with closing(self.db()) as db, db:
            if not db.execute("UPDATE bot_categories SET image_file=?,image_url='' WHERE id=?",
                              (image_file, category_id)).rowcount:
                raise BotError("دسته موردنظر پیدا نشد.")

    def delete(self, category_id):
        with closing(self.db()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM bot_categories WHERE parent_id=?", (category_id,)).fetchone():
                raise BotError("این دسته زیرمجموعه دارد. ابتدا زیرمجموعه‌ها را جابه‌جا یا حذف کنید.")
            db.execute("DELETE FROM bot_categories WHERE id=?", (category_id,))
            db.commit()

    def rows(self, parent_id=None):
        rows, pending = [], []
        for category in self.categories(active_only=True, parent_id=parent_id):
            if category["shortcut_target_id"] and not self.generation_option(category["id"]):
                continue
            if category["full_width"]:
                if pending:
                    rows.append(pending)
                    pending = []
                rows.append([category])
            else:
                pending.append(category)
                if len(pending)==2:
                    rows.append(pending)
                    pending = []
        if pending:
            rows.append(pending)
        return rows

    def keyboard(self, parent_id=None):
        keyboard = []
        for row in self.rows(parent_id):
            buttons = [{"text":self.label(category), "callback_data":f"category:{category['id']}"} for category in row]
            if len(row) == 1 and not row[0]["full_width"]:
                # Telegram divides a row equally between its buttons. Reserve the
                # other column rather than silently promoting a half-width item.
                buttons.append({"text":"·", "disabled":{}})
            keyboard.append(buttons)
        parent=self.category(parent_id) if parent_id is not None else None
        back=(f"category:{parent['parent_id']}" if parent["parent_id"] is not None else "menu:home") if parent else "menu:welcome"
        keyboard.append([{"text":"↩️ بازگشت", "callback_data":back}])
        return {"inline_keyboard": keyboard}

    def category_keyboard(self, category):
        return self.keyboard(category["id"])

    def content(self):
        return self.intro() if self.categories(active_only=True) else "دسته‌ای برای انتخاب فعال نیست. کمی بعد دوباره سر بزن. 🌱"
