import io
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from bot_common import BotError, WorkerLock
from bot_credits import IMAGE_CREDIT_COST, STARTING_CREDITS
from bot_menu import CHOOSE_STYLE_TEXT, DEMO_MENU_ACTION, DEMO_TRY_ACTION
from codex_images import OUTPUT_SIZE
from gallery_examples import FEATURED
from greeting_cards import CARD_TEXT_LIMIT, CARD_TEXT_PROMPT, YALDA_CARD_DIRECTION, YALDA_TITLE, add_yalda_overlay
from image_requests import PREVIEW_SIZE, REQUEST_TTL, image_upload
from image_safety import MODULE_IDS
from login_alerts import LoginAlerts
from main import create_app
from test_bot import FakeTelegram, TOKEN


def picture(fmt):
    data = io.BytesIO()
    Image.new("RGB", (36, 24), "#8488af").save(data, fmt)
    return data.getvalue()


class Generator:
    def __init__(self):
        self.calls = []
        self.result = picture("PNG")

    def executable(self):
        return "test-codex"

    def generate(self, image, prompt):
        self.calls.append((image, prompt))
        return self.result


class ImageRequestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fake = FakeTelegram()
        self.generator = Generator()
        self.app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "BOT_ENVIRONMENT": "local", "EXTERNAL_BOT_WORKER": False,
                               "DATABASE": str(Path(temp.name) / "test.sqlite3"), "SECRET_KEY": "tests",
                               "TELEGRAM_CLIENT_FACTORY": self.fake.factory, "IMAGE_GENERATOR": self.generator})
        self.bot = self.app.extensions["telegram_bot"]
        self.bot.save(TOKEN, "ربات آزمایش")
        self.bot_id = self.bot._settings()["bot_id"]
        self.service = self.bot.image_requests
        self.admin = self.app.test_client()
        with self.admin.session_transaction() as session:
            session["admin_id"] = 1
            session["csrf_token"] = "test-csrf"
        self.chat = {"type": "private", "id": 7}
        self.telegram = self.fake.factory(TOKEN)
        self.telegram.download_photo = lambda _file, _limit: (picture("JPEG"), "jpg")
        self.bot._reply(self.telegram, {"message": {"chat": self.chat, "message_id": 1, "text": "/start"}})
        root = self.bot.menu.categories()[0]
        self.parent = self.bot.menu.categories(parent_id=root["id"])[0]["id"]
        self.prompt = "Make a watercolor with teal accents."
        response = self.admin.post("/admin/categories/save", data={
            "csrf_token": "test-csrf", "title": "آبرنگ", "sort_order": "-345", "enabled": "on",
            "generation_prompt": self.prompt, "parent_id": self.parent,
        })
        self.assertEqual(response.status_code, 302)
        self.style = self.bot.menu.categories(parent_id=self.parent)[0]
        self.assertEqual(self.style["generation_prompt"], self.prompt)

    def _choose_style(self):
        self.bot._reply(self.telegram, {"callback_query": {
            "id": "choice", "data": f"category:{self.style['id']}", "from": {"id": 7},
            "message": {"chat": self.chat, "message_id": 2},
        }})
        self.assertIn("عکست رو همین‌جا بفرست", self.fake.calls[-1][1]["text"])
        self.assertNotIn("با ارسال عکس اجازه می‌دی", self.fake.calls[-1][1]["text"])
        self.assertNotIn(self.prompt, self.fake.calls[-1][1]["text"])

    def test_gallery_link_selects_the_style_using_the_normal_credit_check(self):
        example = FEATURED[0]
        with closing(self.bot._db()) as db, db:
            db.execute('UPDATE bot_categories SET title=? WHERE id=?', (example.style, self.style['id']))
        initial_credit = self.bot.audience.user(self.bot_id, self.chat['id'])['credit_balance']
        self.bot._reply(self.telegram, {'message': {
            'chat': self.chat, 'message_id': 2, 'text': f'/start {example.payload}',
        }})
        self.assertIn('عکست رو همین‌جا بفرست', self.fake.calls[-1][1]['text'])
        self.assertTrue(self.service.expects_photo(self.bot_id, self.chat['id']))
        self.assertEqual(self.bot.audience.user(self.bot_id, self.chat['id'])['credit_balance'], initial_credit)
        self.assertEqual(self.generator.calls, [])
        self.bot._reply(self.telegram, {'message': {
            'chat': self.chat, 'message_id': 3, 'text': '/start gallery_unlisted',
        }})
        self.assertFalse(self.service.expects_photo(self.bot_id, self.chat['id']))

    def _choose_and_upload(self, message_id=3):
        self._choose_style()
        return self._upload(message_id)

    def _upload(self, message_id):
        before_upload = len(self.fake.calls)
        self.bot._reply(self.telegram, {"message": {
            "chat": self.chat, "message_id": message_id, "photo": [{"file_id": "photo"}],
            "caption": "Do not use this user-supplied text.",
        }})
        return next((payload['text'] for method, payload in self.fake.calls[before_upload:]
                     if method == 'sendMessage'), None)

    def _settings(self, selection):
        self.assertTrue(self.service.safety.save(selection, self.service.safety.settings()["revision"]))

    def _wait_for(self, state):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            jobs = self.service.list(self.bot_id)
            if jobs and jobs[0]["state"] == state:
                job = self.service.get(self.bot_id, jobs[0]['id'])
                if not job['status_message_id'] or job['progress_stage'] == state:
                    return job['id']
            time.sleep(0.02)
        self.fail(f"Expected {state}. Current states: {[job['state'] for job in jobs]}")

    def _review(self, job, stage, **fields):
        return self.admin.post(f"/admin/image-requests/{job}", data={
            "csrf_token": "test-csrf", "stage": stage, "action": "approve", **fields,
        })

    def test_non_photo_messages_ask_for_a_photo_only_while_waiting_for_upload(self):
        self._settings([])

        def send_input(message_id, **content):
            before = len(self.fake.calls)
            self.bot._reply(self.telegram, {'message': {
                'chat': self.chat, 'message_id': message_id, **content,
            }})
            return [payload for method, payload in self.fake.calls[before:] if method == 'sendMessage']

        welcome, = send_input(3, text='سلام')
        self.assertIn('ساخت تصویر', welcome['text'])
        self.assertEqual(welcome['reply_markup'], self.bot.menu.welcome_keyboard())
        self._choose_style()
        self.assertIn('/menu', send_input(4, text='/help')[0]['text'])
        cases = {
            'text': {'text': 'aa'},
            'GIF': {'animation': {'file_id': 'animation'},
                    'document': {'file_id': 'animation', 'mime_type': 'video/mp4'}},
            'GIF file': {'document': {'file_id': 'gif', 'mime_type': 'image/gif'}},
            'audio': {'audio': {'file_id': 'music'}},
            'voice': {'voice': {'file_id': 'voice'}},
            'video': {'video': {'file_id': 'video'}},
            'sticker': {'sticker': {'file_id': 'sticker'}},
            'live photo': {'live_photo': {'file_id': 'live'}, 'photo': [{'file_id': 'preview'}]},
            'PDF': {'document': {'file_id': 'pdf', 'mime_type': 'application/pdf'}},
            'location': {'location': {'latitude': 0, 'longitude': 0}},
        }
        with patch.object(self.telegram, 'download_photo', wraps=self.telegram.download_photo) as download:
            for message_id, (name, content) in enumerate(cases.items(), 5):
                with self.subTest(message=name):
                    reminder, = send_input(message_id, **content)
                    self.assertEqual(reminder['parse_mode'], 'HTML')
                    self.assertIn('<b>عکس</b>', reminder['text'])
            download.assert_not_called()
        self.assertEqual(send_input(15, pinned_message={'message_id': 1}), [])
        self.assertEqual(self.service.list(self.bot_id), [])
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)['credit_balance'], STARTING_CREDITS)

        receipt, = send_input(16, document={'file_id': 'photo-file', 'mime_type': 'image/jpeg'})
        self.assertIn('عکست رسید', receipt['text'])
        self._wait_for('delivered')
        self.assertEqual(send_input(17, text='ممنون'), [])

    def test_menu_reminder_repeats_the_current_buttons_without_resending_the_collage(self):
        collage = 'https://example.com/birthday.jpg'
        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE bot_categories SET image_url=? WHERE id=?", (collage, self.parent))
        parent = self.bot.menu.category(self.parent)

        def tap(data):
            self.bot._reply(self.telegram, {'callback_query': {
                'id': data, 'data': data, 'from': {'id': 7},
                'message': {'chat': self.chat, 'message_id': 2},
            }})

        def remind(message_id, **content):
            before = len(self.fake.calls)
            self.bot._reply(self.telegram, {'message': {
                'chat': self.chat, 'message_id': message_id, **content,
            }})
            (method, payload), = [(method, payload) for method, payload in self.fake.calls[before:]
                                  if method in {'sendMessage', 'sendPhoto'}]
            self.assertEqual(method, 'sendMessage')
            return payload

        tap('menu:home')
        self.assertEqual(remind(3, text='سلام')['reply_markup'], self.bot.menu.keyboard())
        tap(f'category:{self.parent}')
        self.assertEqual(self.fake.calls[-1][1]['photo'], collage)
        expected = self.bot.menu.category_keyboard(parent)
        with patch.object(self.telegram, 'download_photo', wraps=self.telegram.download_photo) as download:
            self.assertEqual(remind(4, text='m')['reply_markup'], expected)
            self.assertEqual(remind(5, animation={'file_id': 'gif'})['reply_markup'], expected)
            self.assertEqual(remind(6, photo=[{'file_id': 'too-early'}])['reply_markup'], expected)
            download.assert_not_called()

        tap(f'category:{parent["parent_id"]}')
        root = self.bot.menu.category(parent['parent_id'])
        self.assertEqual(remind(7, text='m')['reply_markup'], self.bot.menu.category_keyboard(root))
        tap('credits:balance')
        self.assertEqual(remind(8, voice={'file_id': 'voice'})['reply_markup']['inline_keyboard'][0][0]['callback_data'],
                         'credits:topup')

    def test_upload_delivers_automatically_with_saved_safety_checks(self):
        self._settings(MODULE_IDS)
        with patch('image_safety.explicit_nudity_detected', return_value=False) as detector:
            reply = self._choose_and_upload()
            self.assertIn("عکست رسید!", reply)
            self.assertIn("📸", reply)
            self.assertIn("کمتر از ۲ دقیقه", reply)
            self.assertNotIn("تأیید مدیر", reply)
            job = self._wait_for("delivered")
        self.assertEqual(detector.call_count, 2)
        listing = self.admin.get("/admin/image-requests")
        detail = self.admin.get(f"/admin/image-requests/{job}")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(detail.status_code, 200)
        route = f"/admin/image-requests/{job}/preview"
        self.assertEqual(self.app.test_client().get(route).status_code, 302)
        self.assertEqual(self.admin.get(route).status_code, 404)
        for kind in ('input', 'output'):
            photo_route = f'{route}/{kind}'
            self.assertIn(photo_route, listing.get_data(as_text=True))
            self.assertIn(photo_route, detail.get_data(as_text=True))
            self.assertEqual(self.app.test_client().get(photo_route).status_code, 302)
            with self.admin.get(photo_route) as preview:
                self.assertEqual(preview.mimetype, 'image/webp')
                self.assertTrue(preview.cache_control.no_store)
                with Image.open(io.BytesIO(preview.data)) as photo:
                    self.assertEqual(photo.format, 'WEBP')
                    self.assertLessEqual(max(photo.size), max(PREVIEW_SIZE))
                    self.assertFalse(photo.getexif())
                    if kind == 'output':
                        self.assertAlmostEqual(photo.width / photo.height, 4 / 5, places=2)
        self.assertEqual(self.admin.get(f'{route}/other').status_code, 404)
        self.assertIsNone(self.service.get(self.bot_id, job)['image'])
        self.assertEqual(self.generator.calls[0][1], self.prompt)
        with Image.open(io.BytesIO(self.generator.calls[0][0])) as source:
            self.assertEqual(source.format, "JPEG")
            self.assertFalse(source.getexif())
        self.assertIsNone(self._upload(3))
        self.assertEqual(len(self.generator.calls), 1)
        sent = [payload for method, payload in self.fake.calls if method == 'sendPhoto']
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['chat_id'], self.chat['id'])
        self.assertEqual(sent[0]['request_timeout'], 60)
        photo_index = next(i for i, (method, _) in enumerate(self.fake.calls) if method == 'sendPhoto')
        self.assertIn(('sendChatAction', {'chat_id': self.chat['id'], 'action': 'upload_photo'}),
                      self.fake.calls[:photo_index])
        with Image.open(io.BytesIO(sent[0]['photo'].data)) as delivered:
            self.assertEqual(delivered.format, "JPEG")
            self.assertEqual(delivered.size, OUTPUT_SIZE)
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], STARTING_CREDITS - IMAGE_CREDIT_COST)

    def test_completed_bot_generation_alert_has_style_telegram_id_and_both_photos(self):
        self._settings([])
        group = -100123456
        alerts = LoginAlerts(self.bot.database, self.telegram, group)
        self.bot.activity_alerts = alerts
        self._choose_style()
        self.assertIn("گروه خصوصی تیم بومیا", self.fake.calls[-1][1]["text"])
        self._upload(3)
        job = self._wait_for("delivered")
        self._upload(3)
        alerts.deliver_next()
        alerts.deliver_next()
        sent = [payload for method, payload in self.fake.calls if method == "sendMediaGroup" and payload["chat_id"] == group]
        self.assertEqual(len(sent), 1)
        for text in (self.style["title"], "شناسهٔ تلگرام: 7", job):
            self.assertIn(text, sent[0]["media"][0]["caption"])
        with Image.open(io.BytesIO(sent[0]["input_photo"].data)) as received:
            self.assertEqual(received.size, (36, 24))
        with Image.open(io.BytesIO(sent[0]["result_photo"].data)) as received:
            self.assertEqual(received.size, OUTPUT_SIZE)

    def test_before_after_demo_has_direct_trial_and_full_menu(self):
        self._settings([])
        sample = self.bot.images.save(image_upload(picture("JPEG"), "jpg"))
        with closing(self.bot._db()) as db, db:
            db.execute("INSERT INTO bot_menu_demo (id,category_id,image_file) VALUES (1,?,?)",
                       (self.style["id"], sample))
            db.execute("UPDATE bot_categories SET response_text='' WHERE id=?", (self.parent,))

        def tap(data):
            before = len(self.fake.calls)
            self.bot._reply(self.telegram, {"callback_query": {
                "id": data, "data": data, "from": {"id": 7},
                "message": {"chat": self.chat, "message_id": 2},
            }})
            return [(method, payload) for method, payload in self.fake.calls[before:]
                    if method in {"sendMessage", "sendPhoto"}]

        demo, = tap(DEMO_MENU_ACTION)
        self.assertEqual(demo[0], "sendPhoto")
        trial, all_styles = [row[0] for row in demo[1]["reply_markup"]["inline_keyboard"]]
        self.assertEqual(trial["callback_data"], DEMO_TRY_ACTION)
        self.assertEqual(all_styles["callback_data"], "menu:home")
        self.assertEqual(self.generator.calls, [])
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], STARTING_CREDITS)
        tap(DEMO_MENU_ACTION)
        self.assertEqual(self.bot.audience.demo_counts(self.bot_id), (1, 0, 0, 0))
        self.assertEqual(tap(all_styles["callback_data"])[0][1]["reply_markup"], self.bot.menu.keyboard())
        self.assertIn(CHOOSE_STYLE_TEXT, tap(f"category:{self.parent}")[0][1]["text"])

        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE bot_credit_entries SET change=4 WHERE bot_id=? AND reference='starter:7'",
                       (self.bot_id,))
        insufficient, = tap(trial["callback_data"])
        self.assertIn("موجودی تو: ۴ اعتبار", insufficient[1]["text"])
        topup = insufficient[1]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(topup, {"text": "درخواست اعتبار", "callback_data": "credits:topup"})
        with patch.object(self.telegram, "download_photo", wraps=self.telegram.download_photo) as download:
            self._upload(3)
            download.assert_not_called()
        self.assertEqual(self.bot.audience.demo_counts(self.bot_id), (1, 1, 0, 0))
        tap(topup["callback_data"])
        pending, = tap(trial["callback_data"])
        self.assertIn("در انتظار بررسیه", pending[1]["text"])
        self.assertNotIn("credits:topup", str(pending[1]["reply_markup"]))
        self.bot.audience.credits.grant(self.bot_id, 7, 1, "a" * 32, 1)

        prompt, = tap(trial["callback_data"])
        self.assertIn("اعتبار کافی داری", prompt[1]["text"])
        self.assertIn("یه عکس واضح از چهره‌ات بفرست", prompt[1]["text"])
        self.assertIn("۵ اعتبار", prompt[1]["text"])
        self.assertEqual(prompt[1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], DEMO_MENU_ACTION)
        with patch.object(self.service, "kick"):
            self._upload(4)
            self.assertEqual(self.bot.audience.demo_counts(self.bot_id), (1, 1, 1, 0))
        self.fake.fail = "sendPhoto"
        self.service.kick(self.bot_id)
        self._wait_for("failed")
        self.assertEqual(self.bot.audience.demo_counts(self.bot_id), (1, 1, 1, 0))
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], IMAGE_CREDIT_COST)
        self.fake.fail = None
        self._upload(5)
        job = self.service.get(self.bot_id, self._wait_for("delivered"))
        self.assertEqual(job["category_id"], self.style["id"])
        self.assertEqual([prompt for _, prompt in self.generator.calls], [self.prompt, self.prompt])
        self.assertEqual(self.bot.audience.demo_counts(self.bot_id), (1, 1, 1, 1))
        self.assertEqual(self.bot.audience.demo_counts(self.bot_id + 1), (0, 0, 0, 0))
        dashboard = self.admin.get("/admin/").get_data(as_text=True)
        self.assertIn("مسیر اولین عکس", dashboard)
        self.assertIn("نتیجه تحویل شد", dashboard)

    def test_shortcut_uses_the_target_prompt_and_returns_to_its_own_menu(self):
        self._settings([])
        popular = self.bot.menu.save(None, "پرطرفدارترین‌ها", "", "", 0, True, True)
        link = self.bot.menu.save(None, "عکس پروفایل", "📸", "", 1, True, True, parent_id=popular)
        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE bot_categories SET shortcut_target_id=? WHERE id=?", (self.style["id"], link))
        self.bot.menu.save_generation_prompt(self.style["id"], "Use the updated original.", self.prompt)

        self.bot._reply(self.telegram, {"callback_query": {
            "id": "shortcut", "data": f"category:{link}", "from": {"id": 7},
            "message": {"chat": self.chat, "message_id": 2},
        }})
        reply = next(payload for method, payload in reversed(self.fake.calls) if method == "sendMessage")
        self.assertIn("عکست رو همین‌جا بفرست", reply["text"])
        self.assertEqual(reply["reply_markup"]["inline_keyboard"][-1][0]["callback_data"], f"category:{popular}")
        self._upload(3)
        job = self.service.get(self.bot_id, self._wait_for("delivered"))
        self.assertEqual(job["category_id"], self.style["id"])
        self.assertEqual(self.generator.calls[0][1], "Use the updated original.")

        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE bot_categories SET enabled=0 WHERE id=?", (self.style["id"],))
        self.assertIsNone(self.bot.menu.category(link, active_only=True))
        self.assertEqual(len(self.bot.menu.keyboard(popular)["inline_keyboard"]), 1)

    def test_yalda_card_format_is_optional_and_bound_to_the_current_photo_prompt(self):
        self._settings([])
        yalda_id = self.bot.menu.save(None, YALDA_TITLE, "", "", 1, False, True,
                                      parent_id=self.parent, generation_prompt=self.prompt)
        with io.BytesIO() as raw:
            Image.new("RGB", OUTPUT_SIZE, "#111e29").save(raw, "PNG")
            self.generator.result = raw.getvalue()

        def tap(data, message_id):
            before = len(self.fake.calls)
            self.bot._reply(self.telegram, {"callback_query": {
                "id": f"choice-{message_id}", "data": data, "from": {"id": 7},
                "message": {"chat": self.chat, "message_id": message_id},
            }})
            return self.fake.calls[before:]

        def choose_yalda(message_id):
            reply, = [payload for method, payload in tap(f"category:{yalda_id}", message_id)
                      if method == "sendMessage"]
            portrait, card = reply["reply_markup"]["inline_keyboard"][0]
            self.assertTrue(portrait["text"].startswith("✓"))
            self.assertIn("کارت تبریک", card["text"])
            return portrait["callback_data"], card["callback_data"]

        _, old_card = choose_yalda(2)
        self._upload(3)
        portrait_id = self._wait_for("delivered")
        self.assertFalse(self.service.get(self.bot_id, portrait_id)["greeting_card"])
        self.assertEqual(self.generator.calls[0][1], self.prompt)

        new_portrait, new_card = choose_yalda(4)
        self.assertNotEqual(old_card, new_card)
        stale, = [payload for method, payload in tap(old_card, 2) if method == "answerCallbackQuery"]
        self.assertIn("دوباره", stale["text"])
        for data, index in ((new_card, 1), (new_portrait, 0), (new_card, 1)):
            edit, = [payload for method, payload in tap(data, 4) if method == "editMessageReplyMarkup"]
            self.assertTrue(edit["reply_markup"]["inline_keyboard"][0][index]["text"].startswith("✓"))

        self._upload(5)
        card_id = self._wait_for("delivered")
        self.assertTrue(self.service.get(self.bot_id, card_id)["greeting_card"])
        self.assertEqual(self.generator.calls[1][1], f"{self.prompt}\n\n{YALDA_CARD_DIRECTION}")
        portraits = [payload for method, payload in self.fake.calls if method == "sendPhoto"]
        self.assertEqual(len(portraits), 2)
        self.assertIn("کارت تبریکت", portraits[1]["caption"])
        with Image.open(io.BytesIO(portraits[0]["photo"].data)) as plain, \
             Image.open(io.BytesIO(portraits[1]["photo"].data)) as card:
            self.assertEqual(plain.size, card.size)
            self.assertEqual(plain.getpixel((512, 640)), card.getpixel((512, 640)))
            self.assertNotEqual(plain.getpixel((110, 110)), card.getpixel((110, 110)))
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"],
                         STARTING_CREDITS - 2 * IMAGE_CREDIT_COST)
        self.assertNotIn("editMessageReplyMarkup", [method for method, _ in tap(new_card, 4)])

    def test_yalda_custom_text_is_collected_before_photo_and_drawn_locally(self):
        self._settings([])
        yalda_id = self.bot.menu.save(None, YALDA_TITLE, "", "", 1, True, True,
                                      parent_id=self.parent, generation_prompt=self.prompt)

        def tap(data):
            before = len(self.fake.calls)
            self.bot._reply(self.telegram, {"callback_query": {
                "id": data, "data": data, "from": {"id": 7},
                "message": {"chat": self.chat, "message_id": 2},
            }})
            return self.fake.calls[before:]

        def send_text(message_id, value):
            before = len(self.fake.calls)
            self.bot._reply(self.telegram, {"message": {
                "chat": self.chat, "message_id": message_id, "text": value,
            }})
            replies = [payload["text"] for method, payload in self.fake.calls[before:] if method == "sendMessage"]
            return replies[0]

        menu, = [payload for method, payload in tap(f"category:{yalda_id}") if method == "sendMessage"]
        card_choice = menu["reply_markup"]["inline_keyboard"][0][1]["callback_data"]
        card_menu, = [payload for method, payload in tap(card_choice) if method == "editMessageReplyMarkup"]
        custom_choice = card_menu["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
        self.assertIn(CARD_TEXT_PROMPT, [payload["text"] for method, payload in tap(custom_choice)
                                         if method == "sendMessage"])
        self.assertEqual(self._upload(3), CARD_TEXT_PROMPT)
        self.assertIn("کوتاه‌تر", send_text(4, "ب" * (CARD_TEXT_LIMIT + 1)))
        self.assertEqual(self.service.list(self.bot_id), [])
        self.assertIn("ذخیره شد", send_text(5, "ساخت تصویر"))
        tap(custom_choice)  # Replace a draft before sending the photo.
        custom = "سارا و Ali، یلداتون مبارک <3"
        self.assertIn("ذخیره شد", send_text(6, f"  {custom}  "))
        self._upload(7)
        job_id = self._wait_for("delivered")
        self.assertEqual(self.generator.calls[0][1], f"{self.prompt}\n\n{YALDA_CARD_DIRECTION}")
        self.assertEqual(self.service.get(self.bot_id, job_id)["card_text"], custom)
        photo, = [payload["photo"] for method, payload in self.fake.calls if method == "sendPhoto"]
        with Image.open(io.BytesIO(photo.data)) as result:
            self.assertEqual(result.size, OUTPUT_SIZE)
        with io.BytesIO() as background:
            Image.new("RGB", OUTPUT_SIZE, "#201923").save(background, "PNG")
            # A new greeting changes the pixels rendered in the panel.
            plain, personalized = (Image.open(io.BytesIO(add_yalda_overlay(background.getvalue(), phrase)))
                                   for phrase in ("", custom))
            with plain, personalized:
                self.assertNotEqual(plain.crop((88, 174, 464, 284)).tobytes(),
                                    personalized.crop((88, 174, 464, 284)).tobytes())

    def test_expired_previews_are_inaccessible_and_pruned_while_idle(self):
        with closing(self.bot._db()) as db, db:
            db.execute("""INSERT INTO bot_image_requests
                (id,bot_id,chat_id,message_id,category_id,title,prompt,state,source_preview,result_preview,created_at)
                VALUES ('expired',?,7,3,?,?,'edit','delivered',?,?,?)""",
                (self.bot_id, self.style['id'], self.style['title'], picture('WEBP'), picture('WEBP'),
                 time.time() - REQUEST_TTL - 1))
        self.assertEqual(self.admin.get('/admin/image-requests/expired/preview/input').status_code, 404)
        self.assertEqual(self.admin.get('/admin/image-requests/expired/preview/output').status_code, 404)
        self.service.kick(self.bot_id)
        with closing(self.bot._db()) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM bot_image_requests WHERE id='expired'").fetchone())

    def test_delivered_photo_menu_can_start_another_request(self):
        self._settings([])
        self._choose_and_upload()
        first = self._wait_for('delivered')
        photo, = [payload for method, payload in self.fake.calls if method == 'sendPhoto']
        self.assertIn('برای ساخت عکس بعدی', photo['caption'])
        button, = photo['reply_markup']['inline_keyboard'][0]
        self.assertEqual(button, {"text": "🎨 یه سبک دیگه امتحان کن", "callback_data": "menu:home"})
        self.bot._reply(self.telegram, {'callback_query': {
            'id': 'after-result', 'data': button['callback_data'], 'from': {'id': self.chat['id']},
            'message': {'chat': self.chat, 'message_id': 5},
        }})
        reply = next(payload for method, payload in reversed(self.fake.calls) if method == "sendMessage")
        self.assertEqual(reply['reply_markup'], self.bot.menu.keyboard())
        self.assertEqual(self.bot.audience.demo_counts(self.bot_id), (0, 0, 0, 0))

        for category in self.bot.menu.path(self.style['id']):
            self.bot._reply(self.telegram, {'callback_query': {
                'id': str(category['id']), 'data': f"category:{category['id']}",
                'from': {'id': self.chat['id']}, 'message': {'chat': self.chat, 'message_id': 5},
            }})
        self.assertTrue(self.service.expects_photo(self.bot_id, self.chat['id']))
        self.assertIn('عکست رسید!', self._upload(6))
        self.assertNotEqual(self._wait_for('delivered'), first)
        self.assertEqual(len(self.generator.calls), 2)

    def test_fresh_upload_replaces_old_review_without_forwarding_old_photo(self):
        self._settings(['child_protection'])
        job_id = 'old-request'
        with closing(self.bot._db()) as db, db:
            db.execute("""INSERT INTO bot_image_requests
                (id,bot_id,chat_id,message_id,category_id,title,prompt,state,image,created_at)
                VALUES (?,?,7,2,?,?,'old prompt','input',?,?)""",
                (job_id, self.bot_id, self.style['id'], self.style['title'], picture('WEBP'), time.time()))
        route = f'/admin/image-requests/{job_id}/preview'
        self.assertEqual(self.admin.get(route).mimetype, 'image/webp')
        self.service.kick(self.bot_id)
        self.assertEqual(self.generator.calls, [])
        self._choose_and_upload()
        self._wait_for('delivered')
        self.assertEqual(self.service.get(self.bot_id, job_id)['state'], 'superseded')
        self.assertEqual(self.admin.get(route).status_code, 404)
        self.assertEqual(self._review(job_id, 'input').status_code, 409)
        self.assertEqual([prompt for _, prompt in self.generator.calls], [self.prompt])

    def test_existing_receipt_is_edited_for_stages_and_one_delay_notice(self):
        self._settings([])
        late = threading.Event()
        uploading = threading.Event()
        send = self.telegram.call
        generate = self.generator.generate

        def observe_status(method, **payload):
            if method == 'sendPhoto' and not uploading.wait(3):
                raise BotError('Missing delivery progress')
            result = send(method, **payload)
            text = payload.get('text', '')
            if method == 'sendMessage' and 'عکست رسید!' in text:
                return {'message_id': 77}
            if method == 'editMessageText':
                if 'بیشتر از دو دقیقه گذشته' in text:
                    late.set()
                if 'دارم می‌فرستمش' in text:
                    uploading.set()
            return result

        def wait_for_delay_notice(image, prompt):
            if not late.wait(3):
                raise BotError('Missing delayed generation progress')
            return generate(image, prompt)

        with (
            patch('image_requests.PROGRESS_SLOW_AFTER', .1),
            patch.object(self.bot, '_messaging_client', return_value=self.telegram),
            patch.object(self.telegram, 'call', side_effect=observe_status),
            patch.object(self.generator, 'generate', side_effect=wait_for_delay_notice),
        ):
            self._choose_and_upload()
            self._wait_for('delivered')

        edits = [payload for method, payload in self.fake.calls if method == 'editMessageText']
        self.assertEqual({(edit['chat_id'], edit['message_id']) for edit in edits}, {(self.chat['id'], 77)})
        self.assertTrue(edits[0]['text'].startswith('🎨 دارم تصویرت رو می‌سازم.'))
        self.assertEqual(sum('بیشتر از دو دقیقه گذشته' in edit['text'] for edit in edits), 1)
        self.assertIn('دارم می‌فرستمش', edits[-2]['text'])
        self.assertIn('نتیجه رو همین‌جا فرستادم.', edits[-1]['text'])

    def test_generation_continues_if_receipt_delivery_fails(self):
        self._settings([])
        call = self.telegram.call

        def refuse_receipt(method, **payload):
            if method == 'sendMessage' and 'عکست رسید!' in payload['text']:
                raise BotError('Telegram did not confirm the receipt')
            return call(method, **payload)

        with patch.object(self.telegram, 'call', side_effect=refuse_receipt):
            self._choose_and_upload()
            self._wait_for('delivered')
        self.assertFalse(any(method == 'editMessageText' for method, _ in self.fake.calls))

    def test_typing_is_refreshed_while_codex_is_working(self):
        self._settings([])
        generating = threading.Event()
        refreshed = threading.Event()
        send = self.telegram.call
        generate = self.generator.generate

        def send_with_status(method, **payload):
            result = send(method, **payload)
            if method == 'sendChatAction' and payload['action'] == 'typing' and generating.is_set():
                refreshed.set()
            return result

        def wait_for_typing(image, prompt):
            generating.set()
            if not refreshed.wait(3):
                raise BotError('Telegram typing status did not refresh')
            return generate(image, prompt)

        with (
            patch('bot_common.CHAT_ACTION_INTERVAL', .05),
            patch.object(self.bot, '_messaging_client', return_value=self.telegram),
            patch.object(self.telegram, 'call', side_effect=send_with_status),
            patch.object(self.generator, 'generate', side_effect=wait_for_typing),
        ):
            self._choose_and_upload()
            self._wait_for('delivered')
        self.assertTrue(refreshed.is_set())

    def test_automatic_generation_and_invalid_output_keeps_credit(self):
        self._settings([])
        self.generator.result = b"not a valid PNG"
        self.assertIn("توی صف ساخت", self._choose_and_upload())
        self._wait_for("failed")
        self.assertEqual(self.generator.calls[0][1], self.prompt)
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], STARTING_CREDITS)
        self.generator.result = picture("PNG")
        self.fake.fail = 'sendChatAction'
        call = self.telegram.call
        with (
            patch.object(self.bot, "_messaging_client", return_value=self.telegram),
            patch.object(self.telegram, "call") as sender,
        ):
            sender.side_effect = lambda name, **args: {"message_id": 123} if name == "sendPhoto" else call(name, **args)
            self._choose_and_upload(message_id=4)
            self._wait_for("delivered")
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], STARTING_CREDITS - IMAGE_CREDIT_COST)

    def test_confirmed_telegram_rejection_restores_credits(self):
        self._settings([])
        call = self.telegram.call

        def refuse_photo(method, **payload):
            if method == 'sendPhoto':
                raise BotError('Telegram rejected the photo', 400)
            return call(method, **payload)

        with (
            patch.object(self.bot, '_messaging_client', return_value=self.telegram),
            patch.object(self.telegram, 'call', side_effect=refuse_photo),
        ):
            self._choose_and_upload()
            self._wait_for('failed')
        credits = self.bot.audience.credits.history(self.bot_id, 7)
        self.assertTrue(credits[0]['generation_refund'])
        self.assertEqual(credits[0]['change'], IMAGE_CREDIT_COST)
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)['credit_balance'], STARTING_CREDITS)

    def test_lost_photo_confirmation_does_not_send_warning_or_retry(self):
        self._settings([])
        call = self.telegram.call

        def lose_confirmation(method, **payload):
            result = call(method, **payload)
            if method == 'sendPhoto':
                raise BotError('Telegram accepted the photo but its response timed out')
            return result

        with patch.object(self.service, 'kick'):
            self._choose_and_upload()
        messages_before_delivery = sum(method == 'sendMessage' for method, _ in self.fake.calls)
        with (
            patch.object(self.bot, '_messaging_client', return_value=self.telegram),
            patch.object(self.telegram, 'call', side_effect=lose_confirmation),
        ):
            self.service._work(self.bot_id, WorkerLock(self.service.generation_lock))
            self.service._progress(self.bot_id, WorkerLock(self.service.progress_lock))

        job_id = self._wait_for('delivery_unknown')
        job = self.service.get(self.bot_id, job_id)
        self.assertIn('timed out', job['error'])
        self.assertIsNone(self._upload(3))
        self.assertEqual(sum(method == 'sendPhoto' for method, _ in self.fake.calls), 1)
        self.assertEqual(sum(method == 'sendMessage' for method, _ in self.fake.calls), messages_before_delivery)
        self.assertEqual(self.fake.calls[-1][0], 'editMessageText')
        self.assertIn('کمی صبر کن', self.fake.calls[-1][1]['text'])
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)['credit_balance'], STARTING_CREDITS - IMAGE_CREDIT_COST)
