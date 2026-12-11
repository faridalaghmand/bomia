import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from category_images import PhotoUpload
from main import create_app
from telegram_bot import BotError, BotService, TelegramClient, WorkerLock

TOKEN = "123456789:" + "A" * 35  # Deliberately fake; no test makes network requests.
SECOND_TOKEN = "987654321:" + "B" * 35


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.webhook = ""
        self.fail = None
        self.poll_error = None
        self.updates = []
        self._lock = threading.Lock()

    def factory(self, token):
        fake = self

        class Client:
            def call(self, method, **payload):
                with fake._lock:
                    fake.calls.append((method, payload))
                if fake.fail == method:
                    raise BotError("توکن معتبر نیست.", 401)
                if method == "getMe":
                    return {"id": int(token.split(":")[0]), "is_bot": True, "username": "test_bot"}
                if method in {"setMyName", "setMyDescription", "sendChatAction"}:
                    return True
                if method == "getWebhookInfo":
                    return {"url": fake.webhook}
                if method == "getUpdates":
                    time.sleep(.02)
                    if fake.poll_error:
                        raise fake.poll_error
                    with fake._lock:
                        updates, fake.updates = fake.updates, []
                    return updates
                if method in {"sendMessage", "sendPhoto"}:
                    return {"message_id": 1}
                if method == "sendMediaGroup":
                    return [{"message_id": index} for index, _ in enumerate(payload["media"], 1)]
                if method in {"editMessageText", "editMessageReplyMarkup"}:
                    return {"message_id":payload["message_id"]}
                if method == "answerCallbackQuery":
                    return True
                raise AssertionError(method)

        return Client()


class TelegramClientUploadTests(unittest.TestCase):
    def test_album_encodes_both_files_and_the_media_references(self):
        input_media = [{"type": "photo", "media": "attach://input_photo"},
                       {"type": "photo", "media": "attach://result_photo"}]
        response = b'{"ok":true,"result":[{"message_id":1},{"message_id":2}]}'
        with patch("telegram_bot.urlopen", return_value=io.BytesIO(response)) as opened:
            result = TelegramClient(TOKEN).call("sendMediaGroup", chat_id=-100123456, media=input_media,
                                               input_photo=PhotoUpload(b"input"), result_photo=PhotoUpload(b"result"),
                                               protect_content=True)
        self.assertEqual(len(result), 2)
        req = opened.call_args.args[0]
        self.assertTrue(req.full_url.endswith("/sendMediaGroup"))
        mime = f'Content-Type: {req.get_header("Content-type")}\r\n\r\n'.encode() + req.data
        parts = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                 for part in BytesParser(policy=policy.default).parsebytes(mime).iter_parts()}
        self.assertEqual(parts["input_photo"], b"input")
        self.assertEqual(parts["result_photo"], b"result")
        self.assertEqual(json.loads(parts["media"]), input_media)
        self.assertEqual(parts["protect_content"], b"true")


class BotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fake = FakeTelegram()
        self.database = str(Path(self.temp.name) / "test.sqlite3")
        self.app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "BOT_ENVIRONMENT": "website", "DATABASE": self.database,
                               "SECRET_KEY": "tests", "TELEGRAM_CLIENT_FACTORY": self.fake.factory})
        self.service = self.app.extensions["telegram_bot"]
        self.client = self.app.test_client()

    def tearDown(self):
        self.service.shutdown()
        self.temp.cleanup()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.01)
        self.fail("Worker did not reach expected state")

    def authenticate(self):
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
            session["csrf_token"] = "test-csrf"

    def save(self):
        self.service.save(TOKEN, "بومیا")

    def test_bot_routes_require_authentication_and_csrf(self):
        self.assertEqual(self.client.get("/admin/bot").status_code, 302)
        self.assertEqual(self.client.get("/admin/bot/status").status_code, 302)
        self.assertEqual(self.client.get("/admin/bot/welcome").status_code, 302)
        for action in ("settings", "start", "stop", "messages", "welcome"):
            self.assertEqual(self.client.post(f"/admin/bot/{action}").status_code, 400)
        self.authenticate()
        for action in ("settings", "start", "stop", "messages", "welcome"):
            self.assertEqual(self.client.post(f"/admin/bot/{action}").status_code, 400)

    def test_save_encrypts_token_and_changes_telegram_name(self):
        self.save()
        with closing(sqlite3.connect(self.database)) as db:
            encrypted = db.execute("SELECT token_ciphertext FROM bot_settings").fetchone()[0]
        self.assertNotIn(TOKEN, encrypted)
        self.assertEqual(self.service._token(self.service._settings()), TOKEN)
        self.assertIn(("setMyName", {"name": "بومیا"}), self.fake.calls)
        self.assertEqual(self.service.status()["state"], "stopped")

    def test_blank_token_preserves_existing_token_and_renames(self):
        self.save()
        self.service.save("", "نام جدید")
        self.assertEqual(self.service._token(self.service._settings()), TOKEN)
        self.assertEqual(self.service.status()["name"], "نام جدید")

    def test_invalid_save_preserves_previous_settings(self):
        self.save()
        self.fake.fail = "setMyName"
        with self.assertRaises(BotError):
            self.service.save(SECOND_TOKEN, "نام جدید")
        self.assertEqual(self.service._token(self.service._settings()), TOKEN)
        self.assertEqual(self.service.status()["name"], "بومیا")

    def test_invalid_fields_make_no_requests(self):
        for token, name in (("bad-token", "نام"), (TOKEN, ""), (TOKEN, "x" * 65)):
            with self.assertRaises(BotError):
                self.service.save(token, name)
        self.assertEqual(self.fake.calls, [])

    def test_token_not_exposed_in_page_or_json(self):
        self.save()
        self.authenticate()
        self.assertEqual(self.client.get("/admin/bot").status_code, 200)
        for path in ("/admin/bot", "/admin/bot/status", "/admin", "/mini-app"):
            response = self.client.get(path)
            self.assertNotIn(TOKEN, response.get_data(as_text=True))
            self.assertNotIn("token_ciphertext", response.get_data(as_text=True))

    def test_start_stop_and_no_duplicate_worker(self):
        self.save()
        self.service.start()
        self.wait_for(lambda: self.service.status()["state"] == "running")
        self.assertIsNotNone(self.service.status()["last_success"])
        other = BotService(self.database, self.fake.factory)
        with self.assertRaises(BotError):
            other.start()
        with self.assertRaises(BotError):
            self.service.save("", "تغییر هنگام اجرا")
        other.stop()
        self.service._thread.join(timeout=3)
        self.assertFalse(self.service._thread.is_alive())
        self.assertEqual(self.service.status()["state"], "stopped")
        self.service.start()
        self.wait_for(lambda: self.service.status()["state"] == "running")

    def test_cannot_start_without_token(self):
        with self.assertRaises(BotError):
            self.service.start()
        self.assertEqual(self.service.status()["state"], "unconfigured")
        with WorkerLock(self.service.lock_path):
            pass  # Failed start released its lock.

    def test_webhook_is_reported_without_deleting_it(self):
        self.save()
        self.fake.webhook = "https://example.com/webhook"
        with self.assertRaisesRegex(BotError, "وب‌هوک"):
            self.service.start()
        self.assertFalse(any(method == "deleteWebhook" for method, _ in self.fake.calls))

    def test_polling_conflict_stops_with_safe_error(self):
        self.save()
        self.fake.poll_error = BotError("ربات در برنامه دیگری فعال است.", 409)
        self.service.start()
        self.service._thread.join(timeout=3)
        self.assertEqual(self.service.status()["state"], "error")
        self.assertFalse(self.service.status()["active"])

    def test_network_error_reconnects_and_can_be_stopped(self):
        self.save()
        self.fake.poll_error = BotError("ارتباط برقرار نشد.")
        self.service.start()
        self.wait_for(lambda: self.service.status()["state"] == "reconnecting")
        self.service.stop()
        self.service._thread.join(timeout=3)
        self.assertEqual(self.service.status()["state"], "stopped")

    def test_start_reply_and_update_offset_persist(self):
        self.save()
        self.fake.updates = [{"update_id": 25, "message": {"text": "/start", "chat": {"id": 7, "type": "private"}}}]
        self.service.start()
        self.wait_for(lambda: self.service._settings()["update_offset"] == 26)
        self.service.shutdown()
        replies = [payload for method, payload in self.fake.calls if method == "sendMessage"]
        self.assertEqual(len(replies), 1)
        self.assertIn("بومیا", replies[0]["text"])
        self.assertEqual(replies[0]["reply_markup"],self.service.menu.welcome_keyboard())
        restarted = BotService(self.database, self.fake.factory)
        self.assertEqual(restarted._settings()["update_offset"], 26)
        self.assertEqual(restarted.status()["state"], "stopped")

    def test_different_bot_resets_update_offset(self):
        self.save()
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE bot_settings SET update_offset = 1234")
            db.commit()
        self.service.save("", "همان ربات")
        self.assertEqual(self.service._settings()["update_offset"], 1234)
        self.service.save(SECOND_TOKEN, "ربات دیگر")
        self.assertEqual(self.service._settings()["update_offset"], 0)

    def test_stale_runtime_after_process_exit_is_not_shown_as_running(self):
        self.save()
        self.service._runtime(state="running", should_run=1)
        self.assertEqual(self.service.status()["state"], "stopped")

    def test_save_route_and_failed_start_feedback(self):
        self.authenticate()
        result = self.client.post("/admin/bot/settings", data={"csrf_token": "test-csrf", "token": TOKEN, "name": "نام تست"}, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        self.assertTrue(self.service.status()["configured"])
        self.fake.fail = "getMe"
        result = self.client.post("/admin/bot/start", data={"csrf_token": "test-csrf"}, follow_redirects=True)
        self.assertIn("توکن معتبر نیست.", result.get_data(as_text=True))
        self.assertNotIn(TOKEN, result.get_data(as_text=True))

    def test_description_is_sent_to_telegram_and_text_is_persisted(self):
        self.save()
        self.assertTrue(self.service.save_messages("🎨 معرفی\n\nقبل از شروع", "سلام 👋\nخوش آمدید"))
        self.assertIn(("setMyDescription", {"description": "🎨 معرفی\n\nقبل از شروع"}), self.fake.calls)
        restarted = BotService(self.database, self.fake.factory)
        self.assertEqual(restarted.messages()["welcome_message"], "سلام 👋\nخوش آمدید")
        self.assertEqual(restarted.messages()["description"], "🎨 معرفی\n\nقبل از شروع")

    def test_drafts_without_token_are_applied_when_token_is_saved(self):
        self.assertFalse(self.service.save_messages("معرفی ربات", "سلام"))
        self.assertEqual(self.fake.calls, [])
        self.save()
        self.assertIn(("setMyDescription", {"description": "معرفی ربات"}), self.fake.calls)

    def test_message_limits_and_empty_description(self):
        self.save()
        for description, welcome in (("x" * 513, "سلام"), ("", ""), ("", "x" * 4097)):
            with self.assertRaises(BotError):
                self.service.save_messages(description, welcome)
        self.service.save_messages("", "پیام شروع")
        self.assertIn(("setMyDescription", {"description": ""}), self.fake.calls)

    def test_message_api_failure_preserves_saved_messages_and_editor_text(self):
        self.save()
        self.service.save_messages("متن قدیمی", "سلام قدیمی")
        self.fake.fail = "setMyDescription"
        self.authenticate()
        response = self.client.post("/admin/bot/messages", data={"csrf_token": "test-csrf",
            "description": "متن جدید", "welcome_message": "سلام جدید <script>alert(1)</script>"})
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn("متن جدید", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertEqual(self.service.messages()["description"], "متن قدیمی")
        self.assertEqual(self.service.messages()["welcome_message"], "سلام قدیمی")

    def test_maximum_emoji_message_is_accepted_by_http_form(self):
        self.authenticate()
        response = self.client.post("/admin/bot/messages", data={"csrf_token": "test-csrf",
            "description": "🎨" * 512, "welcome_message": "👋" * 4096})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.service.messages()["welcome_message"], "👋" * 4096)

    def test_running_bot_uses_edited_welcome_without_restart(self):
        self.save()
        self.service.save_messages("معرفی", "سلام اول")
        self.fake.updates = [{"update_id": 1, "message": {"text": "/start", "chat": {"id": 7, "type": "private"}}}]
        self.service.start()
        self.wait_for(lambda: self.service._settings()["update_offset"] == 2)
        thread = self.service._thread
        self.authenticate()
        result=self.client.post("/admin/bot/welcome",data={"csrf_token":"test-csrf",
            "welcome_message":"سلام دوم 👋\nمتن <b>ساده</b>"})
        self.assertEqual(result.status_code,302)
        self.assertEqual(self.service.messages()["description"],"معرفی")
        with self.fake._lock:
            self.fake.updates = [{"update_id": 2, "message": {"text": "/start", "chat": {"id": 7, "type": "private"}}}]
        self.wait_for(lambda: self.service._settings()["update_offset"] == 3)
        self.assertIs(self.service._thread, thread)
        replies = [payload for method, payload in self.fake.calls if method == "sendMessage" and payload.get("reply_markup")==self.service.menu.welcome_keyboard()]
        self.assertEqual(replies[-1]["text"], "سلام دوم 👋\nمتن <b>ساده</b>")
        self.assertNotIn("parse_mode", replies[-1])

    def test_welcome_page_saves_locally_and_preserves_botfather_description(self):
        self.save()
        self.service.save_messages("معرفی فعلی","سلام قبلی")
        self.authenticate()
        self.fake.calls.clear()
        text="سلام تازه 👋\r\nمتن <script>ساده</script>"
        result=self.client.post("/admin/bot/welcome",data={"csrf_token":"test-csrf",
            "welcome_message":text,"description":"نباید تغییر کند"})
        self.assertEqual(result.status_code,302)
        self.assertTrue(result.location.endswith("/admin/bot/welcome"))
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.service.messages()["description"],"معرفی فعلی")
        restarted=BotService(self.database,self.fake.factory)
        self.assertEqual(restarted.messages()["welcome_message"],text.replace("\r\n","\n"))
        html=self.client.get(result.location).get_data(as_text=True)
        self.assertIn("ذخیره پیام خوش‌آمدگویی",html)
        self.assertIn("&lt;script&gt;ساده&lt;/script&gt;",html)
        self.assertNotIn('name="description"',html)

    def test_invalid_welcome_keeps_saved_message_and_submitted_editor_text(self):
        self.service.save_welcome("سلام قبلی")
        self.authenticate()
        for text in ("", "x"*4097):
            result=self.client.post("/admin/bot/welcome",data={"csrf_token":"test-csrf","welcome_message":text})
            self.assertEqual(result.status_code,400)
            self.assertIn(text,result.get_data(as_text=True))
            self.assertEqual(self.service.messages()["welcome_message"],"سلام قبلی")

    def test_existing_bot_table_migrates_without_losing_settings(self):
        database = str(Path(self.temp.name) / "legacy.sqlite3")
        with closing(sqlite3.connect(database)) as db:
            db.execute("""CREATE TABLE bot_settings (id INTEGER PRIMARY KEY,
                token_ciphertext TEXT, display_name TEXT, username TEXT,
                bot_id INTEGER, update_offset INTEGER)""")
            db.execute("INSERT INTO bot_settings VALUES (1, 'encrypted-old-token', 'نام قبلی', 'old_bot', 7, 42)")
            db.commit()
        migrated = BotService(database, self.fake.factory)
        migrated = BotService(database, self.fake.factory)  # Repeated startup is safe.
        settings = migrated._settings()
        self.assertEqual(settings["token_ciphertext"], "encrypted-old-token")
        self.assertEqual(settings["update_offset"], 42)
        self.assertEqual(settings["display_name"], "نام قبلی")
        self.assertEqual(migrated.messages()["description"], "")

    def test_unauthenticated_message_save_cannot_change_settings(self):
        with self.client.session_transaction() as session:
            session["csrf_token"] = "test-csrf"
        response = self.client.post("/admin/bot/messages", data={"csrf_token": "test-csrf",
            "description": "تغییر غیرمجاز", "welcome_message": "تغییر"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/admin/login"))
        self.assertEqual(self.service.messages()["description"], "")


class TelegramClientTests(unittest.TestCase):
    def test_photo_upload_timeout_is_applied_without_sending_it_to_telegram(self):
        def slow_response(request, *, timeout):
            self.assertEqual(timeout, 60)
            self.assertNotIn(b'request_timeout', request.data)
            return io.BytesIO(b'{"ok":true,"result":{"message_id":7}}')

        with patch('telegram_bot.urlopen', side_effect=slow_response):
            result = TelegramClient(TOKEN).call('sendPhoto', chat_id=7, photo=PhotoUpload(b'photo'),
                                                request_timeout=60)
        self.assertEqual(result['message_id'], 7)

    def test_transport_exception_does_not_leak_token(self):
        with patch("telegram_bot.urlopen", side_effect=URLError(f"URL contains {TOKEN}")):
            with self.assertRaises(BotError) as caught:
                TelegramClient(TOKEN).call("getMe")
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_telegram_error_is_sanitized(self):
        body = json.dumps({"ok": False, "error_code": 401, "description": TOKEN}).encode()
        error = HTTPError(f"https://api.telegram.org/bot{TOKEN}/getMe", 401, "Unauthorized", {}, io.BytesIO(body))
        with patch("telegram_bot.urlopen", side_effect=error):
            with self.assertRaises(BotError) as caught:
                TelegramClient(TOKEN).call("getMe")
        self.assertEqual(caught.exception.code, 401)
        self.assertNotIn(TOKEN, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
