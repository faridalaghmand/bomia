import re
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from bot_worker import tick
from main import create_app
from sep_payments import CALLBACK_PATH, GATEWAY_URL, VERIFY_URL, CreditPackage, SepGateway, SepPayments, SepSettings, SepUnavailable
from telegram_bot import BotService
from tests.test_bot import FakeTelegram, TOKEN


ORIGIN = "https://bomia.test"
CHAT_ID = 123
PACKAGE = CreditPackage("sample", "بسته آزمایشی", 25, 100_000)
SETTINGS = SepSettings(ORIGIN, 456, (PACKAGE,))


class Gateway:
    def __init__(self):
        self.tokens = []
        self.verifications = []
        self.fail = False
        self.amount = PACKAGE.amount_rials
        self.code = 0
        self.verify_gate = None

    def token(self, order, callback):
        self.tokens.append((dict(order), callback))
        return f"sep-token-{len(self.tokens)}"

    def verify(self, order):
        self.verifications.append(dict(order))
        if self.verify_gate:
            self.verify_gate()
        if self.fail:
            raise SepUnavailable
        return {"ResultCode": self.code, "Success": self.code == 0, "TransactionDetail": {
            "RefNum": order["ref_num"], "TerminalNumber": order["terminal_id"],
            "OrginalAmount": self.amount, "AffectiveAmount": self.amount,
        }}


class SepPaymentsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.gateway = Gateway()
        self.telegram = FakeTelegram()
        self.database = Path(self.folder.name) / "test.sqlite3"
        self.app = create_app({"TESTING": True, "DATABASE": str(self.database), "BOT_ENVIRONMENT": "website",
                               "SECRET_KEY": "test", "SESSION_COOKIE_SECURE": True, "EXTERNAL_BOT_WORKER": True,
                               "TELEGRAM_CLIENT_FACTORY": self.telegram.factory, "SEP_SETTINGS": SETTINGS,
                               "SEP_GATEWAY": self.gateway})
        self.browser = self.app.test_client()
        self.bot = self.app.extensions["telegram_bot"]
        self.bot.save(TOKEN, "بومیا")
        self.bot_id = int(TOKEN.split(":")[0])
        self.payments = self.bot.sep_payments
        self.send("/start")

    def send(self, command, chat_id=CHAT_ID, kind="private"):
        self.bot._reply(self.telegram.factory(TOKEN), {"message": {
            "text": command, "chat": {"id": chat_id, "type": kind}, "from": {"id": chat_id},
        }})

    def get(self, path, browser=None):
        return (browser or self.browser).get(path, base_url=ORIGIN)

    def post(self, path, data, browser=None):
        return (browser or self.browser).post(path, base_url=ORIGIN, data=data)

    @staticmethod
    def field(response, name):
        return re.search(fr'name="{name}" value="([^"]+)"', response.get_data(as_text=True))[1]

    def handoff(self, command="/website"):
        self.send(command)
        method, payload = self.telegram.calls[-1]
        self.assertEqual(method, "sendMessage")
        link = urlsplit(payload["reply_markup"]["inline_keyboard"][0][0]["url"])
        self.assertTrue(link.fragment)
        self.assertFalse(link.query)
        return link

    def connect(self):
        link = self.handoff()
        page = self.get(link.path)
        self.assertEqual(page.headers["Referrer-Policy"], "no-referrer")
        self.assertNotIn(link.fragment, page.get_data(as_text=True))
        return self.post(link.path, {"csrf_token": self.field(page, "csrf_token"), "link": link.fragment})

    def checkout(self):
        page = self.get("/payments/credits")
        data = {"csrf_token": self.field(page, "csrf_token"), "order": self.field(page, "order"), "package": PACKAGE.id}
        return data, self.post("/payments/credits", data)

    def callback_fields(self):
        order, callback = self.gateway.tokens[-1]
        self.assertEqual(callback, ORIGIN + CALLBACK_PATH)
        return {"ResNum": order["res_num"], "Status": "2", "State": "OK", "TerminalId": SETTINGS.terminal_id,
                "Token": f"sep-token-{len(self.gateway.tokens)}", "RefNum": "valid/sep+reference",
                "Amount": PACKAGE.amount_rials}

    def balance(self):
        return self.bot.audience.user(self.bot_id, CHAT_ID)["credit_balance"]

    def test_telegram_checkout_and_cookieless_callback_are_idempotent(self):
        self.assertIn("?start=website", self.get("/payments/credits").get_data(as_text=True))
        connection = self.connect()
        self.assertEqual(connection.status_code, 303)
        self.assertRegex(connection.headers["Set-Cookie"], r"bomia_checkout=.*Secure; HttpOnly; Path=/payments; SameSite=Lax")
        self.assertEqual(self.get("/admin/").status_code, 302)
        data, checkout = self.checkout()
        self.assertEqual(checkout.status_code, 200)
        self.assertIn(GATEWAY_URL, checkout.get_data(as_text=True))
        self.assertIn("form-action 'self' https://sep.shaparak.ir", checkout.headers["Content-Security-Policy"])
        self.assertNotIn("https://sep.shaparak.ir", self.get("/payments/credits").headers["Content-Security-Policy"])
        self.assertEqual(self.post("/payments/credits", data).status_code, 200)
        self.assertEqual(len(self.gateway.tokens), 1)
        fields = self.callback_fields()
        self.assertNotIn(fields["ResNum"], checkout.get_data(as_text=True))
        anonymous = self.app.test_client()
        callback = self.post(CALLBACK_PATH, fields, anonymous)
        self.assertEqual(callback.status_code, 303)
        self.assertIn("پرداخت تأیید شد", self.get(callback.location, anonymous).get_data(as_text=True))
        self.assertEqual(self.post(CALLBACK_PATH, fields, anonymous).location, callback.location)
        self.assertEqual(len(self.gateway.verifications), 1)
        self.assertEqual(self.balance(), 225)
        with closing(self.bot.audience.db()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM message_jobs WHERE request_key=?", (f"sep:{data['order']}",)).fetchone()[0], 1)
        worker = BotService(self.database, self.telegram.factory)
        self.addCleanup(worker.shutdown)
        tick(worker)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if any("پرداخت شما تأیید شد" in payload.get("text", "") for _, payload in self.telegram.calls):
                break
            time.sleep(.01)
        else:
            self.fail("The worker did not send the payment receipt")

    def test_links_are_private_expiring_one_time_and_require_csrf(self):
        before = len(self.telegram.calls)
        self.send("/website", kind="group")
        self.assertEqual(len(self.telegram.calls), before)
        link = self.handoff("/start@test_bot website")
        page = self.get(link.path)
        data = {"csrf_token": self.field(page, "csrf_token"), "link": link.fragment}
        self.assertEqual(self.post(link.path, {"link": link.fragment}).status_code, 400)
        self.assertEqual(self.post(link.path, data).status_code, 303)
        self.assertEqual(self.post(link.path, data).status_code, 400)
        new_link = self.handoff()
        with closing(self.bot.audience.db()) as db, db:
            db.execute("UPDATE sep_checkout_access SET expires_at=0 WHERE session_hash IS NULL")
        self.assertEqual(self.post(link.path, dict(data, link=new_link.fragment)).status_code, 400)
        self.assertEqual(self.post("/admin/login", {}).status_code, 400)

    def test_callback_values_and_verified_amount_must_match(self):
        self.connect()
        data, _ = self.checkout()
        fields = self.callback_fields()
        for name, wrong in {"Token": "wrong", "TerminalId": "777", "Amount": "1", "ResNum": "0" * 48}.items():
            self.assertEqual(self.post(CALLBACK_PATH, dict(fields, **{name: wrong})).status_code, 400)
        self.assertEqual(len(self.gateway.verifications), 0)
        self.gateway.amount = 1
        callback = self.post(CALLBACK_PATH, fields)
        self.assertIn("پرداخت نیاز به بررسی دارد", self.get(callback.location).get_data(as_text=True))
        self.assertEqual(self.payments.order(data["order"])["state"], "review")
        self.assertEqual(self.balance(), 200)

    def test_retries_persist_and_a_reference_cannot_be_claimed_twice(self):
        self.connect()
        data, _ = self.checkout()
        fields = self.callback_fields()
        self.gateway.fail = True
        self.post(CALLBACK_PATH, fields)
        self.assertEqual(self.payments.order(data["order"])["state"], "verifying")
        self.checkout()
        second = self.callback_fields()
        self.assertEqual(self.post(CALLBACK_PATH, second).status_code, 400)
        self.gateway.fail = False
        self.gateway.code = 2
        with closing(self.bot.audience.db()) as db, db:
            db.execute("UPDATE sep_orders SET next_verify_at=0 WHERE state='verifying'")
        worker = BotService(self.database, self.telegram.factory, background_allowed=False)
        worker.sep_payments = SepPayments(worker, SETTINGS, self.gateway)
        tick(worker)
        self.assertEqual(self.balance(), 225)

    def test_cancellation_returns_a_retry_page_without_verification(self):
        self.connect()
        self.checkout()
        fields = dict(self.callback_fields(), State="CanceledByUser", Status="1", RefNum="")
        callback = self.post(CALLBACK_PATH, fields)
        self.assertIn("پرداخت کامل نشد", self.get(callback.location).get_data(as_text=True))
        self.assertFalse(self.gateway.verifications)
        self.assertEqual(self.balance(), 200)

    def test_overlapping_callbacks_share_a_single_verification(self):
        self.connect()
        self.checkout()
        fields = self.callback_fields()
        started, resume = threading.Event(), threading.Event()

        def hold_verification():
            started.set()
            self.assertTrue(resume.wait(3))

        self.gateway.verify_gate = hold_verification
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.post, CALLBACK_PATH, fields, self.app.test_client())
            try:
                self.assertTrue(started.wait(3))
                second = self.post(CALLBACK_PATH, fields, self.app.test_client())
                self.assertEqual(second.status_code, 303)
            finally:
                resume.set()
            self.assertEqual(first.result(3).location, second.location)
        self.assertEqual(len(self.gateway.verifications), 1)
        self.assertEqual(self.balance(), 225)


