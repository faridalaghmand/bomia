"""Run: python -m unittest discover -s tests -v"""

import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from main import ADMIN_ACCOUNT, create_app


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "test.sqlite3")
        self.config = {"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "BOT_ENVIRONMENT": "website", "SECRET_KEY": "test-only", "DATABASE": self.database}
        self.app = create_app(self.config)
        self.client = self.app.test_client()
        with closing(sqlite3.connect(self.database)) as db:
            self.test_hash = db.execute("SELECT password_hash FROM admins").fetchone()[0]

    def tearDown(self):
        self.temp.cleanup()

    def token(self):
        page = self.client.get("/admin/login").get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', page)[1]

    def login(self, password="test-password", **extra):
        return self.client.post("/admin/login", data={
            "csrf_token": self.token(),
            "password": password, **extra,
        })

    def test_dashboard_requires_login(self):
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/admin/login"))

    def test_valid_login_and_logout(self):
        self.assertEqual(self.login().status_code, 302)
        dashboard = self.client.get("/admin")
        self.assertEqual(dashboard.status_code, 200)
        self.assertNotIn(ADMIN_ACCOUNT, dashboard.get_data(as_text=True))
        with self.client.session_transaction() as session:
            token = session["csrf_token"]
        self.assertEqual(self.client.post("/admin/logout", data={"csrf_token": token}).status_code, 302)
        self.assertEqual(self.client.get("/admin").status_code, 302)

    def test_admin_dashboard_opens_when_demo_analytics_are_unavailable(self):
        self.assertEqual(self.login().status_code, 302)
        audience = self.app.extensions["telegram_bot"].audience
        with patch.object(audience, "demo_counts", None):
            dashboard = self.client.get("/admin/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("کاربران ربات", dashboard.get_data(as_text=True))
        self.assertNotIn("demo-funnel-title", dashboard.get_data(as_text=True))

    def test_wrong_password_is_rejected(self):
        self.assertEqual(self.login(password="wrong").status_code, 401)
        self.assertEqual(self.client.get("/admin").status_code, 302)

    def test_phone_is_not_required_or_used_for_login(self):
        page = self.client.get("/admin/login").get_data(as_text=True)
        self.assertNotIn('name="phone"', page)
        self.assertEqual(self.login(phone="ignored").status_code, 302)

    def test_csrf_required(self):
        self.assertEqual(self.client.post("/admin/login", data={"phone": ADMIN_ACCOUNT, "password": "test-password"}).status_code, 400)
        self.assertEqual(self.client.post("/admin/logout").status_code, 400)

    def test_temporary_telegram_button_and_route_are_removed(self):
        self.assertEqual(self.login().status_code, 302)
        page = self.client.get("/admin/").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
        self.assertNotIn('telegram-log-test', page)
        response = self.client.post('/admin/telegram-log/test', data={'csrf_token': token})
        self.assertEqual(response.status_code, 404)

    def test_rate_limit(self):
        for _ in range(5):
            self.assertEqual(self.login(password="wrong").status_code, 401)
        self.assertEqual(self.login().status_code, 429)

    def test_remember_me(self):
        self.login(remember="on")
        with self.client.session_transaction() as session:
            self.assertTrue(session.permanent)

    def test_existing_account_is_preserved(self):
        restarted = create_app(dict(self.config, ADMIN_BOOTSTRAP_PASSWORD="a-different-password"))
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT COUNT(*), password_hash FROM admins").fetchone()
        self.assertEqual(row, (1, self.test_hash))
        self.assertEqual(restarted.test_client().get("/admin/login").status_code, 200)

    def test_no_default_admin_when_bootstrap_is_unset(self):
        path = str(Path(self.temp.name) / "unconfigured.sqlite3")
        unconfigured = create_app(dict(self.config, DATABASE=path, ADMIN_BOOTSTRAP_PASSWORD=None))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM admins").fetchone()[0], 0)
        self.assertEqual(unconfigured.test_client().get("/admin").status_code, 302)

    def test_mini_app_and_headers(self):
        response = self.client.get("/mini-app")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(ADMIN_ACCOUNT, response.get_data(as_text=True))
        self.assertIn("https://web.telegram.org", response.headers["Content-Security-Policy"])
        self.assertEqual(self.client.get("/admin/login").headers["X-Frame-Options"], "DENY")
        with self.client.get("/static/fonts/peyda-vf.woff2") as font:
            self.assertEqual(font.status_code, 200)


if __name__ == "__main__":
    unittest.main()
