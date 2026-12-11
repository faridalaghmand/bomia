import io
import json
import random
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from PIL import Image

from bot_common import BotError
from codex_images import OUTPUT_SIZE, CodexImages
from main import create_app


def picture(image):
    with io.BytesIO() as buffer:
        image.save(buffer, 'PNG')
        return buffer.getvalue()


class TestGenerator:
    def __init__(self):
        self.calls = []

    def executable(self):
        return 'test-codex'

    def generate(self, image, prompt):
        self.calls.append((image, prompt))
        return picture(Image.new('RGB', (40, 50), 'orange'))


class GeneratorFailureTests(unittest.TestCase):
    def test_report_only_confirmed_quota_and_retry_failures(self):
        cases = [
            ({"type": "item.completed", "item": {"text": "quota exceeded"}}, "", 0, "نتیجه‌ای برنگرداند"),
            ({"type": "turn.failed", "error": {"code": "insufficient_quota"}}, "", 1, "سهمیهٔ حساب"),
            ({"type": "error", "message": "rate_limit_exceeded"}, "", 1, "درخواست‌های زیادی"),
            ({}, "401 Unauthorized: private detail", 1, "تأیید دوباره"),
        ]
        generator = CodexImages()
        with patch.object(generator, "executable", return_value="test-codex"):
            for event, stderr, status, expected in cases:
                with self.subTest(expected=expected):
                    result = CompletedProcess([], status, json.dumps(event), stderr)
                    with patch("codex_images.subprocess.run", return_value=result):
                        with self.assertRaises(BotError) as error:
                            generator.generate(b"test", "Test prompt")
                    self.assertIn(expected, str(error.exception))
                    self.assertNotIn("private detail", str(error.exception))


class PromptTestsPanelTests(unittest.TestCase):
    route = '/admin/prompt-test'

    def setUp(self):
        staging = tempfile.TemporaryDirectory()
        self.addCleanup(staging.cleanup)
        self.database = Path(staging.name) / 'test.sqlite3'
        self.generator = TestGenerator()
        self.app = create_app(dict(TESTING=True, ADMIN_BOOTSTRAP_PASSWORD="test-password", BOT_ENVIRONMENT='local', EXTERNAL_BOT_WORKER=False,
                                   SECRET_KEY='test', DATABASE=str(self.database), IMAGE_GENERATOR=self.generator,
                                   TELEGRAM_CLIENT_FACTORY=self.no_telegram))
        self.bot = self.app.extensions['telegram_bot']
        self.service = self.bot.image_requests.prompt_tests
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session.update(admin_id=1, csrf_token='test-csrf')
        safety = self.app.extensions['image_safety']
        safety.save([], safety.settings()['revision'])
        root = self.bot.menu.categories()[0]['id']
        self.style = self.bot.menu.save(None, 'Test style', '', '', 50, False, True, parent_id=root,
                                        generation_prompt='Original prompt')

    @staticmethod
    def no_telegram(_token):
        raise AssertionError('The prompt tester must never use Telegram.')

    def submit(self, **overrides):
        data = dict(csrf_token='test-csrf', action='generate', category_id=self.style,
                    prompt='Draft prompt', previous_prompt='Original prompt')
        return self.client.post(self.route, data=dict(data, **overrides))

    def ready(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            run = self.service.latest(1)
            if run and run['state'] not in ('queued', 'generating'):
                self.assertEqual(run['state'], 'ready', run['error'])
                return run
            time.sleep(.02)
        self.fail('The Codex test did not finish')

    def test_revise_with_same_photo_then_save_explicitly(self):
        self.assertIn('Original prompt', self.client.get(f'{self.route}?style={self.style}').get_data(as_text=True))
        # A normal image POST must get the upload limit, not the 64 KiB form limit.
        source = picture(Image.frombytes('RGB', (200, 200), random.Random(2).randbytes(120000)))
        self.assertGreater(len(source), 64 * 1024)
        response = self.submit(image=(io.BytesIO(source), 'source.png'))
        self.assertEqual(response.status_code, 303)
        first = self.ready()
        self.assertEqual(self.bot.menu.category(self.style)['generation_prompt'], 'Original prompt')
        payload = self.client.get(f"{self.route}/status/{first['id']}").json
        self.assertEqual(payload['state'], 'ready')

        def requires_file_descriptor(file, _block_size):
            # LiteSpeed's WSGI wrapper cannot serve a BytesIO without a descriptor.
            file.fileno()
            return iter(())

        for kind in ('input', 'output'):
            url = payload[f'{kind}_url']
            self.assertEqual(self.app.test_client().get(url).status_code, 302)
            with self.client.get(url, environ_overrides={'wsgi.file_wrapper': requires_file_descriptor}) as photo:
                self.assertTrue(photo.cache_control.no_store)
                self.assertEqual(photo.mimetype, 'image/webp')
                with Image.open(io.BytesIO(photo.data)) as img:
                    self.assertEqual(img.size, OUTPUT_SIZE if kind == 'output' else (200, 200))

        new_prompt = ('Revised lighting and background.\n' * 16000) + 'Keep the right eye sharp.'
        self.assertEqual(self.submit(prompt=new_prompt, source_id=first['id']).status_code, 303)
        second = self.ready()
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(self.generator.calls[0][0], self.generator.calls[1][0])
        self.assertEqual([prompt for _, prompt in self.generator.calls], ['Draft prompt', new_prompt])
        self.assertEqual(self.bot.menu.category(self.style)['generation_prompt'], 'Original prompt')
        self.assertEqual(self.client.get(payload['output_url']).status_code, 404)
        self.assertEqual(self.submit(action='save', prompt=new_prompt).status_code, 303)
        self.assertEqual(self.bot.menu.category(self.style)['generation_prompt'], new_prompt)
        self.assertEqual(self.submit(action='save', prompt='Stale edit').status_code, 409)

    def test_rejects_bad_upload_and_keeps_previews_private_to_owner(self):
        self.assertEqual(self.app.test_client().get(self.route).status_code, 302)
        self.assertEqual(self.submit(csrf_token='wrong').status_code, 400)
        self.assertEqual(self.submit(image=(io.BytesIO(b'0' * (6 * 1024 * 1024)), 'large.png')).status_code, 413)
        self.assertEqual(self.submit(image=(io.BytesIO(b'invalid'), 'image.png')).status_code, 422)
        self.assertEqual(self.generator.calls, [])
        self.assertIsNone(self.service.latest(1))
        self.assertEqual(self.submit(image=(io.BytesIO(picture(Image.new('RGB', (30, 40)))), 'image.png')).status_code, 303)
        job = self.ready()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO admins VALUES (2, 'demo', 'unused')")
        other = self.app.test_client()
        with other.session_transaction() as session:
            session['admin_id'] = 2
        self.assertEqual(other.get(f"{self.route}/image/{job['id']}/input").status_code, 404)
        self.assertEqual(other.get(f"{self.route}/status/{job['id']}").status_code, 404)