class SepGatewayTests(unittest.TestCase):
    def test_classic_onlinepg_json_contract(self):
        gateway = SepGateway()
        calls = []

        class Opener:
            def open(self, request, timeout):
                calls.append((request.full_url, request.method, json.loads(request.data)))
                body = {"status": 1, "token": "fake"} if request.full_url == GATEWAY_URL else {"ResultCode": 2}
                return BytesIO(json.dumps(body).encode())

        gateway.opener = Opener()
        order = {"terminal_id": SETTINGS.terminal_id, "amount_rials": PACKAGE.amount_rials,
                 "res_num": "private-order-number", "ref_num": "bank-reference"}
        self.assertEqual(gateway.token(order, ORIGIN + CALLBACK_PATH), "fake")
        self.assertEqual(gateway.verify(order), {"ResultCode": 2})
        self.assertEqual(calls, [
            (GATEWAY_URL, "POST", {"Action": "Token", "TerminalId": SETTINGS.terminal_id, "Amount": PACKAGE.amount_rials,
                                   "ResNum": order["res_num"], "RedirectUrl": ORIGIN + CALLBACK_PATH, "TokenExpiryInMin": 20}),
            (VERIFY_URL, "POST", {"RefNum": order["ref_num"], "TerminalNumber": SETTINGS.terminal_id}),
        ])
