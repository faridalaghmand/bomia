"""Public routing, gallery links, and separation from the admin panel."""
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote, unquote

from gallery_examples import EXAMPLES, GROUP_URL_SLUGS, HOME_FEATURED, gallery_examples
from main import ADMIN_ACCOUNT, create_app
from public_site import OCCASIONS
from web_paths import BlogPathMiddleware


class PublicSiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "BOT_ENVIRONMENT": "website", "SECRET_KEY": "public-site-tests",
                               "DATABASE": str(Path(self.temp.name) / "site.sqlite3")})
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.extensions["telegram_bot"].shutdown()
        self.temp.cleanup()

    def test_public_pages_render_without_authentication_or_admin_data(self):
        for path in ('/', '/ویترین', '/درباره-بومیا', '/پرسش-های-متداول', '/راهنمای-شروع', '/تماس-با-ما', '/حریم-خصوصی', '/شروع'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(ADMIN_ACCOUNT, response.get_data(as_text=True))
                self.assertIn('lang="fa" dir="rtl"', response.get_data(as_text=True))
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        with self.client.session_transaction() as session:
            session["admin_id"] = 1
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_all_occasions_have_local_images_and_start_links(self):
        for item in OCCASIONS:
            with self.subTest(occasion=item["slug"]):
                response = self.client.get('/ایده/' + item['url_slug'])
                self.assertEqual(response.status_code, 200)
                start_path = '/شروع/ایده/' + item['url_slug']
                self.assertIn(quote(start_path), response.get_data(as_text=True))
                with self.client.get("/static/images/website/" + item["image"]) as image:
                    self.assertEqual(image.status_code, 200)
                legacy = self.client.get('/occasions/' + item['slug'])
                self.assertEqual((legacy.status_code, unquote(legacy.location)), (301, '/ایده/' + item['url_slug']))
                start = self.client.get(start_path).get_data(as_text=True)
                self.assertIn(item["short"], start)
                self.assertNotIn("https://t.me/BomiaAIBot?start=", start)
        self.assertEqual(self.client.get("/occasions/not-a-category").status_code, 404)

    def test_search_query_is_escaped_and_unknown_filters_fall_back(self):
        response = self.client.get('/ویترین', query_string={'q': '<script>alert("x")</script>', 'group': 'unknown'})
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('<script>alert("x")</script>', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('data-initial-group="all"', html)

    def test_gallery_pairs_filters_and_website_start_links(self):
        gallery = self.client.get('/ویترین').get_data(as_text=True)
        self.assertEqual(len(EXAMPLES), 60)
        self.assertEqual(len({example.result_image for example in EXAMPLES}), 60)
        self.assertEqual(gallery.count('class="comparison-card"'), 60)
        self.assertNotIn('class="comparison-photo"', gallery)
        home = self.client.get('/').get_data(as_text=True)
        self.assertEqual(len(HOME_FEATURED), 6)
        self.assertEqual(home.count('class="comparison-card"'), 6)
        self.assertIn('data-comparison-rotation', home)
        self.assertNotIn('data-comparison-rotation', gallery)
        self.assertNotIn('data-carousel-step', home)
        featured = home.split('id="comparison-featured-grid">', 1)[1].split('</article>', 3)
        for card, label in zip(featured[:3], ('تولد پرنسسی', 'مینیمال و آتلیه‌ای', 'عکاسی محصول')):
            self.assertIn(f'<h3>{label}</h3>', card)
        self.assertIn(quote('/ویترین') + '#before-after', home)
        rotation = home.split('<template data-rotation-catalog>', 1)[1].split('</template>', 1)[0]
        self.assertEqual(rotation.count('<span data-example='), len(EXAMPLES))
        for key, group in GROUP_URL_SLUGS.items():
            path = quote('/ویترین/' + group)
            filtered = self.client.get(path).get_data(as_text=True)
            self.assertEqual(filtered.count('class="comparison-card"'), len(gallery_examples(key)))
            self.assertIn(f'rel="canonical" href="https://bomia.ir{path}"', filtered)
            self.assertIn('name="robots" content="index,follow,max-image-preview:large"', filtered)
        sitemap = self.client.get('/sitemap.xml').get_data(as_text=True)
        for example in EXAMPLES:
            with self.subTest(example=example.slug):
                detail_path = quote('/ویترین/نمونه/' + example.url_slug)
                self.assertIn(detail_path, gallery)
                self.assertIn(f'data-href="{detail_path}"', rotation)
                self.assertIn('https://bomia.ir' + detail_path, sitemap)
                response = self.client.get(detail_path)
                self.assertEqual(response.status_code, 200)
                detail = response.get_data(as_text=True)
                self.assertIn(f'rel="canonical" href="https://bomia.ir{detail_path}"', detail)
                self.assertIn(example.caption, detail)
                for asset in (example.source_image, example.result_image, example.preview_image):
                    path = '/static/' + asset
                    with self.client.get(path) as image:
                        self.assertEqual(image.status_code, 200)
                        self.assertIn(image.mimetype, {'image/webp', 'image/jpeg'})
                    self.assertIn(path, gallery if asset == example.preview_image else detail)
                start_path = '/شروع/' + example.url_slug
                self.assertIn(quote(start_path), detail)
                start = self.client.get(start_path).get_data(as_text=True)
                self.assertNotIn(f'https://t.me/BomiaAIBot?start={example.payload}', start)
                self.assertIn(example.style, start)
        self.app.config['WEBSITE_IMAGE_GENERATION'] = True
        active_gallery = self.client.get('/ویترین/' + GROUP_URL_SLUGS['yalda']).get_data(as_text=True)
        self.assertIn(quote('/ویترین/نمونه/' + EXAMPLES[0].url_slug), active_gallery)
        self.assertNotIn(f'https://t.me/BomiaAIBot?start={EXAMPLES[0].payload}', active_gallery)

    def test_legacy_public_urls_redirect_to_persian_routes(self):
        pairs = {
            '/gallery': '/ویترین',
            '/gallery?example=yalda&utm_source=demo': '/ویترین/عکس-یلدا?utm_source=demo',
            '/start?example=yalda-lamplight': '/شروع/عکس-یلدا-کنار-سفره-انار',
            '/start?occasion=birthday': '/شروع/ایده/عکس-تولد',
            '/about': '/درباره-بومیا',
            '/privacy': '/حریم-خصوصی',
        }
        for old, new in pairs.items():
            with self.subTest(old=old):
                response = self.client.get(old)
                self.assertEqual((response.status_code, unquote(response.location)), (301, new))
                self.assertEqual(self.client.get(response.location).status_code, 200)
        self.assertEqual(self.client.get('/ویترین/unknown').status_code, 404)

    def test_persian_routes_work_with_hosting_raw_path_info(self):
        self.app.wsgi_app = BlogPathMiddleware(self.app.wsgi_app)
        paths = ('/ویترین', '/ویترین/عکس-یلدا', '/ایده/عکس-تولد', '/حریم-خصوصی',
                 '/ویترین/نمونه/عکس-یلدا-کنار-سفره-انار',
                 '/شروع/عکس-یلدا-کنار-سفره-انار')
        for path in paths:
            with self.subTest(path=path):
                encoded = quote(path)
                response = self.client.get(encoded, environ_overrides={'PATH_INFO': encoded})
                self.assertEqual(response.status_code, 200)
        encoded_slash = quote('/ویترین') + '%2F' + quote('عکس-یلدا')
        self.assertEqual(self.client.get(encoded_slash, environ_overrides={'PATH_INFO': encoded_slash}).status_code, 404)

    def test_brand_title_and_official_footer_seal_with_allowed_image_origin(self):
        for path in ('/', '/پرسش-های-متداول', '/درباره-بومیا'):
            response = self.client.get(path)
            html = response.get_data(as_text=True)
            self.assertIn('class="enamad-seal footer-highlight footer-highlight-seal"', html)
            self.assertIn('https://trustseal.enamad.ir/?id=8742197&amp;Code=yd75Neav4s1v4zzDksNsXl8DsgOcYQqM', html)
            self.assertIn('referrerpolicy="origin"', html)
            self.assertIn('https://trustseal.enamad.ir', response.headers['Content-Security-Policy'])
        home = self.client.get('/').get_data(as_text=True)
        self.assertEqual(home.count('class="enamad-seal'), 1)
        self.assertNotIn('برای عکس محصول هم سبک فروشگاهی داریم.', home)
        self.assertNotIn('یک عکس روشن انتخاب کن و سبک یلدایی بومیا را امتحان کن.', home)
        self.assertIn('class="hero-focus" aria-hidden="true"', home)
        self.assertIn('data-hero-motion-toggle hidden', home)
        self.assertIn('data-hero-scene="yalda"', home)
        self.assertIn('data-hero-scene="christmas"', home)
        self.assertNotIn('data-hero-pick', home)
        self.assertNotIn('data-hero-examples', home)
        for asset in ('hero-yalda.webp', 'hero-christmas.webp'):
            with self.client.get('/static/images/website/' + asset) as response:
                self.assertEqual((response.status_code, response.mimetype), (200, 'image/webp'))
        self.assertIn('<title>بومیا | استودیوی آنلاین عکس با هوش مصنوعی</title>', home)
        self.assertIn('itemtype="https://schema.org/WebSite"', home)
        self.assertNotIn('33635555', home)
        self.assertEqual(self.client.get('/33635555.txt').status_code, 404)
        admin = self.client.get('/admin/login')
        self.assertNotIn('trustseal.enamad.ir', admin.headers['Content-Security-Policy'])

    def test_public_alias_redirect_preserves_persian_path_and_query(self):
        path = quote('/شروع') + '?utm_source=example&x=1&x=2'
        result = self.client.get(path, base_url='https://www.bomia.ir')
        self.assertEqual((result.status_code, result.location), (301, 'https://bomia.ir' + path))
        self.assertEqual(self.client.get(path, base_url='https://other.example').status_code, 200)


if __name__ == "__main__":
    unittest.main()
