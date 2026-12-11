import json
import re
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from customer_auth import CustomerAccounts
from customer_credits import customer_balance
from login_alerts import LOGIN_ALERTS_CONFIG
from main import create_app
from sep_payments import TelegramCheckout
from tests.test_bot import FakeTelegram, TOKEN
from tests.test_customer_auth import Sms
from zarinpal_payments import CALLBACK_PATH, GATEWAY_ORIGIN, ZarinpalSettings, ZarinpalUnavailable


ORIGIN = "https://bomia.test"
MERCHANT = "00000000-0000-0000-0000-000000000001"
LOG_CHAT = -10012345


class Gateway:
    def __init__(self):
        self.started = []
        self.verified = []
        self.result = {"code": 100, "ref_id": 321}

    def request_payment(self, merchant, amount, callback, order_id):
        self.started.append((merchant, amount, callback, order_id))
        return {"code": 100, "authority": f"A{len(self.started):035d}"}

    def verify_payment(self, merchant, amount, authority):
        self.verified.append((merchant, amount, authority))
        if self.result is None:
            raise ZarinpalUnavailable
        return self.result


class ZarinpalTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        database = Path(folder.name) / "test.sqlite3"
        database.with_name(LOGIN_ALERTS_CONFIG).write_text(
            json.dumps({"bot_token": "12345:" + "x" * 24, "chat_id": LOG_CHAT}), encoding="utf-8")
        self.telegram, self.sms, self.gateway = FakeTelegram(), Sms(), Gateway()
        self.app = create_app(dict(TESTING=True, DATABASE=str(database), BOT_ENVIRONMENT="website",
                                   SECRET_KEY="tests", CUSTOMER_SMS_GATEWAY=self.sms, EXTERNAL_BOT_WORKER=True,
                                   WEBSITE_IMAGE_GENERATION=True, ZARINPAL_SETTINGS=ZarinpalSettings(ORIGIN, MERCHANT),
                                   ZARINPAL_GATEWAY=self.gateway, TELEGRAM_CLIENT_FACTORY=self.telegram.factory))
        self.service = self.app.extensions["zarinpal_payments"]
        self.alerts = self.app.extensions["customer_login_alerts"]
        self.client = self.app.test_client()
        self.account = self.app.extensions["customer_accounts"]
        self.login(self.client, "09123456789")

    def login(self, client, phone):
        page = client.get("/account/sign-in", base_url=ORIGIN)
        csrf = self.field(page, "csrf_token")
        sent = client.post("/account/sms", data={"phone": phone, "csrf_token": csrf}, base_url=ORIGIN)
        result = client.post(sent.location, data={"csrf_token": csrf, "code": self.sms.messages[-1][1]},
                             base_url=ORIGIN)
        self.assertEqual(result.status_code, 303)

    @staticmethod
    def field(page, name):
        return re.findall(fr'name="{name}" value="([^"]+)"', page.get_data(as_text=True))[0]

    def start_payment(self, package="small"):
        page = self.client.get("/account", base_url=ORIGIN)
        self.assertIn("افزودن اعتبار", page.get_data(as_text=True))
        self.assertIn("۱۰٬۰۰۰ تومان", page.get_data(as_text=True))
        self.assertIn("۵۰٬۰۰۰ تومان", page.get_data(as_text=True))
        data = {"csrf_token": self.field(page, "csrf_token"), "order": self.field(page, "order"), "package": package}
        for _ in range(2):
            start = self.client.post("/payments/zarinpal/top-up", data=data, base_url=ORIGIN)
            self.assertEqual(start.status_code, 303)
        handoff = self.client.get(start.location, base_url=ORIGIN)
        self.assertEqual(handoff.headers["Referrer-Policy"], "strict-origin")
        gateway_url = re.search(r'href="([^"]+)" referrerpolicy="strict-origin" data-gateway-link',
                                handoff.get_data(as_text=True))[1]
        manual = self.client.get(urlsplit(start.location).path, base_url=ORIGIN)
        self.assertEqual(manual.headers["Referrer-Policy"], "strict-origin")
        self.assertNotIn("data-gateway-link", manual.get_data(as_text=True))
        authority = gateway_url.rsplit("/", 1)[1]
        self.assertEqual(gateway_url, f"{GATEWAY_ORIGIN}/pg/StartPay/{authority}")
        return data["order"], authority

    def gateway_return(self, order, authority, *, status="OK", client=None):
        query = urlencode({"order": order, "Authority": authority, "Status": status, "amount": "1"})
        return (client or self.client).get(f"{CALLBACK_PATH}?{query}", base_url=ORIGIN)

    def payment_alerts(self):
        for _ in range(4):
            self.alerts.deliver_next()
        return [args["text"] for method, args in self.telegram.calls
                if method == "sendMessage" and args["chat_id"] == LOG_CHAT and "پرداخت موفق" in args["text"]]

    def test_verified_return_without_cookie_credits_once_and_alerts_once(self):
        order, authority = self.start_payment("standard")
        self.assertEqual(self.gateway.started, [(MERCHANT, 500000, f"{ORIGIN}{CALLBACK_PATH}?order={order}", order)])
        signed_out = self.app.test_client()
        result = self.gateway_return(order, authority, client=signed_out)
        self.assertEqual(result.status_code, 303)
        self.assertIn("وارد حساب", signed_out.get(result.location, base_url=ORIGIN).get_data(as_text=True))
        self.gateway_return(order, authority)
        self.gateway_return(order, authority, status="NOK")
        self.assertEqual(self.gateway.verified, [(MERCHANT, 500000, authority)])
        self.assertEqual(customer_balance(self.account.db, 1), 325)
        receipt = self.client.get(result.location, base_url=ORIGIN)
        self.assertIn("۱۲۵ اعتبار", receipt.get_data(as_text=True))
        self.assertIn("۳۲۱", receipt.get_data(as_text=True))
        self.assertEqual(receipt.headers["Cache-Control"], "no-store")
        self.assertEqual(receipt.headers["Referrer-Policy"], "no-referrer")
        other = self.app.test_client()
        self.login(other, "09111111111")
        self.assertEqual(other.get(result.location, base_url=ORIGIN).status_code, 404)
        alerts = self.payment_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertIn(order, alerts[0])

    def test_canceled_and_mismatched_returns_never_credit_or_alert(self):
        order, authority = self.start_payment()
        self.assertEqual(self.gateway_return(order, "A" + "9" * 35).status_code, 404)
        canceled = self.gateway_return(order, authority, status="NOK")
        self.assertIn("پرداخت کامل نشد", self.client.get(canceled.location, base_url=ORIGIN).get_data(as_text=True))
        self.assertEqual(customer_balance(self.account.db, 1), 200)
        self.assertEqual(self.gateway.verified, [])
        self.assertEqual(self.payment_alerts(), [])

    def test_retry_after_gateway_timeout_recovers_already_verified_payment(self):
        order, authority = self.start_payment()
        self.gateway.result = None
        result = self.gateway_return(order, authority)
        self.assertIn("در انتظار تأیید پرداخت", self.client.get(result.location, base_url=ORIGIN).get_data(as_text=True))
        self.assertEqual(customer_balance(self.account.db, 1), 200)
        self.gateway.result = {"code": 101}
        with closing(self.account.db()) as db, db:
            db.execute("UPDATE zarinpal_orders SET next_verify_at=? WHERE id=?", (time.time() - 1, order))
        self.service.verify_due()
        self.assertEqual(self.gateway.verified, [(MERCHANT, 100000, authority)] * 2)
        self.assertEqual(customer_balance(self.account.db, 1), 225)
        self.assertEqual(len(self.payment_alerts()), 1)

    def test_account_link_while_at_gateway_credits_the_merged_telegram_wallet(self):
        order, authority = self.start_payment()
        with closing(self.account.db()) as db, db:
            pair = (876, 123)
            linked = CustomerAccounts.bind_telegram(db, None, None, pair)
            account = db.execute("SELECT * FROM customer_accounts WHERE id=1").fetchone()
            self.assertEqual(CustomerAccounts.bind_telegram(db, account, None, pair), linked)
        result = self.gateway_return(order, authority)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(customer_balance(self.account.db, linked), 25)
        self.assertEqual(self.service.order(order)["account_id"], linked)

    def test_checkout_requires_csrf_and_a_customer_session(self):
        route = "/payments/zarinpal/top-up"
        self.assertEqual(self.client.post(route, base_url=ORIGIN).status_code, 400)
        browser = self.app.test_client()
        sign_in = browser.get("/account/sign-in", base_url=ORIGIN)
        result = browser.post(route, data={"csrf_token": self.field(sign_in, "csrf_token")}, base_url=ORIGIN)
        self.assertEqual(urlsplit(result.location).path, "/account/sign-in")
        self.assertEqual(self.gateway.started, [])

    def test_telegram_button_pays_into_its_own_wallet_and_returns_to_balance(self):
        bot = self.app.extensions["telegram_bot"]
        bot.save(TOKEN, "بومیا")
        bot_id, chat_id = int(TOKEN.split(":")[0]), 777
        chat = {"type": "private", "id": chat_id}
        user = {"id": chat_id, "username": "bomia_customer"}
        telegram = self.telegram.factory(TOKEN)

        def send(text):
            bot._reply(telegram, {"message": {"chat": chat, "from": user, "text": text, "message_id": 25}})
            return self.telegram.calls[-1][1]

        welcome = send("/start")
        self.assertIn("credits:topup", str(welcome["reply_markup"]))
        bot._reply(telegram, {"callback_query": {"id": "test-topup", "message": {"chat": chat},
                                                 "from": user, "data": "credits:topup"}})
        link_message = next(payload for method, payload in reversed(self.telegram.calls)
                            if method == "sendMessage" and payload["chat_id"] == chat_id)
        link = urlsplit(link_message["reply_markup"]["inline_keyboard"][0][0]["url"])
        self.assertEqual(link.path, "/payments/zarinpal/connect")
        self.assertEqual(f"{link.scheme}://{link.netloc}", ORIGIN)
        self.assertFalse(link.query)
        self.assertFalse(self.service.checkout.redeem("invalid"))

        # A browser already signed into a separate website wallet must still pay the Telegram wallet.
        connect = self.client.get(link.path, base_url=ORIGIN)
        self.assertNotIn(link.fragment, connect.get_data(as_text=True))
        data = {"csrf_token": self.field(connect, "csrf_token"), "link": link.fragment}
        redeemed = self.client.post(link.path, data=data, base_url=ORIGIN)
        self.assertEqual(redeemed.status_code, 303)
        self.assertIn("HttpOnly", redeemed.headers["Set-Cookie"])
        self.assertNotIn("__Host-bomia_customer", redeemed.headers["Set-Cookie"])
        self.assertEqual(self.client.post(link.path, data=data, base_url=ORIGIN).status_code, 400)
        packages = self.client.get(redeemed.location, base_url=ORIGIN)
        self.assertIn("@bomia_customer", packages.get_data(as_text=True))
        self.assertIn("۱۰٬۰۰۰ تومان", packages.get_data(as_text=True))

        fields = {name: self.field(packages, name) for name in ("csrf_token", "order")}
        fields["package"] = "small"
        signed_out = self.app.test_client()
        start = self.client.post(redeemed.location, data=fields, base_url=ORIGIN)
        self.assertEqual(start.status_code, 303)
        handoff = self.client.get(start.location, base_url=ORIGIN)
        self.assertEqual(handoff.headers["Referrer-Policy"], "strict-origin")
        self.assertNotIn("data-telegram-return", handoff.get_data(as_text=True))
        authority = self.service.order(fields["order"])["authority"]
        self.assertEqual(bot.audience.user(bot_id, chat_id)["credit_balance"], 200)

        result = self.gateway_return(fields["order"], authority, client=signed_out)
        self.assertEqual(result.status_code, 303)
        receipt = self.client.get(result.location, base_url=ORIGIN).get_data(as_text=True)
        self.assertIn("۲۵ اعتبار به حساب تلگرام اضافه شد.", receipt)
        self.assertIn('href="https://t.me/test_bot?start=balance" rel="noreferrer" data-telegram-return', receipt)
        recovery = signed_out.get(result.location, base_url=ORIGIN).get_data(as_text=True)
        self.assertIn("https://t.me/test_bot?start=balance", recovery)
        self.assertIn("data-telegram-return", recovery)
        self.assertNotIn("۲۵ اعتبار", recovery)
        stranger = self.app.test_client()
        self.assertNotIn("data-telegram-return", stranger.get(result.location, base_url=ORIGIN).get_data(as_text=True))
        self.gateway_return(fields["order"], authority, client=signed_out)
        self.assertEqual(len(self.gateway.verified), 1)
        self.assertEqual(customer_balance(self.account.db, 1), 200)
        self.assertIn("۲۲۵ اعتبار", send("/start balance")["text"])
        self.assertFalse(bot.audience.user(bot_id, chat_id)["credit_requested"])

    def test_telegram_checkout_expires_and_is_scoped_to_zarinpal(self):
        bot = self.app.extensions["telegram_bot"]
        bot.save(TOKEN, "بومیا")
        bot_id, chat_id = int(TOKEN.split(":")[0]), 888
        bot.audience.record(bot_id, {"chat": {"type": "private", "id": chat_id}}, starting=True)
        link = urlsplit(self.service.checkout.issue_link(bot_id, chat_id))
        sep = TelegramCheckout(bot, self.service.settings)
        self.assertIsNone(sep.redeem(link.fragment))
        with closing(self.account.db()) as db, db:
            db.execute("UPDATE sep_checkout_access SET expires_at=? WHERE link_hash=?",
                       (time.time() - 1, self.service.checkout.token_hash(link.fragment)))
        self.assertIsNone(self.service.checkout.redeem(link.fragment))
        self.assertEqual(self.gateway.started, [])

    def test_signed_out_telegram_checkout_handles_a_canceled_payment_without_sms_login(self):
        bot = self.app.extensions["telegram_bot"]
        bot.save(TOKEN, "بومیا")
        bot_id, chat_id = int(TOKEN.split(":")[0]), 999
        bot.audience.record(bot_id, {"chat": {"type": "private", "id": chat_id}}, starting=True)
        link = urlsplit(self.service.checkout.issue_link(bot_id, chat_id))
        browser = self.app.test_client()
        connect = browser.get(link.path, base_url=ORIGIN)
        opened = browser.post(link.path, data={"csrf_token": self.field(connect, "csrf_token"), "link": link.fragment},
                              base_url=ORIGIN)
        packages = browser.get(opened.location, base_url=ORIGIN)
        data = {"csrf_token": self.field(packages, "csrf_token"), "order": self.field(packages, "order"), "package": "small"}
        start = browser.post(opened.location, data=data, base_url=ORIGIN)
        self.assertIn("data-gateway-link", browser.get(start.location, base_url=ORIGIN).get_data(as_text=True))
        authority = self.service.order(data["order"])["authority"]
        result = self.gateway_return(data["order"], authority, status="NOK", client=browser)
        receipt = browser.get(result.location, base_url=ORIGIN).get_data(as_text=True)
        self.assertIn("پرداخت کامل نشد", receipt)
        self.assertIn("https://t.me/test_bot?start=balance", receipt)
        self.assertNotIn("data-telegram-return", receipt)
        self.assertEqual(bot.audience.user(bot_id, chat_id)["credit_balance"], 200)
        self.assertEqual(self.gateway.verified, [])
        self.assertFalse(browser.get_cookie("__Host-bomia_customer", domain="bomia.test"))
