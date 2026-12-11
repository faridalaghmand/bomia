import secrets
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bot_credits import IMAGE_CREDIT_COST, STARTING_CREDITS
from main import create_app
from telegram_bot import BotError, BotService, WorkerLock
from test_bot import FakeTelegram, TOKEN, SECOND_TOKEN


class UserMessagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "test.sqlite3")
        self.fake = FakeTelegram()
        self.app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "BOT_ENVIRONMENT": "website", "DATABASE": self.database,
            "SECRET_KEY": "test-only", "TELEGRAM_CLIENT_FACTORY": self.fake.factory})
        self.bot = self.app.extensions["telegram_bot"]
        self.bot.save(TOKEN, "بومیا")
        self.bot_id = self.bot.status()["bot_id"]
        self.bot.messenger.interval = .001
        self.client = self.app.test_client()

    def tearDown(self):
        self.bot.shutdown()
        self.temp.cleanup()

    def authenticate(self):
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
            session["csrf_token"] = "test-csrf"

    def message(self, chat_id=7, name="فرید", stamp=None, text="/start", private=True):
        return {"chat": {"id": chat_id, "type": "private" if private else "group"},
                "from": {"id": chat_id, "first_name": name, "last_name": "آزمایشی", "username": "demo_user"},
                "date": stamp or time.time(), "text": text}

    def register(self, chat_id=7, **kwargs):
        self.bot.audience.record(self.bot_id, self.message(chat_id, **kwargs), starting=True)

    def enqueue(self, audience="single", chat_id=7, text="پیام آزمایشی", key=None):
        return self.bot.messenger.enqueue(self.bot_id, audience, chat_id, text, key or secrets.token_hex(16))

    def wait_job(self, job_id, bot_id=None):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            job = self.bot.audience.job(job_id, bot_id or self.bot_id)
            if job["done"]:
                return job
            time.sleep(.02)
        self.fail("Delivery did not finish")

    def test_start_records_user_once_and_updates_profile(self):
        client = self.fake.factory(TOKEN)
        self.bot._reply(client, {"message": self.message(stamp=1000000000)})
        self.bot._reply(client, {"message": self.message(name="نام جدید", stamp=1000000100)})
        user = self.bot.audience.user(self.bot_id, 7)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"], 1)
        self.assertEqual(user["first_seen"], 1000000000)
        self.assertEqual(user["last_seen"], 1000000100)
        self.assertEqual(user["first_name"], "نام جدید")
        self.assertEqual(user["credit_balance"], 200)
        self.assertTrue(self.bot.audience.credits.history(self.bot_id, 7)[0]["starting_grant"])

    def test_group_or_non_start_message_does_not_register_new_user(self):
        self.bot._reply(self.fake.factory(TOKEN), {"message": self.message(private=False)})
        self.bot._reply(self.fake.factory(TOKEN), {"message": self.message(text="hello")})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"], 0)

    def test_today_uses_tehran_midnight_not_utc(self):
        now = datetime(2026, 11, 15, 21, tzinfo=timezone.utc).timestamp()  # 00:30 Nov 16 Tehran
        boundary = datetime(2026, 11, 15, 20, 30, tzinfo=timezone.utc).timestamp()
        self.register(1, stamp=boundary-1)
        self.register(2, stamp=boundary)
        self.assertEqual(self.bot.audience.stats(self.bot_id, now)["today"], 1)
        self.assertEqual(self.bot.audience.stats(self.bot_id, now)["total"], 2)

    def test_users_are_scoped_to_bot_and_search_is_literal(self):
        self.register(name="name_with_%")
        self.bot.audience.record(9, self.message(8), starting=True)
        self.assertEqual(self.bot.audience.users(self.bot_id, "%")["total"], 1)
        self.assertEqual(self.bot.audience.users(self.bot_id, "absent")["total"], 0)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"], 1)

    def test_credit_request_and_manual_grant_from_telegram_to_admin(self):
        self.authenticate()
        self.register()
        self.register(8)
        client = self.fake.factory(TOKEN)
        self.bot._reply(client, {"message": self.message(text="/credit")})
        _, balance_message = self.fake.calls[-1]
        self.assertIn("موجودی شما: ۲۰۰ اعتبار", balance_message["text"])
        self.assertIn("هزینه هر تصویر موفق: ۵ اعتبار", balance_message["text"])
        action = balance_message["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        query = {"id": "credit-test", "data": action, "from": {"id": 7},
                 "message": {"chat": {"type": "private", "id": 7}, "message_id": 100}}
        self.bot._reply(client, {"callback_query": query})
        self.assertEqual(self.fake.calls[-2], ("sendChatAction", {"chat_id": 7, "action": "typing"}))
        repeated = dict(query, id="credit-test-2")
        self.bot._reply(client, {"callback_query": repeated})
        snapshot = self.client.get("/admin/users/snapshot?requested=1").get_json()
        self.assertEqual(snapshot["stats"]["credit_requests"], 1)
        self.assertEqual([row["chat_id"] for row in snapshot["directory"]["rows"]], [7])
        url = snapshot["directory"]["rows"][0]["credits_url"]
        self.assertIn("افزودن اعتبار دستی", self.client.get(url).get_data(as_text=True))
        fields = {"csrf_token": "test-csrf", "bot_id": str(self.bot_id), "amount": "۱۲",
                  "reference": secrets.token_hex(16), "note": "شارژ آزمایشی"}
        self.assertEqual(self.client.post(url, data=fields).status_code, 302)
        self.assertEqual(self.client.post(url, data=fields).status_code, 302)
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], 212)
        self.assertEqual(self.bot.audience.user(self.bot_id, 8)["credit_balance"], 200)
        self.assertEqual(len(self.bot.audience.credits.history(self.bot_id, 7)), 2)
        self.assertIn("اعتبار شروع", self.client.get(url).get_data(as_text=True))
        self.assertIn("شارژ آزمایشی", self.client.get(url).get_data(as_text=True))
        self.bot._reply(client, {"callback_query": repeated})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["credit_requests"], 0)
        self.bot._reply(client, {"message": dict(self.message(text="/buy"), message_id=101)})
        self.bot._reply(client, {"message": dict(self.message(8, text="/buy"), message_id=101)})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["credit_requests"], 2)
        self.bot._reply(client, {"message": self.message(text="/credit")})
        self.assertIn("موجودی شما: ۲۱۲ اعتبار", self.fake.calls[-1][1]["text"])

    def test_credit_grant_requires_admin_and_correct_bot(self):
        self.register()
        url = "/admin/users/7/credits"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.authenticate()
        fields = {"csrf_token": "test-csrf", "bot_id": str(self.bot_id), "amount": "1",
                  "reference": secrets.token_hex(16)}
        for change in ({"bot_id": "1"}, {"amount": "0"}, {"amount": "-4"}, {"amount": "1.2"},
                       {"amount": "999999"}, {"csrf_token": ""}):
            self.assertEqual(self.client.post(url, data=fields | change).status_code, 400)
        self.assertEqual(self.client.post("/admin/users/8/credits", data=fields).status_code, 404)
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], STARTING_CREDITS)

    def test_success_charging_is_idempotent_and_cannot_overdraw(self):
        self.register()
        self.register(8)
        credits = self.bot.audience.credits
        credits.grant(self.bot_id, 7, 4, secrets.token_hex(16), 1)
        for index in range(39):
            credits.charge_success(self.bot_id, 7, f"previous:{index}")

        def settle(generation_id):
            try:
                return credits.charge_success(self.bot_id, 7, generation_id)
            except BotError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(settle, ("image:1", "image:2")))
        self.assertIn((4, True), results)
        self.assertIn(409, results)
        successful_id = ("image:1", "image:2")[results.index((4, True))]
        self.assertEqual(credits.charge_success(self.bot_id, 7, successful_id), (4, False))
        with self.assertRaises(BotError):
            credits.charge_success(self.bot_id, 8, successful_id)
        self.assertEqual(credits.history(self.bot_id, 7)[0]["change"], -IMAGE_CREDIT_COST)

    def test_existing_user_keeps_balance_and_an_old_charge_remains_idempotent(self):
        with closing(self.bot.audience.db()) as db, db:
            db.execute("INSERT INTO bot_users(bot_id, chat_id, first_seen, last_seen) VALUES (?,7,1,1)",
                       (self.bot_id,))
            db.execute("""INSERT INTO bot_credit_entries(bot_id, chat_id, kind, reference, change, created_at)
                VALUES (?,7,'grant','legacy-grant',12,1), (?,7,'generation','legacy-image',-1,2)""",
                       (self.bot_id, self.bot_id))
        self.register()
        self.assertEqual(self.bot.audience.credits.charge_success(self.bot_id, 7, "legacy-image"), (11, False))
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], 11)

    def test_private_send_delivers_only_to_selected_user(self):
        self.register(7)
        self.register(8)
        job = self.wait_job(self.enqueue(text="سلام 👋\nمتن <b>ساده</b>"))
        self.assertEqual((job["total"], job["sent"]), (1, 1))
        sends = [payload for method, payload in self.fake.calls if method == "sendMessage"]
        self.assertEqual(sends[0]["chat_id"], 7)
        self.assertEqual(sends[0]["text"], "سلام 👋\nمتن <b>ساده</b>")
        self.assertNotIn("parse_mode", sends[0])

    def test_broadcast_skips_blocked_and_other_bot_users(self):
        self.register(7)
        self.register(8)
        self.register(9)
        self.bot.audience.blocked(self.bot_id, 9)
        self.bot.audience.record(5, self.message(10), starting=True)
        job = self.wait_job(self.enqueue(audience="all", chat_id=None))
        self.assertEqual((job["total"], job["sent"]), (2, 2))
        self.assertEqual({payload["chat_id"] for method, payload in self.fake.calls if method == "sendMessage"}, {7, 8})

    def test_duplicate_submission_does_not_send_twice(self):
        self.register()
        key = secrets.token_hex(16)
        first = self.enqueue(key=key)
        self.assertEqual(first, self.enqueue(key=key))
        self.wait_job(first)
        self.assertEqual(len([1 for method, _ in self.fake.calls if method == "sendMessage"]), 1)

    def test_unknown_recipient_or_invalid_message_cannot_be_queued(self):
        self.register()
        for chat_id, text in ((999, "hello"), (7, ""), (7, "x"*4097)):
            with self.assertRaises(BotError):
                self.enqueue(chat_id=chat_id, text=text)

    def test_blocked_delivery_is_failed_and_excluded_next_time(self):
        self.register()
        base = self.bot.client_factory
        def factory(token):
            client = base(token)
            original = client.call
            def call(method, **payload):
                if method == "sendMessage":
                    raise BotError("کاربر ربات را مسدود کرده است.", 403)
                return original(method, **payload)
            client.call = call
            return client
        self.bot.client_factory = factory
        job = self.wait_job(self.enqueue())
        self.assertEqual(job["failed"], 1)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["reachable"], 0)
        with self.assertRaises(BotError):
            self.enqueue(audience="all")

    def test_network_timeout_is_unknown_and_not_retried(self):
        self.register()
        calls = []
        base = self.bot.client_factory
        def factory(token):
            client = base(token)
            def call(method, **payload):
                calls.append(method)
                raise BotError("ارتباط با تلگرام برقرار نشد.")
            client.call = call
            return client
        self.bot.client_factory = factory
        job = self.wait_job(self.enqueue())
        self.assertEqual(job["unknown"], 1)
        self.assertEqual(calls, ["sendMessage"])

    def test_telegram_rate_limit_retries_safely(self):
        self.register()
        base, attempts = self.bot.client_factory, []
        def factory(token):
            client = base(token)
            original = client.call
            def call(method, **payload):
                if method == "sendMessage":
                    attempts.append(1)
                    if len(attempts) == 1:
                        raise BotError("محدودیت درخواست", 429, 1)
                return original(method, **payload)
            client.call = call
            return client
        self.bot.client_factory = factory
        job = self.wait_job(self.enqueue())
        self.assertEqual(job["sent"], 1)
        self.assertEqual(len(attempts), 2)

    def test_pending_queue_survives_restart(self):
        self.register()
        with patch.object(self.bot.messenger, "start"):
            job_id = self.enqueue()
        other = BotService(self.database, self.fake.factory)
        try:
            other.messenger.start()
            self.assertEqual(self.wait_job(job_id)["sent"], 1)
        finally:
            other.shutdown()

    def test_bot_change_prevents_queued_delivery_through_wrong_bot(self):
        self.register()
        with patch.object(self.bot.messenger, "start"):
            job_id = self.enqueue()
        self.bot.save(SECOND_TOKEN, "ربات دوم")
        self.bot.messenger.start()
        job = self.wait_job(job_id)
        self.assertEqual(job["failed"], 1)
        self.assertEqual([method for method, _ in self.fake.calls if method == "sendMessage"], [])

    def test_interrupted_inflight_delivery_is_not_resent(self):
        self.register()
        with patch.object(self.bot.messenger, "start"):
            job_id = self.enqueue()
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE message_deliveries SET state='sending'")
            db.commit()
        self.bot.messenger.start()
        self.assertEqual(self.wait_job(job_id)["unknown"], 1)
        self.assertEqual([method for method, _ in self.fake.calls if method == "sendMessage"], [])

    def test_routes_require_admin_and_csrf(self):
        self.assertEqual(self.client.get("/admin/users").status_code, 302)
        self.assertEqual(self.client.post("/admin/users/send").status_code, 400)
        self.authenticate()
        self.assertEqual(self.client.post("/admin/users/send").status_code, 400)

    def test_broadcast_confirmation_and_valid_submission(self):
        self.register()
        self.authenticate()
        form = {"csrf_token":"test-csrf", "bot_id":self.bot_id, "audience":"all",
                "text":"hello", "request_key":secrets.token_hex(16)}
        self.assertEqual(self.client.post("/admin/users/send", data=form).status_code, 400)
        form["confirm_all"] = "yes"
        response = self.client.post("/admin/users/send", data=form)
        self.assertEqual(response.status_code, 302)
        job_id = response.location.rsplit("/",1)[-1]
        self.wait_job(job_id)
        self.assertEqual(self.client.get(response.location).status_code, 200)
        self.assertEqual(self.client.get(response.location+"/status").json["sent"], 1)

    def test_users_html_escapes_untrusted_telegram_name(self):
        self.register(name="<script>alert(1)</script>")
        self.authenticate()
        page = self.client.get("/admin/users").get_data(as_text=True)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>alert(1)</script>", page)

    def test_membership_event_updates_blocked_status(self):
        self.register()
        update = {"my_chat_member":{"chat":{"id":7,"type":"private"},"new_chat_member":{"status":"kicked"}}}
        self.bot._reply(self.fake.factory(TOKEN), update)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["reachable"], 0)
        self.bot._reply(self.fake.factory(TOKEN), {"message":self.message()})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["reachable"], 1)

    def test_enabled_bot_resumes_after_restart_and_receives_second_user(self):
        self.register(7)
        self.bot.start()
        deadline=time.monotonic()+3
        while self.bot.status()["state"]!="running" and time.monotonic()<deadline:
            time.sleep(.02)
        self.bot.shutdown()
        self.assertTrue(self.bot.status()["enabled"])
        self.assertFalse(self.bot.status()["active"])
        self.fake.updates=[{"update_id":100,"message":self.message(8,name="کاربر دوم")}]
        restarted=BotService(self.database,self.fake.factory)
        try:
            restarted.resume_enabled()
            restarted.resume_enabled()  # Request/startup hooks must not duplicate workers.
            deadline=time.monotonic()+3
            while restarted.audience.stats(self.bot_id)["total"]!=2 and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertEqual(restarted.audience.stats(self.bot_id)["total"],2)
            self.assertTrue(restarted.status()["active"])
            with patch.object(self.bot.messenger,"start"):
                job_id=self.enqueue(audience="all")
            restarted.messenger.start()
            self.assertEqual(self.wait_job(job_id)["sent"],2)
        finally:
            restarted.shutdown()

    def test_explicit_stop_stays_stopped_after_restart(self):
        self.bot.start()
        self.bot.stop()
        self.bot._thread.join(timeout=3)
        self.assertFalse(self.bot.status()["enabled"])
        restarted=BotService(self.database,self.fake.factory)
        restarted.resume_enabled()
        self.assertIsNone(restarted._thread)
        self.assertFalse(restarted.status()["active"])

    def test_startup_retries_after_previous_process_releases_lock(self):
        self.bot._runtime(enabled=1)
        with WorkerLock(self.bot.lock_path):
            self.bot.resume_enabled()
            self.assertIsNone(self.bot._thread)
        self.bot.resume_enabled()
        self.assertIsNotNone(self.bot._thread)
        self.assertTrue(self.bot._thread.is_alive())

    def test_live_snapshot_includes_second_user_without_page_reload(self):
        self.register(7)
        self.authenticate()
        self.assertEqual(self.client.get("/admin/users/snapshot").json["stats"]["total"],1)
        self.bot._reply(self.fake.factory(TOKEN),{"message":self.message(8,name="دوم")})
        response=self.client.get("/admin/users/snapshot")
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json["stats"]["total"],2)
        self.assertEqual({user["chat_id"] for user in response.json["directory"]["rows"]},{7,8})
        self.assertNotIn(TOKEN,response.get_data(as_text=True))
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        self.assertTrue(all("message_url" in user for user in response.json["directory"]["rows"]))

    def test_old_report_distinguishes_current_users_from_original_recipients(self):
        self.register(7)
        job_id=self.enqueue(audience="all")
        self.assertEqual(self.wait_job(job_id)["sent"],1)
        self.register(8,name="کاربر دوم")
        self.authenticate()
        coverage=self.bot.audience.job_coverage(job_id,self.bot_id)
        self.assertEqual(coverage,{"current_total":2,"outside_job":1})
        page=self.client.get(f"/admin/messages/{job_id}").get_data(as_text=True)
        self.assertIn("فهرست فعلی کاربران (2 نفر)",page)
        self.assertIn("1 مخاطب در زمان ثبت این ارسال",page)
        self.assertIn("1 نفر در مخاطبان این پیام نبوده‌اند",page)
        self.assertEqual(self.client.get(f"/admin/messages/{job_id}/status").json["total"],1)
        self.assertEqual(self.client.get("/admin/users/snapshot").json["stats"]["total"],2)

    def test_snapshot_requires_login_and_preserves_filters(self):
        self.assertEqual(self.client.get("/admin/users/snapshot").status_code,302)
        self.register(7,name="اول")
        self.register(8,name="دوم")
        self.authenticate()
        response=self.client.get("/admin/users/snapshot?q=دوم")
        self.assertEqual(response.json["stats"]["total"],2)
        self.assertEqual(response.json["directory"]["total"],1)
        self.assertEqual(response.json["directory"]["rows"][0]["chat_id"],8)

    def test_stopped_listener_is_visible_and_can_start_from_users_page(self):
        self.authenticate()
        page=self.client.get("/admin/users").get_data(as_text=True)
        self.assertIn("راه‌اندازی دریافت کاربران",page)
        self.assertIn("data-users-listener",page)
        response=self.client.post("/admin/bot/start",data={"csrf_token":"test-csrf","return_to":"users"})
        self.assertTrue(response.location.endswith("/admin/users"))
        self.assertTrue(self.bot.status()["enabled"])

    def test_delete_one_user_only_from_current_bot(self):
        self.register(7)
        self.register(8)
        self.bot.audience.record(999,self.message(7),starting=True)
        plan=self.bot.audience.deletion_preview(self.bot_id,7)
        self.assertEqual(self.bot.audience.delete_users(self.bot_id,plan["fingerprint"],7),1)
        self.assertIsNone(self.bot.audience.user(self.bot_id,7))
        self.assertIsNotNone(self.bot.audience.user(self.bot_id,8))
        self.assertIsNotNone(self.bot.audience.user(999,7))

    def test_delete_all_preserves_completed_reports_and_other_bots(self):
        self.register(7,name="نام تاریخی اول")
        self.register(8,name="نام تاریخی دوم")
        self.bot.audience.record(999,self.message(9),starting=True)
        job_id=self.enqueue(audience="all")
        self.assertEqual(self.wait_job(job_id)["sent"],2)
        # Simulate reports created before name snapshots were introduced.
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE message_deliveries SET recipient_first_name='',recipient_last_name='',recipient_username=''")
            db.commit()
        plan=self.bot.audience.deletion_preview(self.bot_id)
        self.assertEqual(plan["count"],2)
        self.assertEqual(self.bot.audience.delete_users(self.bot_id,plan["fingerprint"]),2)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],0)
        self.assertEqual(self.bot.audience.stats(999)["total"],1)
        self.assertEqual(self.bot.audience.job(job_id,self.bot_id)["sent"],2)
        self.assertEqual({row["first_name"] for row in self.bot.audience.deliveries(job_id)}, {"نام تاریخی اول","نام تاریخی دوم"})

    def test_deleting_user_cancels_pending_delivery(self):
        self.register(7)
        self.register(8)
        with patch.object(self.bot.messenger,"start"):
            job_id=self.enqueue(audience="all")
        plan=self.bot.audience.deletion_preview(self.bot_id,7)
        self.assertEqual(plan["pending"],1)
        self.bot.audience.delete_users(self.bot_id,plan["fingerprint"],7)
        self.bot.messenger.start()
        job=self.wait_job(job_id)
        self.assertEqual((job["sent"],job["cancelled"],job["total"]),(1,1,2))
        self.assertEqual({p["chat_id"] for m,p in self.fake.calls if m=="sendMessage"},{8})
        self.authenticate()
        response=self.client.get(f"/admin/messages/{job_id}")
        self.assertEqual(response.status_code,200)
        self.assertIn("لغو شد",response.get_data(as_text=True))
        self.assertEqual(self.client.get(f"/admin/messages/{job_id}/status").json["cancelled"],1)

    def test_worker_does_not_claim_recipient_deleted_after_selection(self):
        self.register(7)
        with patch.object(self.bot.messenger,"start"):
            job_id=self.enqueue()
        original=self.bot.messenger.client_for_bot
        def client_after_deletion(bot_id):
            plan=self.bot.audience.deletion_preview(bot_id,7)
            self.bot.audience.delete_users(bot_id,plan["fingerprint"],7)
            return original(bot_id)
        self.bot.messenger.client_for_bot=client_after_deletion
        self.bot.messenger.start()
        self.assertEqual(self.wait_job(job_id)["cancelled"],1)
        self.assertEqual([m for m,p in self.fake.calls if m=="sendMessage"],[])

    def test_deletion_during_rate_limit_does_not_retry_deleted_user(self):
        self.register(7)
        base=self.bot.client_factory
        attempts=[]
        def factory(token):
            client=base(token)
            original=client.call
            def call(method,**payload):
                if method=="sendMessage":
                    attempts.append(1)
                    plan=self.bot.audience.deletion_preview(self.bot_id,7)
                    self.bot.audience.delete_users(self.bot_id,plan["fingerprint"],7)
                    raise BotError("محدودیت درخواست",429,1)
                return original(method,**payload)
            client.call=call
            return client
        self.bot.client_factory=factory
        job=self.wait_job(self.enqueue())
        self.assertEqual(job["cancelled"],1)
        self.assertEqual(len(attempts),1)

    def test_delete_routes_require_auth_csrf_and_confirmation(self):
        self.register(7)
        self.assertEqual(self.client.get("/admin/users/7/delete").status_code,302)
        self.assertEqual(self.client.get("/admin/users/delete-all").status_code,302)
        self.assertEqual(self.client.post("/admin/users/7/delete").status_code,400)
        self.authenticate()
        self.assertEqual(self.client.get("/admin/users/7/delete").status_code,200)
        self.assertEqual(self.client.get("/admin/users/delete-all").status_code,200)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],1)
        plan=self.bot.audience.deletion_preview(self.bot_id)
        form={"csrf_token":"test-csrf","bot_id":self.bot_id,"fingerprint":plan["fingerprint"]}
        self.assertEqual(self.client.post("/admin/users/delete-all",data=form).status_code,400)
        form["confirm_all"]="yes"
        form["bot_id"]=999
        self.assertEqual(self.client.post("/admin/users/delete-all",data=form).status_code,400)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],1)
        form["bot_id"]=self.bot_id
        self.assertEqual(self.client.post("/admin/users/delete-all",data=form).status_code,302)
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],0)

    def test_delete_confirmation_rejects_changed_audience(self):
        self.register(7)
        plan=self.bot.audience.deletion_preview(self.bot_id)
        self.register(8)
        with self.assertRaises(BotError):
            self.bot.audience.delete_users(self.bot_id,plan["fingerprint"])
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],2)

    def test_deleted_user_can_register_again_with_start(self):
        self.register(7,stamp=1000000000)
        self.bot.audience.credits.charge_success(self.bot_id, 7, "before-deletion")
        plan=self.bot.audience.deletion_preview(self.bot_id,7)
        self.bot.audience.delete_users(self.bot_id,plan["fingerprint"],7)
        stamp=time.time()
        self.bot._reply(self.fake.factory(TOKEN),{"message":self.message(7,stamp=stamp)})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],1)
        self.assertEqual(self.bot.audience.user(self.bot_id,7)["first_seen"],stamp)
        self.assertEqual(self.bot.audience.user(self.bot_id, 7)["credit_balance"], 195)

    def test_pending_old_start_does_not_undo_user_deletion(self):
        self.register(7,stamp=1000000000)
        plan=self.bot.audience.deletion_preview(self.bot_id,7)
        self.bot.audience.delete_users(self.bot_id,plan["fingerprint"],7)
        self.bot._reply(self.fake.factory(TOKEN),{"message":self.message(7,stamp=1000000000)})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],0)
        self.assertEqual([m for m,p in self.fake.calls if m=="sendMessage"],[])
        self.bot._reply(self.fake.factory(TOKEN),{"message":self.message(7,stamp=time.time()+2,name="شروع تازه")})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],1)
        self.bot._reply(self.fake.factory(TOKEN),{"message":self.message(7,stamp=1000000000,name="نام قدیمی")})
        self.assertEqual(self.bot.audience.user(self.bot_id,7)["first_name"],"شروع تازه")

    def test_fresh_integer_second_start_after_deletion_sends_welcome(self):
        old = dict(self.message(7, stamp=2000000000), message_id=100)
        self.bot._reply(self.fake.factory(TOKEN), {"message":old})
        plan = self.bot.audience.deletion_preview(self.bot_id,7)
        with patch('audience.time.time', return_value=2000000000.75):
            self.bot.audience.delete_users(self.bot_id,plan["fingerprint"],7)
        self.fake.calls.clear()
        fresh = dict(self.message(7,stamp=2000000000,name="شروع دوباره"),message_id=101)
        self.bot._reply(self.fake.factory(TOKEN), {"message":fresh})
        self.assertEqual(self.bot.audience.stats(self.bot_id)["total"],1)
        self.assertEqual(self.bot.audience.user(self.bot_id,7)["last_message_id"],101)
        self.assertEqual(self.fake.calls[-1][0],'sendMessage')
        self.assertEqual(self.fake.calls[-1][1]['text'],self.bot.messages()['welcome_message'])

    def test_known_same_second_replay_stays_deleted_and_new_start_survives_restart(self):
        old = dict(self.message(7,stamp=2000000000),message_id=100)
        self.bot._reply(self.fake.factory(TOKEN), {"message":old})
        plan = self.bot.audience.deletion_preview(self.bot_id,7)
        with patch('audience.time.time',return_value=2000000000.75):
            self.bot.audience.delete_users(self.bot_id,plan['fingerprint'],7)
        restarted = BotService(self.database,self.fake.factory)
        self.fake.calls.clear()
        restarted._reply(self.fake.factory(TOKEN), {'message':old})
        self.assertEqual(restarted.audience.stats(self.bot_id)['total'],0)
        self.assertFalse(any(method=='sendMessage' for method,_ in self.fake.calls))
        fresh = dict(self.message(7,stamp=2000000000,name='شروع تازه'),message_id=101)
        restarted._reply(self.fake.factory(TOKEN), {'message':fresh})
        restarted._reply(self.fake.factory(TOKEN), {'message':old})
        self.assertEqual(restarted.audience.user(self.bot_id,7)['first_name'],'شروع تازه')
        self.assertEqual(len([1 for method,_ in self.fake.calls if method=='sendMessage']),1)
        restarted.shutdown()

    def test_bulk_deletion_allows_immediate_rejoin_without_replaying_old_queue(self):
        for chat_id in (7,8):
            self.bot._reply(self.fake.factory(TOKEN), {'message':dict(self.message(chat_id,stamp=2000000000),message_id=10)})
        plan = self.bot.audience.deletion_preview(self.bot_id)
        with patch('audience.time.time',return_value=2000000000.9):
            self.bot.audience.delete_users(self.bot_id,plan['fingerprint'])
        self.fake.calls.clear()
        # Still reject an unprocessed /start from an earlier second.
        self.bot._reply(self.fake.factory(TOKEN), {'message':dict(self.message(7,stamp=1999999999),message_id=11)})
        self.assertEqual(self.bot.audience.stats(self.bot_id)['total'],0)
        for chat_id in (7,8):
            self.bot._reply(self.fake.factory(TOKEN), {'message':dict(self.message(chat_id,stamp=2000000000),message_id=12)})
        self.assertEqual(self.bot.audience.stats(self.bot_id)['total'],2)
        self.assertEqual(len([1 for method,_ in self.fake.calls if method=='sendMessage']),2)

    def test_delete_links_survive_live_directory_refresh(self):
        self.register(7)
        self.authenticate()
        page=self.client.get("/admin/users").get_data(as_text=True)
        self.assertIn("حذف همه کاربران",page)
        self.assertIn("/admin/users/7/delete",page)
        snapshot=self.client.get("/admin/users/snapshot").json
        self.assertEqual(snapshot["directory"]["rows"][0]["delete_url"],"/admin/users/7/delete")


if __name__ == "__main__":
    unittest.main()
