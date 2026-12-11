import io
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from bot_worker import run, tick
from image_requests import ImageRequests
from main import create_app
from login_alerts import LOGIN_ALERTS_CONFIG, LoginAlerts
from telegram_bot import BotService
from tests.test_bot import FakeTelegram, TOKEN


class ExternalWorkerTests(unittest.TestCase):
    def test_website_generation_runs_in_cron_worker_and_is_visible_in_passenger(self):
        def image_bytes(fmt):
            with io.BytesIO() as buffer:
                Image.new('RGB', (60, 80), 'blue').save(buffer, fmt)
                return buffer.getvalue()

        class FakeGenerator:
            def executable(self):
                return 'test-codex'

            def generate(self, image, style):
                return image_bytes('PNG')

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for module in Path(__file__).resolve().parents[1].glob('*.py'):
                shutil.copyfile(module, root / module.name)
            instance = root / 'instance'
            instance.mkdir()
            (instance / 'website-generation.enabled').touch()
            database = instance / 'bomia.sqlite3'
            fake = FakeTelegram()
            generator = FakeGenerator()

            def telegram(token):
                client = fake.factory(token)
                client.download_photo = lambda *_: (image_bytes('JPEG'), 'jpg')
                return client

            app = create_app({'TESTING': True, 'ADMIN_BOOTSTRAP_PASSWORD': 'test-password',
                              'BOT_ENVIRONMENT': 'website', 'EXTERNAL_BOT_WORKER': True,
                              'SECRET_KEY': 'tests', 'DATABASE': str(database), 'IMAGE_GENERATOR': generator,
                              'TELEGRAM_CLIENT_FACTORY': telegram})
            web = app.extensions['telegram_bot']
            web.save(TOKEN, 'Test')
            web.start()
            safety = app.extensions['image_safety']
            self.assertTrue(safety.save([], safety.settings()['revision']))
            parent = web.menu.categories(parent_id=web.menu.categories()[0]['id'])[0]
            style = web.menu.save(None, 'Test style', '', '', 0, False, True, parent_id=parent['id'],
                                  generation_prompt='Edit this photo')
            with app.test_client() as admin:
                with admin.session_transaction() as session:
                    session.update(admin_id=1, csrf_token='test-csrf')
                response = admin.post('/admin/prompt-test', data={
                    'csrf_token': 'test-csrf', 'action': 'generate', 'prompt': 'Preview only',
                    'image': (io.BytesIO(image_bytes('PNG')), 'test.png'),
                })
                self.assertEqual(response.status_code, 303)
                self.assertEqual(web.image_requests.prompt_tests.latest(1)['state'], 'queued')
            bot_id = web._settings()['bot_id']
            chat = {'type': 'private', 'id': 123}
            fake.updates.extend([
                {'update_id': 1, 'message': {'message_id': 1, 'chat': chat, 'text': '/start'}},
                {'update_id': 2, 'callback_query': {'id': 'choose', 'from': {'id': 123},
                    'message': {'message_id': 2, 'chat': chat}, 'data': f'category:{style}'}},
                {'update_id': 3, 'message': {'message_id': 3, 'chat': chat, 'photo': [{'file_id': 'test'}]}},
            ])
            log_group = -100987654
            (instance / LOGIN_ALERTS_CONFIG).write_text(
                json.dumps({"bot_token": "54321:" + "b" * 32, "chat_id": log_group}), encoding="utf-8"
            )
            LoginAlerts.from_file(database, telegram).enqueue("sms")
            stop = threading.Event()
            with (patch('bot_worker.TelegramClient', telegram),
                  patch('bot_worker.ImageRequests', side_effect=lambda bot, safe: ImageRequests(bot, safe, generator))):
                worker = threading.Thread(target=run, args=(root, stop))
                worker.start()
                try:
                    self.wait_for(lambda: any(job['state'] == 'delivered' for job in web.image_requests.list(bot_id)))
                    self.wait_for(lambda: web.image_requests.prompt_tests.latest(1)['state'] == 'ready')
                    self.wait_for(lambda: any(m == "sendMessage" and args.get("chat_id") == log_group
                                              for m, args in fake.calls))
                    self.assertIsNone(web._thread)
                    privacy = app.test_client().get('/حریم-خصوصی').get_data(as_text=True)
                    self.assertIn('برای پردازش به سرویس OpenAI فرستاده می‌شود', privacy)
                    self.assertNotRegex(privacy, r'(?i)codex|کدکس')
                    with app.test_client() as admin:
                        with admin.session_transaction() as session:
                            session['admin_id'] = 1
                        self.assertEqual(admin.get('/admin/image-requests').status_code, 200)
                finally:
                    stop.set()
                    worker.join(timeout=5)
                    web.shutdown()

    def test_web_start_worker_receives_rejoin_and_honors_stop_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeTelegram()
            database = Path(directory) / "bot.sqlite3"
            web = BotService(database, fake.factory, background_allowed=False)
            worker = BotService(database, fake.factory)
            try:
                web.save(TOKEN, "Test")
                web.start()
                web.resume_enabled()
                self.assertIsNone(web._thread)
                self.assertTrue(web._runtime()["enabled"])
                self.assertFalse(any(method == "getUpdates" for method, _ in fake.calls))
                tick(worker)
                self.wait_for(lambda: worker._runtime()["state"] == "running")
                bot_id = int(TOKEN.split(":")[0])
                def start(message_id):
                    fake.updates.append({"update_id": message_id, "message": {
                        "message_id": message_id, "date": int(time.time()), "text": "/start",
                        "chat": {"id": 123, "type": "private"},
                        "from": {"id": 123, "first_name": "Tester"}}})
                start(1)
                self.wait_for(lambda: len([m for m, _ in fake.calls if m == "sendMessage"]) == 1)
                plan = web.audience.deletion_preview(bot_id, 123)
                web.audience.delete_users(bot_id, plan["fingerprint"], 123)
                start(2)
                self.wait_for(lambda: len([m for m, _ in fake.calls if m == "sendMessage"]) == 2)
                web.stop()
                self.wait_for(lambda: not worker._thread.is_alive())
                tick(worker)
                web.start()
                tick(worker)
                self.wait_for(lambda: worker._runtime()["state"] == "running")
                self.assertIsNone(web._thread)
            finally:
                worker.shutdown()
                web.shutdown()

    def test_web_outbox_is_processed_only_by_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeTelegram()
            database = Path(directory) / "bot.sqlite3"
            web = BotService(database, fake.factory, background_allowed=False)
            worker = BotService(database, fake.factory)
            try:
                web.save(TOKEN, "Test")
                bot_id = int(TOKEN.split(":")[0])
                web.audience.record(bot_id, {"message_id": 1, "date": int(time.time()),
                    "chat": {"id": 123, "type": "private"}, "from": {"id": 123}}, starting=True)
                web.messenger.enqueue(bot_id, "single", 123, "Test queue", "a" * 32)
                self.assertIsNone(web.messenger._thread)
                tick(worker)
                self.wait_for(lambda: any(m == "sendMessage" for m, _ in fake.calls))
            finally:
                worker.shutdown()
                web.shutdown()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.01)
        self.fail("Worker did not reach expected state")
