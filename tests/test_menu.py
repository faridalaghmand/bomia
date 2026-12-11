import tempfile
import threading
import unittest
from pathlib import Path

from main import create_app
from bot_menu import CategoryMenu, default_welcome
from telegram_bot import BotError, BotService
from test_bot import FakeTelegram, TOKEN


class CategoryMenuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name)/"test.sqlite3")
        self.fake = FakeTelegram()
        self.app = create_app({"TESTING":True,"ADMIN_BOOTSTRAP_PASSWORD": "test-password", "BOT_ENVIRONMENT":"website","DATABASE":self.database,"SECRET_KEY":"tests",
                               "TELEGRAM_CLIENT_FACTORY":self.fake.factory})
        self.bot = self.app.extensions["telegram_bot"]
        self.bot.save(TOKEN,"بومیا")
        self.client = self.app.test_client()

    def tearDown(self):
        self.bot.shutdown()
        self.temp.cleanup()

    def authenticate(self):
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
            session["csrf_token"] = "test-csrf"

    def save(self, **changes):
        values = dict(category_id=None,title="دسته آزمایشی",emoji="🌱",response_text="توضیح دسته",sort_order=5,full_width=False,enabled=True)
        values.update(changes)
        return self.bot.menu.save(**values)

    def clear_categories(self):
        items=sorted(self.bot.menu.all_categories(), key=lambda item:len(self.bot.menu.path(item["id"])), reverse=True)
        for item in items:
            self.bot.menu.delete(item["id"])

    def callback(self, data, sender=7):
        self.bot._reply(self.fake.factory(TOKEN), {"callback_query":{"id":"test-query","data":data,
            "from":{"id":sender,"first_name":"کاربر"},"message":{"message_id":11,"chat":{"id":7,"type":"private"}}}})

    def test_start_sends_one_welcome_and_button_opens_current_categories(self):
        self.bot.save_messages("معرفی","سلام اختصاصی")
        self.bot.menu.save_intro("مسیرت رو انتخاب کن")
        self.bot._reply(self.fake.factory(TOKEN),{"message":{"chat":{"id":7,"type":"private"},"text":"/start"}})
        self.assertEqual(self.fake.calls[-2], ("sendChatAction", {"chat_id": 7, "action": "typing"}))
        sends = [payload for method,payload in self.fake.calls if method=="sendMessage"]
        self.assertEqual(len(sends),1)
        self.assertEqual(sends[0]["text"],"سلام اختصاصی")
        self.assertEqual(sends[0]["reply_markup"]["inline_keyboard"], [
            [{"text": "🎨 ساخت تصویر", "callback_data": "menu:demo"}],
            [{"text": "💳 اعتبار من", "callback_data": "credits:balance"}],
        ])
        self.save(title="دسته تازه بعد از شروع",sort_order=-9999)
        self.callback(sends[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
        self.assertEqual(self.fake.calls[-2], ("sendChatAction", {"chat_id": 7, "action": "typing"}))
        method,payload=self.fake.calls[-1]
        self.assertEqual(method,"sendMessage")
        self.assertEqual(payload["text"],"مسیرت رو انتخاب کن")
        self.assertEqual(payload["reply_markup"],self.bot.menu.keyboard())
        self.assertIn("دسته تازه بعد از شروع",str(payload["reply_markup"]))

    def test_menu_command_and_create_image_text_still_open_menu(self):
        for text in ("/menu","دسته‌بندی‌ها","ساخت تصویر","🎨 ساخت تصویر"):
            self.bot._reply(self.fake.factory(TOKEN),{"message":{"chat":{"id":7,"type":"private"},"text":text}})
            self.assertEqual(self.fake.calls[-2], ("sendChatAction", {"chat_id": 7, "action": "typing"}))
            self.assertEqual(self.fake.calls[-1],("sendMessage",{"chat_id":7,"text":self.bot.menu.content(),"reply_markup":self.bot.menu.keyboard()}))

    def test_button_reply_does_not_wait_for_slow_acknowledgement_or_typing(self):
        client = self.fake.factory(TOKEN)
        original_call = client.call
        release = threading.Event()
        started = {method: threading.Event() for method in ("answerCallbackQuery", "sendChatAction")}
        completed = {method: threading.Event() for method in started}

        def slow_optional_call(method, **payload):
            if method in started:
                started[method].set()
                release.wait(3)
                completed[method].set()
                return True
            return original_call(method, **payload)

        client.call = slow_optional_call
        try:
            self.bot._reply(client, {"callback_query": {
                "id": "slow-button", "data": "menu:home", "from": {"id": 7},
                "message": {"message_id": 11, "chat": {"type": "private", "id": 7}},
            }})
            self.assertTrue(all(event.is_set() for event in started.values()))
            self.assertFalse(any(event.is_set() for event in completed.values()))
            self.assertEqual(self.fake.calls[-1][1]["text"], self.bot.menu.content())
        finally:
            release.set()

    def test_default_welcome_is_original_bomia_copy(self):
        self.assertIn("بومیا",default_welcome())
        self.assertNotIn("پیکاسو",default_welcome())
        self.assertIn("داستان تازه",self.bot.messages()["welcome_message"])

    def test_defaults_seed_only_once_even_when_all_deleted(self):
        self.assertEqual(len(self.bot.menu.categories()),16)
        self.clear_categories()
        restarted = CategoryMenu(self.database)
        self.assertEqual(restarted.categories(),[])
        self.assertEqual(restarted.keyboard(),{"inline_keyboard":[[{"text":"↩️ بازگشت","callback_data":"menu:welcome"}]]})
        self.assertIn("فعال نیست",restarted.content())

    def test_order_full_width_and_hidden_buttons(self):
        self.clear_categories()
        a = self.save(title="اول",sort_order=-2)
        b = self.save(title="دوم",sort_order=-1)
        c = self.save(title="کامل",sort_order=0,full_width=True)
        self.save(title="پنهان",sort_order=0,enabled=False)
        rows = self.bot.menu.rows()
        self.assertEqual([[item["id"] for item in row] for row in rows],[[a,b],[c]])
        for row in self.bot.menu.keyboard()["inline_keyboard"]:
            self.assertIn(len(row),(1,2))
            for button in row:
                self.assertLessEqual(len(button["callback_data"].encode()),64)

    def test_welcome_category_and_back_preserve_every_previous_message(self):
        category_id = self.save(response_text="ایده‌های تازه برای این مسیر")
        self.bot._reply(self.fake.factory(TOKEN), {"message": {"chat": {"id": 7, "type": "private"}, "text": "/start"}})
        welcome = self.fake.calls[-1][1].copy()
        self.callback("menu:home")
        self.callback(f"category:{category_id}")
        self.assertEqual(self.fake.calls[-2], ("sendChatAction", {"chat_id": 7, "action": "typing"}))
        method,payload = self.fake.calls[-1]
        self.assertEqual(method,"sendMessage")
        self.assertIn("ایده‌های تازه",payload["text"])
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"],"menu:home")
        self.callback("menu:home")
        self.assertEqual(self.fake.calls[-1][1]["reply_markup"],self.bot.menu.keyboard())
        sends = [payload for method, payload in self.fake.calls if method == "sendMessage"]
        self.assertEqual(len(sends), 4)
        self.assertEqual(sends[0], welcome)
        self.assertEqual(sends[1]["text"], self.bot.menu.content())
        self.assertIn("ایده‌های تازه", sends[2]["text"])
        self.assertEqual(sends[3]["text"], self.bot.menu.content())
        self.callback("menu:welcome")
        self.assertEqual(self.fake.calls[-2], ("sendChatAction", {"chat_id": 7, "action": "typing"}))
        self.assertEqual(self.fake.calls[-1], ("sendMessage", welcome))
        self.assertFalse(any(method in {"editMessageText", "editMessageReplyMarkup", "deleteMessage"} for method, _ in self.fake.calls))

    def test_unchecking_full_width_keeps_unpaired_button_half_width(self):
        self.clear_categories()
        category_id = self.save(title="گزینه تنها",full_width=True)
        self.assertEqual(len(self.bot.menu.keyboard()["inline_keyboard"][0]),1)
        self.authenticate()
        response = self.client.post("/admin/categories/save", data={
            "csrf_token":"test-csrf", "id":category_id, "title":"گزینه تنها",
            "emoji":"🌱", "sort_order":"1", "response_text":"", "enabled":"on",
            # Browser omits full_width entirely when its checkbox is unchecked.
        })
        self.assertEqual(response.status_code,302)
        self.assertFalse(self.bot.menu.category(category_id)["full_width"])
        row = self.bot.menu.keyboard()["inline_keyboard"][0]
        self.assertEqual(len(row),2)
        self.assertEqual(row[0]["callback_data"],f"category:{category_id}")
        self.assertEqual(row[1],{"text":"·","disabled":{}})
        for path in ("/admin/categories", "/admin/bot"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertNotIn('class="category-button-row full"',html)
            self.assertIn('class="category-button-row "',html)

    def test_half_width_before_full_width_preserves_order_and_columns(self):
        self.clear_categories()
        first = self.save(title="نیمه اول",sort_order=0)
        full = self.save(title="سراسری",sort_order=1,full_width=True)
        last = self.save(title="نیمه آخر",sort_order=2)
        rows = self.bot.menu.keyboard()["inline_keyboard"][:-1]
        self.assertEqual([len(row) for row in rows],[2,1,2])
        self.assertEqual([row[0]["callback_data"] for row in rows],[f"category:{first}",f"category:{full}",f"category:{last}"])
        self.assertIn("disabled",rows[0][1])
        self.assertIn("disabled",rows[2][1])

    def test_hidden_deleted_and_malformed_callbacks_refresh_safely(self):
        category_id = self.save(enabled=False)
        for data in (f"category:{category_id}","category:999999","category:bad-id","category:999999999999999999999"):
            self.fake.calls.clear()
            self.callback(data)
            replies = {method: payload for method, payload in self.fake.calls}
            self.assertEqual(replies["sendMessage"]["text"], self.bot.menu.content())
            self.assertIn("دیگر فعال نیست", replies["answerCallbackQuery"]["text"])

    def test_callback_cannot_operate_on_someone_elses_chat(self):
        self.callback("menu:home",sender=8)
        self.assertEqual(self.fake.calls[-1][0],"answerCallbackQuery")
        self.assertFalse(any(method in {"sendChatAction", "sendMessage", "editMessageText", "deleteMessage"}
                             for method, _ in self.fake.calls))

    def test_edits_apply_without_restarting_polling(self):
        category_id = self.save(title="قبل")
        self.save(category_id=category_id,title="بعد",response_text="پاسخ جدید",full_width=True)
        self.callback(f"category:{category_id}")
        self.assertIn("بعد",self.fake.calls[-1][1]["text"])
        self.assertIn("پاسخ جدید",self.fake.calls[-1][1]["text"])

    def test_admin_routes_create_edit_delete_and_validate(self):
        self.authenticate()
        self.assertEqual(self.client.get("/admin/categories").status_code,200)
        form={"csrf_token":"test-csrf","title":"<b>تست</b>","emoji":"🌱","sort_order":"-1","response_text":"پاسخ","enabled":"on"}
        self.assertEqual(self.client.post("/admin/categories/save",data=form).status_code,302)
        category = next(item for item in self.bot.menu.categories() if item["title"]==form["title"])
        self.assertEqual(category["sort_order"],-1)
        html=self.client.get("/admin/categories").get_data(as_text=True)
        self.assertIn("&lt;b&gt;تست&lt;/b&gt;",html)
        self.assertIn('min="-9999"',html)
        form.update(id=category["id"],title="ویرایش",full_width="on",sort_order="-9999")
        self.assertEqual(self.client.post("/admin/categories/save",data=form).status_code,302)
        self.assertTrue(self.bot.menu.category(category["id"])["full_width"])
        self.assertEqual(self.bot.menu.categories()[0]["id"],category["id"])
        response=self.client.post(f"/admin/categories/{category['id']}/delete",data={"csrf_token":"test-csrf"})
        self.assertEqual(response.status_code,302)
        self.assertIsNone(self.bot.menu.category(category["id"]))

    def test_admin_and_csrf_required(self):
        self.assertEqual(self.client.get("/admin/categories").status_code,302)
        for path in ("/admin/categories/save","/admin/categories/intro","/admin/categories/1/delete"):
            self.assertEqual(self.client.post(path).status_code,400)

    def test_limits_are_checked_without_changing_existing_categories(self):
        for changes in ({"title":""},{"title":"x"*49},{"sort_order":"invalid"},{"sort_order":10000},{"sort_order":-10000},{"response_text":"x"*3501}):
            with self.assertRaises(BotError):
                self.save(**changes)
        self.assertEqual(len(self.bot.menu.categories()),16)
        with self.assertRaises(BotError):
            self.bot.menu.save_intro("x"*1501)

    def test_custom_welcome_is_preserved_on_restart(self):
        self.bot.save_messages("متن معرفی","پیام اختصاصی من")
        restarted=BotService(self.database,self.fake.factory)
        self.assertEqual(restarted.messages()["welcome_message"],"پیام اختصاصی من")

    def test_previous_default_welcome_upgrades_to_button_wording(self):
        old=("سلام! به بومیا خوش اومدی 👋\n\n"
             "هر عکس می‌تونه شروع یک داستان تازه باشه؛ اینجا با هم برای قاب بعدی‌ات ایده پیدا می‌کنیم. 🎨\n\n"
             "از دسته‌های پایین شروع کن و حال‌وهوایی رو که دوست داری انتخاب کن. ✨")
        self.bot.save_messages("معرفی",old)
        restarted=BotService(self.database,self.fake.factory)
        self.assertEqual(restarted.messages()["welcome_message"],default_welcome())
        self.assertIn("ساخت تصویر",restarted.messages()["welcome_message"])

    def test_built_in_descriptions_are_shown_when_entering_category(self):
        categories=self.bot.menu.categories()
        self.assertTrue(all(item["response_text"] for item in categories))
        selected=categories[1]
        self.callback(f"category:{selected['id']}")
        response=self.fake.calls[-1][1]["text"]
        self.assertTrue(response.startswith(self.bot.menu.label(selected)+"\n\n"))
        self.assertIn(selected["response_text"],response)

    def test_description_upgrade_does_not_overwrite_custom_or_cleared_text(self):
        selected=self.bot.menu.categories()[0]
        self.save(category_id=selected["id"],title=selected["title"],response_text="توضیحات اختصاصی من")
        restarted=CategoryMenu(self.database)
        self.assertEqual(restarted.category(selected["id"])["response_text"],"توضیحات اختصاصی من")
        self.save(category_id=selected["id"],title=selected["title"],response_text="")
        restarted=CategoryMenu(self.database)
        self.assertEqual(restarted.category(selected["id"])["response_text"],"")


if __name__=="__main__":
    unittest.main()
