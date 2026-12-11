import json
import re
import tempfile
import time
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from customer_auth import (DEFAULT_BODY_ID, OTP_TTL, REMEMBER_SESSION_TTL, SESSION_TTL, SMS_URL,
                           CustomerAccounts, Melipayamak, SmsSettings, SmsUnavailable)
from customer_routes import ACCOUNT_COOKIE
from main import create_app
from login_alerts import LOGIN_ALERTS_CONFIG, LoginAlerts
from sep_payments import CALLBACK_PATH, SepPayments
from telegram_bot import BotService
from tests.test_bot import FakeTelegram, TOKEN
from tests.test_sep_payments import Gateway, ORIGIN, PACKAGE, SETTINGS


class Sms:
    def __init__(self):
        self.messages = []
        self.failed = False

    def send_code(self, phone, code):
        if self.failed:
            raise SmsUnavailable
        self.messages.append((phone, code))


class CustomerAuthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sms, self.telegram, self.sep = Sms(), FakeTelegram(), Gateway()
        self.app = create_app({"TESTING": True, "SECRET_KEY": "testing", "BOT_ENVIRONMENT": "website",
                               "DATABASE": str(Path(folder.name) / "test.sqlite3"), "SESSION_COOKIE_SECURE": True,
                               "EXTERNAL_BOT_WORKER": True, "CUSTOMER_SMS_GATEWAY": self.sms, "SEP_SETTINGS": SETTINGS,
                               "SEP_GATEWAY": self.sep, "TELEGRAM_CLIENT_FACTORY": self.telegram.factory})
        self.bot = self.app.extensions["telegram_bot"]
        self.bot.save(TOKEN, "بومیا")
        self.bot_id = int(TOKEN.split(":")[0])
        self.account = self.app.extensions["customer_accounts"]
        self.worker = BotService(self.bot.database, self.telegram.factory)
        self.worker.customer_accounts = CustomerAccounts(self.worker)
        self.worker.sep_payments = SepPayments(self.worker, SETTINGS, self.sep)
        self.addCleanup(self.worker.shutdown)
        self.browser = self.app.test_client()

    def get(self, path, browser=None):
        return (browser or self.browser).get(path, base_url=ORIGIN)

    def post(self, path, data, browser=None):
        return (browser or self.browser).post(path, data=data, base_url=ORIGIN)

    @staticmethod
    def field(response, name):
        return re.search(fr'name="{name}" value="([^"]+)"', response.get_data(as_text=True))[1]

    def send(self, text, chat_id=123):
        self.worker._reply(self.telegram.factory(TOKEN), {"message": {
            "chat": {"id": chat_id, "type": "private"}, "text": text,
            "from": {"id": chat_id, "first_name": f"Tester {chat_id}", "username": f"tester{chat_id}"},
        }})

    def open_telegram(self, response, chat_id=123):
        page = self.get(response.location)
        markup = re.search(r'https://t\.me/test_bot\?start=(acct_[A-Za-z0-9_-]{43})', page.get_data(as_text=True))
        self.send("/start " + markup[1], chat_id)
        return page, self.telegram.calls[-1][1].get("reply_markup")

    def confirm_in_bot(self, markup, chat_id=123):
        data = markup["inline_keyboard"][0][0]["callback_data"]
        self.worker._reply(self.telegram.factory(TOKEN), {"callback_query": {
            "id": "proof", "data": data, "message": {"chat": {"id": chat_id, "type": "private"}},
            "from": {"id": chat_id},
        }})

    def sms_sign_in(self, page, path="/account/sms", phone="۰۹۱۲۳۴۵۶۷۸۹"):
        send = self.post(path, {"csrf_token": self.field(page, "csrf_token"), "phone": phone})
        self.assertEqual(send.status_code, 303)
        code_form = self.get(send.location)
        self.assertEqual(code_form.status_code, 200)
        self.assertIn('autocomplete="one-time-code"', code_form.get_data(as_text=True))
        return send, self.field(code_form, "csrf_token")

    def test_sms_shows_full_persian_phone_only_in_the_requesting_browser(self):
        sent, _ = self.sms_sign_in(self.get("/account/sign-in"))
        response = self.get(sent.location)
        rendered_phone = '<bdi dir="ltr">۰۹۱۲۳۴۵۶۷۸۹</bdi>'
        self.assertIn(rendered_phone, response.get_data(as_text=True))
        self.assertIn('type="checkbox" name="remember" value="1" aria-describedby=', response.get_data(as_text=True))
        self.assertIn("no-store", response.headers["Cache-Control"])
        other = self.get(sent.location, self.app.test_client())
        self.assertEqual(other.status_code, 400)
        self.assertNotIn(rendered_phone, other.get_data(as_text=True))

    def test_sms_sign_in_keeps_the_form_and_checkout_on_retry(self):
        entry = self.get("/account/sign-in?checkout=1")
        csrf = self.field(entry, "csrf_token")
        path = "/account/sms?checkout=1"
        invalid = self.post(path, {"csrf_token": csrf, "phone": "۰۹۱۲"})
        self.assertEqual(invalid.status_code, 400)
        markup = invalid.get_data(as_text=True)
        self.assertIn(f'action="{path}"', markup)
        self.assertIn('value="۰۹۱۲"', markup)
        self.assertIn('aria-invalid="true"', markup)
        self.assertIn("ادامه با تلگرام", markup)

        self.sms.failed = True
        unavailable = self.post(path, {"csrf_token": csrf, "phone": "09123456789"})
        self.assertEqual(unavailable.status_code, 503)
        markup = unavailable.get_data(as_text=True)
        self.assertIn(f'action="{path}"', markup)
        self.assertIn('value="۰۹۱۲۳۴۵۶۷۸۹"', markup)
        self.assertIn("ارسال پیامک در دسترس نیست", markup)

    def test_remember_me_retries_and_sets_a_seven_day_session(self):
        sent, csrf = self.sms_sign_in(self.get("/account/sign-in"))
        data = {"csrf_token": csrf, "remember": "1", "code": "invalid"}
        retry = self.post(sent.location, data)
        self.assertEqual(retry.status_code, 400)
        self.assertIn('name="remember" value="1" checked', retry.get_data(as_text=True))
        data["code"] = self.sms.messages[-1][1].translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
        started = time.time()
        verified = self.post(sent.location, data)
        self.assertEqual(verified.location, "/account")
        cookie = next(value for value in verified.headers.getlist("Set-Cookie") if value.startswith(ACCOUNT_COOKIE + "="))
        self.assertIn(f"Max-Age={REMEMBER_SESSION_TTL}", cookie)
        self.assertIn("Secure; HttpOnly; Path=/; SameSite=Lax", cookie)
        with closing(self.account.db()) as db:
            expires_at = db.execute("SELECT expires_at FROM customer_sessions").fetchone()[0]
        self.assertAlmostEqual(expires_at, started + REMEMBER_SESSION_TTL, delta=2)
        self.assertEqual(self.get("/account").status_code, 200)

    def test_sms_customer_links_telegram_and_uses_one_balance_for_both_sign_ins(self):
        checkout = self.get("/payments/credits")
        self.assertEqual(checkout.location, "/account/sign-in?checkout=1")
        entry = self.get(checkout.location)
        self.assertIn("ادامه با تلگرام", entry.get_data(as_text=True))
        sent, csrf = self.sms_sign_in(entry, "/account/sms?checkout=1")
        self.assertEqual(self.sms.messages[-1][0], "09123456789")
        code = self.sms.messages[-1][1]
        self.assertEqual(self.post(sent.location, {"csrf_token": csrf, "code": "bad"}).status_code, 400)
        verified = self.post(sent.location, {"csrf_token": csrf, "code": code})
        self.assertEqual(verified.location, "/payments/credits")
        cookie = next(value for value in verified.headers.getlist("Set-Cookie") if value.startswith(ACCOUNT_COOKIE + "="))
        self.assertIn("Secure; HttpOnly; Path=/; SameSite=Lax", cookie)
        self.assertNotIn("Max-Age=", cookie)
        self.assertNotIn("Expires=", cookie)
        with closing(self.account.db()) as db:
            expires_at = db.execute("SELECT expires_at FROM customer_sessions").fetchone()[0]
        self.assertAlmostEqual(expires_at, time.time() + SESSION_TTL, delta=2)
        self.assertEqual(self.get("/admin/").status_code, 302)
        self.assertEqual(self.get("/payments/credits").location, "/account?checkout=1")
        self.assertEqual(self.post("/payments/credits", {"csrf_token": csrf, "order": "a" * 32, "package": PACKAGE.id}).status_code, 303)
        self.assertFalse(self.sep.tokens)

        # An existing Telegram-only customer account keeps its identity when the phone is linked.
        self.send("/start")
        with closing(self.bot.audience.db()) as db, db:
            original_id = db.execute("INSERT INTO customer_accounts(bot_id, chat_id) VALUES (?,123)", (self.bot_id,)).lastrowid
        link = self.post("/account/telegram?checkout=1", {"csrf_token": csrf})
        page, markup = self.open_telegram(link)
        self.assertNotIn("تأیید و ادامه", page.get_data(as_text=True))
        self.confirm_in_bot(markup)
        self.assertIn("@tester123", self.get(link.location).get_data(as_text=True))
        other = self.app.test_client()
        other_csrf = self.field(self.get("/account/sign-in", other), "csrf_token")
        self.assertEqual(self.post(link.location, {"csrf_token": other_csrf}, other).status_code, 400)
        complete = self.post(link.location, {"csrf_token": csrf})
        self.assertEqual(complete.location, "/payments/credits")
        self.assertEqual(self.post(link.location, {"csrf_token": csrf}).status_code, 400)
        with closing(self.bot.audience.db()) as db:
            rows = db.execute("SELECT id, phone FROM customer_accounts").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(original_id, "09123456789")])

        payment = self.get(complete.location)
        created = self.post(complete.location, {"csrf_token": csrf, "package": PACKAGE.id,
                                              "order": self.field(payment, "order")})
        self.assertEqual(created.status_code, 200)
        order, _ = self.sep.tokens[-1]
        callback = self.post(CALLBACK_PATH, {"ResNum": order["res_num"], "Status": 2, "State": "OK",
                             "TerminalId": SETTINGS.terminal_id, "Token": "sep-token-1", "RefNum": "linked-test",
                             "Amount": PACKAGE.amount_rials}, other)
        self.assertEqual(callback.status_code, 303)
        self.assertIn("۲۲۵ اعتبار", self.get("/account").get_data(as_text=True))
        self.assertEqual(self.bot.audience.user(self.bot_id, 123)["credit_balance"], 225)

        telegram_sign_in = self.post("/account/telegram", {"csrf_token": other_csrf}, other)
        token = telegram_sign_in.location.rsplit("/", 1)[1]
        self.send("/start acct_" + token)
        self.confirm_in_bot(self.telegram.calls[-1][1]["reply_markup"])
        self.assertEqual(self.post(telegram_sign_in.location, {"csrf_token": other_csrf}, other).location, "/account")
        self.assertIn("۲۲۵ اعتبار", self.get("/account", other).get_data(as_text=True))
        self.post("/account/sign-out", {"csrf_token": csrf})
        self.assertEqual(self.get("/account").location, "/account/sign-in?checkout=0")
        with closing(self.bot.audience.db()) as db, db:
            db.execute("UPDATE customer_sms_challenges SET created_at=0")
        sent, csrf = self.sms_sign_in(self.get("/account/sign-in"))
        self.post(sent.location, {"csrf_token": csrf, "code": self.sms.messages[-1][1]})
        self.assertIn("۲۲۵ اعتبار", self.get("/account").get_data(as_text=True))

    def test_bot_checkout_still_works_without_sms(self):
        self.send("/start")
        self.send("/website")
        url = self.telegram.calls[-1][1]["reply_markup"]["inline_keyboard"][0][0]["url"]
        link = urlsplit(url)
        page = self.get(link.path)
        connected = self.post(link.path, {"csrf_token": self.field(page, "csrf_token"), "link": link.fragment})
        self.assertEqual(connected.location, "/payments/credits")
        self.assertIn("@tester123", self.get(connected.location).get_data(as_text=True))
        self.assertFalse(self.sms.messages)
        self.assertEqual(self.get("/account").location, "/account/sign-in?checkout=0")

    def test_telegram_customer_can_link_verified_phone_only_via_the_same_bot_account(self):
        csrf = self.field(self.get("/account/sign-in"), "csrf_token")
        first = self.post("/account/telegram", {"csrf_token": csrf})
        _, markup = self.open_telegram(first)
        self.confirm_in_bot(markup)
        self.post(first.location, {"csrf_token": csrf})
        sent, csrf = self.sms_sign_in(self.get("/account"), phone="+98 912 345 6789")
        self.assertNotIn('type="checkbox" name="remember"', self.get(sent.location).get_data(as_text=True))
        proof = self.post(sent.location, {"csrf_token": csrf, "code": self.sms.messages[-1][1]})
        self.assertEqual(proof.location, "/account/phone/confirm?checkout=0")
        link = self.post("/account/telegram", {"csrf_token": csrf})
        self.assertIsNone(self.open_telegram(link, 444)[1])
        _, markup = self.open_telegram(link)
        self.confirm_in_bot(markup, 444)
        self.assertNotIn("تأیید و ادامه", self.get(link.location).get_data(as_text=True))
        self.confirm_in_bot(markup)
        self.assertEqual(self.post(link.location, {"csrf_token": csrf}).location, "/account")
        self.assertIn("0912••••789", self.get("/account").get_data(as_text=True))

    def test_sms_challenges_are_browser_bound_rate_limited_and_expiring(self):
        entry = self.get("/account/sign-in")
        sent, csrf = self.sms_sign_in(entry)
        code = self.sms.messages[-1][1]
        other = self.app.test_client()
        other_csrf = self.field(self.get("/account/sign-in", other), "csrf_token")
        self.assertEqual(self.post(sent.location, {"csrf_token": other_csrf, "code": code}, other).status_code, 400)
        self.assertEqual(self.post("/account/sms", {"csrf_token": csrf, "phone": "09123456789"}).status_code, 429)
        with closing(self.bot.audience.db()) as db, db:
            db.execute("UPDATE customer_sms_challenges SET created_at=?", (time.time() - OTP_TTL - 1,))
        self.assertEqual(self.post(sent.location, {"csrf_token": csrf, "code": code}).status_code, 400)
        next_sent, csrf = self.sms_sign_in(entry)
        for _ in range(5):
            self.assertEqual(self.post(next_sent.location, {"csrf_token": csrf, "code": "wrong"}).status_code, 400)
        self.assertEqual(self.post(next_sent.location, {"csrf_token": csrf, "code": self.sms.messages[-1][1]}).status_code, 400)

    def test_login_alerts_only_follow_fresh_successful_customer_sign_ins(self):
        log_group = -100123456
        path = Path(self.bot.database).with_name(LOGIN_ALERTS_CONFIG)
        path.write_text(json.dumps({"bot_token": "12345:" + "a" * 32, "chat_id": str(log_group)}), encoding="utf-8")
        alerts = LoginAlerts.from_file(self.bot.database, self.telegram.factory)
        self.app.extensions["customer_login_alerts"] = alerts

        def pending_methods():
            with closing(self.account.db()) as db:
                return [row["message"].splitlines()[1] for row in db.execute(
                    "SELECT message FROM telegram_activity_alerts WHERE source_image IS NULL ORDER BY id")]

        sent, csrf = self.sms_sign_in(self.get("/account/sign-in"))
        code = self.sms.messages[-1][1]
        self.assertEqual(self.post(sent.location, {"csrf_token": csrf, "code": "invalid"}).status_code, 400)
        self.assertEqual(pending_methods(), [])
        self.assertEqual(self.post(sent.location, {"csrf_token": csrf, "code": code}).location, "/account")
        self.assertEqual(self.post(sent.location, {"csrf_token": csrf, "code": code}).status_code, 400)
        self.assertEqual(self.get("/account").status_code, 200)
        self.assertEqual(pending_methods(), ["روش ورود با پیامک"])

        linking = self.post("/account/telegram", {"csrf_token": csrf})
        _, markup = self.open_telegram(linking)
        self.confirm_in_bot(markup)
        self.assertEqual(self.post(linking.location, {"csrf_token": csrf}).location, "/account")
        self.assertEqual(pending_methods(), ["روش ورود با پیامک"])

        other = self.app.test_client()
        other_csrf = self.field(self.get("/account/sign-in", other), "csrf_token")
        telegram = self.post("/account/telegram", {"csrf_token": other_csrf}, other)
        self.send("/start acct_" + telegram.location.rsplit("/", 1)[1])
        self.confirm_in_bot(self.telegram.calls[-1][1]["reply_markup"])
        self.assertEqual(self.post(telegram.location, {"csrf_token": other_csrf}, other).location, "/account")
        self.assertEqual(pending_methods(), ["روش ورود با پیامک", "روش ورود با تلگرام"])
        alerts.deliver_next()
        alerts.deliver_next()
        alerts.deliver_next()
        self.assertEqual(pending_methods(), [])
        messages = [data for method, data in self.telegram.calls if method == "sendMessage" and data.get("chat_id") == log_group]
        self.assertEqual(len(messages), 2)
        for message, method in zip(messages, ("پیامک", "تلگرام")):
            self.assertIn(f"روش ورود با {method}", message["text"])
            self.assertIn("شمارهٔ موبایل: 09123456789", message["text"])
            self.assertIn("زمان تهران", message["text"])
            self.assertIs(message["protect_content"], False)
            for private in ("tester123", csrf, telegram.location, code):
                self.assertNotIn(private, message["text"])

    def test_already_linked_account_cannot_be_reassigned(self):
        self.send("/start")
        with closing(self.bot.audience.db()) as db, db:
            db.execute("INSERT INTO customer_accounts(phone, bot_id, chat_id) VALUES ('09120000000', ?, 123)",
                       (self.bot_id,))
        sent, csrf = self.sms_sign_in(self.get("/account/sign-in"))
        self.post(sent.location, {"csrf_token": csrf, "code": self.sms.messages[-1][1]})
        link = self.post("/account/telegram", {"csrf_token": csrf})
        _, markup = self.open_telegram(link)
        self.confirm_in_bot(markup)
        self.assertEqual(self.post(link.location, {"csrf_token": csrf}).status_code, 409)
        with closing(self.bot.audience.db()) as db:
            rows = db.execute("SELECT phone, chat_id FROM customer_accounts ORDER BY id").fetchall()
            self.assertEqual([tuple(row) for row in rows], [("09120000000", 123), ("09123456789", None)])


