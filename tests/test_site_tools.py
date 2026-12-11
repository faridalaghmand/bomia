import tempfile
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from main import create_app


class SiteToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password",
                               "BOT_ENVIRONMENT": "website", "SECRET_KEY": "site-tools-tests",
                               "DATABASE": str(Path(self.temp.name) / "site.sqlite3")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.extensions["telegram_bot"].shutdown()
        self.temp.cleanup()

    def authorize(self):
        with self.client.session_transaction() as session:
            session.update(admin_id=1, csrf_token="csrf")

    def test_tracking_is_absent_by_default(self):
        response = self.client.get("/")
        self.assertNotIn(b"js/analytics.js", response.data)
        self.assertNotIn("googletagmanager", response.headers["Content-Security-Policy"])

    def configure_tracking(self, measurement_id, enabled=True):
        with closing(sqlite3.connect(self.app.config["DATABASE"])) as db:
            db.executemany("INSERT INTO site_settings(name,value) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                           [("ga4_id", measurement_id), ("ga4_enabled", "1" if enabled else "0")])
            db.commit()

    def test_analytics_admin_page_and_menu_are_removed(self):
        self.assertEqual(self.client.get("/admin/analytics").status_code, 404)
        self.authorize()
        self.assertEqual(self.client.get("/admin/analytics").status_code, 404)
        self.assertEqual(self.client.post("/admin/analytics", data={"csrf_token": "csrf"}).status_code, 404)
        self.assertNotIn(b'href="/admin/analytics"', self.client.get("/admin/").data)

    def test_invalid_measurement_ids_do_not_load_tracking(self):
        for measurement_id in ('G-123\" onload=alert(1)', ""):
            with self.subTest(measurement_id=measurement_id):
                self.configure_tracking(measurement_id)
                response = self.client.get("/")
                self.assertNotIn(b"js/analytics.js", response.data)
                self.assertNotIn("googletagmanager", response.headers["Content-Security-Policy"])

    def test_public_tracking_can_be_enabled_and_disabled_without_tracking_admin(self):
        self.authorize()
        self.configure_tracking("G-1234567890")
        public = self.client.get("/")
        self.assertIn(b'data-measurement-id="G-1234567890"', public.data)
        self.assertIn(b"data-analytics-consent", public.data)
        self.assertNotIn(b"data-analytics-preferences", public.data)
        privacy = self.client.get("/حریم-خصوصی")
        self.assertIn(b"data-analytics-preferences", privacy.data)
        self.assertIn(b"#analytics-preferences", public.data)
        self.assertNotIn(b'src="https://www.googletagmanager.com', public.data)
        self.assertIn("script-src 'self' https://www.googletagmanager.com;", public.headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", public.headers["Content-Security-Policy"])
        for path in ("/admin/", "/admin/analytics", "/admin/login", "/mini-app"):
            private = self.client.get(path)
            self.assertNotIn(b"js/analytics.js", private.data)
            self.assertNotIn("googletagmanager", private.headers["Content-Security-Policy"])
            self.assertIn("noindex", private.headers["X-Robots-Tag"])
        self.configure_tracking("G-1234567890", False)
        self.assertNotIn(b"js/analytics.js", self.client.get("/").data)

    def test_sitemap_and_robots_only_reference_the_public_canonical_host(self):
        response = self.client.get("/sitemap.xml", base_url="https://untrusted.example")
        root = ElementTree.fromstring(response.data)
        urls = [node.text for node in root.findall("{*}url/{*}loc")]
        self.assertGreater(len(urls), 20)
        self.assertEqual(len(urls), len(set(urls)))
        self.assertTrue(all(x.startswith("https://bomia.ir/") for x in urls))
        self.assertFalse(any("/admin" in x or "/mini-app" in x for x in urls))
        paths = {unquote(urlsplit(url).path) for url in urls}
        self.assertTrue({'/ویترین', '/ویترین/عکس-یلدا', '/ویترین/عکس-تولد', '/ویترین/پرتره',
                         '/ویترین/ترمیم-عکس-قدیمی', '/ویترین/عکس-محصول', '/ایده/عکس-تولد', '/حریم-خصوصی'} <= paths)
        self.assertTrue(paths.isdisjoint({'/gallery', '/occasions/birthday', '/privacy', '/شروع'}))
        image_namespace = {'image': 'http://www.google.com/schemas/sitemap-image/1.1'}
        indexed_images = {
            unquote(urlsplit(node.findtext('{*}loc')).path):
            [image.text for image in node.findall('image:image/image:loc', image_namespace)]
            for node in root.findall('{*}url')
        }
        self.assertEqual(indexed_images['/ویترین/نمونه/ترمیم-عکس-قدیمی-حیاط'], [
            'https://bomia.ir/static/images/comparisons/restoration-courtyard-before.webp',
            'https://bomia.ir/static/images/comparisons/restoration-courtyard-after.webp',
        ])
        self.assertTrue(indexed_images['/blog/از-یک-ایده-مبهم-تا-یک-پرامپت-تصویری-خوب'])
        self.assertTrue(all(x.startswith("https://bomia.ir/") for images in indexed_images.values() for x in images))
        robots = self.client.get("/robots.txt").get_data(as_text=True)
        self.assertIn("Sitemap: https://bomia.ir/sitemap.xml", robots)
        self.assertIn("Disallow: /admin", robots)

    def test_canonical_metadata_strips_queries_and_host_input(self):
        path = '/ویترین/عکس-یلدا'
        html = self.client.get(path + '?q=private-search', base_url='https://untrusted.example').get_data(as_text=True)
        self.assertIn(f'rel="canonical" href="https://bomia.ir{quote(path)}"', html)
        self.assertIn('content="noindex,follow"', html)
        self.assertNotIn('content="https://untrusted.example', html)
        self.assertIn('property="og:image"', html)

    def test_gallery_filter_controls_keep_canonical_pages_discoverable(self):
        path = "/ویترین/ترمیم-عکس-قدیمی"
        clean = self.client.get(path).get_data(as_text=True)
        self.assertIn("ترمیم عکس قدیمی با هوش مصنوعی آنلاین", clean)
        self.assertIn('id="restoration-photo-guide-title"', clean)
        self.assertIn(quote("/شروع/ترمیم-عکس-قدیمی-حیاط"), clean)
        self.assertIn('data-filter="پوستر" aria-pressed="false"', clean)
        self.assertNotIn('?group=', clean)
        self.assertNotIn('content="noindex,follow"', clean)

        redundant = self.client.get(path, query_string={"group": "all", "q": "", "utm_source": "audit"})
        self.assertEqual((redundant.status_code, unquote(redundant.location)), (301, path + "?utm_source=audit"))
        poster = self.client.get(path, query_string={"group": "پوستر"}).get_data(as_text=True)
        self.assertIn('content="noindex,follow"', poster)
        self.assertIn(f'rel="canonical" href="https://bomia.ir{quote(path)}"', poster)
        self.assertIn('data-filter="پوستر" aria-pressed="true"', poster)
        self.assertRegex(poster, r'data-occasion="birthday"[^>]+ hidden>')
        self.assertNotRegex(poster, r'data-occasion="poster-travel"[^>]+ hidden>')
        missing = self.client.get(path, query_string={"q": "نمونه‌ای که وجود ندارد"}).get_data(as_text=True)
        self.assertIn("۰ ایده برای الهام گرفتن", missing)
        self.assertIn("data-empty-gallery>", missing)


if __name__ == "__main__":
    unittest.main()
