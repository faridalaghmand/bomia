"""Environment routing and legacy bot isolation, with no Telegram network calls."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from main import create_app
from telegram_bot import BotError, BotService
from test_bot import FakeTelegram, TOKEN, SECOND_TOKEN


class BotProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "test.sqlite3"
        self.fake = FakeTelegram()
        self.apps = []

    def tearDown(self):
        for app in self.apps:
            for bot in app.extensions["bot_profiles"].values():
                bot.shutdown()
        self.temp.cleanup()

    def app(self, environment="local"):
        app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "SECRET_KEY": "tests", "DATABASE": str(self.database),
                          "BOT_ENVIRONMENT": environment, "TELEGRAM_CLIENT_FACTORY": self.fake.factory})
        self.apps.append(app)
        return app

    def client(self, app):
        client = app.test_client()
        with client.session_transaction() as session:
            session["admin_id"] = 1
            session["csrf_token"] = "csrf"
        return client

    def test_local_is_default_and_only_its_worker_and_queue_are_resumed(self):
        with patch.dict("os.environ", {}, clear=True):
            app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "SECRET_KEY": "tests", "DATABASE": str(self.database),
                              "TELEGRAM_CLIENT_FACTORY": self.fake.factory})
        self.apps.append(app)
        profiles = app.extensions["bot_profiles"]
        self.assertIs(app.extensions["telegram_bot"], profiles["local"])
        app.config["TESTING"] = False
        with patch.object(profiles["local"], "resume_enabled") as local_resume, \
             patch.object(profiles["website"], "resume_enabled") as website_resume, \
             patch.object(profiles["local"].messenger, "start") as local_queue, \
             patch.object(profiles["website"].messenger, "start") as website_queue:
            self.assertEqual(app.test_client().get("/").status_code, 200)
            local_resume.assert_called_once()
            local_queue.assert_called_once()
            website_resume.assert_not_called()
            website_queue.assert_not_called()

    def test_legacy_website_token_and_enabled_state_are_preserved_but_not_run_locally(self):
        legacy = BotService(self.database, self.fake.factory)
        legacy.save(TOKEN, "Website")
        legacy.save_messages("معرفی سایت", "سلام اختصاصی")
        legacy.menu.save_intro("فهرست سفارشی")
        legacy._runtime(enabled=1)
        app = self.app()
        profiles = app.extensions["bot_profiles"]
        self.assertEqual(profiles["website"]._token(profiles["website"]._settings()), TOKEN)
        self.assertTrue(profiles["website"].status()["enabled"])
        self.assertFalse(profiles["local"].status()["configured"])
        self.assertEqual(profiles["local"].messages()["welcome_message"], "سلام اختصاصی")
        self.assertEqual(profiles["local"].menu.intro(), "فهرست سفارشی")
        self.fake.calls.clear()
        profiles["website"].resume_enabled()
        with self.assertRaises(BotError):
            profiles["website"].start()
        with self.assertRaises(BotError):
            profiles["website"]._messaging_client(123456789)
        self.assertEqual(self.fake.calls, [])

    def test_profile_tokens_users_and_category_changes_stay_separate_after_restart(self):
        app = self.app()
        local, website = (app.extensions["bot_profiles"][x] for x in ("local", "website"))
        local.save(SECOND_TOKEN, "Test")
        website.save(TOKEN, "Website")
        website.menu.save_intro("Website menu")
        local.menu.save_intro("Local menu")
        local.audience.record(987654321, {"chat": {"id": 7, "type": "private"},
                             "from": {"id": 7, "first_name": "Test"}, "text": "/start", "date": time.time()}, starting=True)
        self.assertEqual(website.audience.stats(123456789)["total"], 0)
        self.assertNotEqual(local.key_path, website.key_path)
        self.assertNotEqual(local.lock_path, website.lock_path)
        self.assertNotEqual(local.messenger.lock_path, website.messenger.lock_path)
        restarted = self.app("website")
        self.assertIs(restarted.extensions["telegram_bot"], restarted.extensions["bot_profiles"]["website"])
        self.assertEqual(restarted.extensions["bot_profiles"]["local"].menu.intro(), "Local menu")
        self.assertEqual(restarted.extensions["telegram_bot"].menu.intro(), "Website menu")
        self.assertEqual(restarted.extensions["bot_profiles"]["local"]._token(local._settings()), SECOND_TOKEN)

    def test_same_bot_cannot_be_saved_to_both_slots_even_with_rotated_token(self):
        app = self.app()
        profiles = app.extensions["bot_profiles"]
        profiles["website"].save(TOKEN, "Website")
        self.fake.calls.clear()
        rotated = TOKEN.split(":")[0] + ":" + "Z" * 35
        with self.assertRaisesRegex(BotError, "دو ربات متفاوت"):
            profiles["local"].save(rotated, "Test")
        self.assertEqual([method for method, _ in self.fake.calls], ["getMe"])
        self.assertFalse(profiles["local"].status()["configured"])

    def test_admin_can_save_both_profiles_but_cannot_run_or_stop_the_other_environment(self):
        app = self.app()
        client = self.client(app)
        for profile, token in (("local", SECOND_TOKEN), ("website", TOKEN)):
            response = client.post("/admin/bot/settings", data={"csrf_token": "csrf", "profile": profile,
                                   "token": token, "name": profile})
            self.assertEqual(response.status_code, 302)
        for action in ("start", "stop"):
            self.assertEqual(client.post("/admin/bot/" + action, data={"csrf_token": "csrf", "profile": "website"}).status_code, 400)
        page = client.get("/admin/bot").get_data(as_text=True)
        self.assertIn('name="profile" value="local"', page)
        self.assertIn('name="profile" value="website"', page)
        self.assertNotIn(TOKEN, page)
        self.assertNotIn(SECOND_TOKEN, page)
        self.assertEqual(client.post("/admin/bot/settings", data={"csrf_token": "csrf", "profile": "invalid"}).status_code, 400)
        self.assertEqual(client.post("/admin/bot/settings", data={"profile": "website"}).status_code, 400)

    def test_only_the_active_bot_can_poll(self):
        for environment in ("local", "website"):
            with self.subTest(environment=environment):
                app = self.app(environment)
                active = app.extensions["telegram_bot"]
                active.save(SECOND_TOKEN if environment == "local" else TOKEN, environment)
                active.start()
                self.assertIsNotNone(active._thread)
                other = app.extensions["bot_profiles"]["website" if environment == "local" else "local"]
                with self.assertRaises(BotError):
                    other.start()
                active.stop()
                active._thread.join(timeout=3)
                self.assertFalse(active._thread.is_alive())

    def test_unconfigured_local_pages_never_send_visitors_to_website_bot(self):
        app = self.app()
        for path in ('/', '/شروع', '/تماس-با-ما'):
            self.assertNotIn("t.me/BomiaAIBot", app.test_client().get(path).get_data(as_text=True))
        local = app.extensions["telegram_bot"]
        local.save(SECOND_TOKEN, "Test")
        start = app.test_client().get('/شروع').get_data(as_text=True)
        self.assertIn('https://t.me/test_bot', start)
        self.assertNotIn('https://t.me/test_bot?start=', start)

    def test_invalid_environment_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "local or website"):
            self.app("unknown")