class MelipayamakTests(unittest.TestCase):
    def test_private_config_uses_panel_api_key_and_can_be_blank_until_activation(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "test.sqlite3"
            path = Path(folder) / "customer-sms.json"
            path.write_text(json.dumps({"username": "", "api_key": "", "body_id": DEFAULT_BODY_ID}), encoding="utf-8")
            self.assertIsNone(SmsSettings.from_file(database))
            path.write_text(json.dumps({"username": " account ", "api_key": " key ", "body_id": DEFAULT_BODY_ID}), encoding="utf-8")
            self.assertEqual(SmsSettings.from_file(database), SmsSettings("account", "key"))

    def test_shared_pattern_api_uses_approved_body_id(self):
        gateway = Melipayamak(SmsSettings("fake", "fake-password"))
        calls = []

        class Opener:
            def open(self, request, timeout):
                calls.append((request.full_url, request.method, parse_qs(request.data.decode())))
                return BytesIO(json.dumps({"RetStatus": 1, "Value": "11223344"}).encode())

        gateway.opener = Opener()
        gateway.send_code("09123456789", "001122")
        self.assertEqual(calls, [(SMS_URL, "POST", {"username": ["fake"], "password": ["fake-password"],
                                  "bodyId": [str(DEFAULT_BODY_ID)], "to": ["09123456789"], "text": ["001122"]})])
