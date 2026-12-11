import io
import json
import re
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, unquote
from xml.etree import ElementTree

from PIL import Image, PngImagePlugin
from werkzeug.datastructures import FileStorage
from werkzeug.test import EnvironBuilder

from bot_common import BotError, WorkerLock
from bot_menu import CategoryMenu, GOTHIC_STOP_MOTION_TITLE
from codex_images import WIDESCREEN_SIZE
from customer_auth import CustomerAccounts
from gallery_examples import EXAMPLES
from image_requests import REQUEST_TTL, ImageRequests, request_preview
from image_safety import MAX_UPLOAD_BYTES, check_upload
from login_alerts import LoginAlerts
from main import create_app
from studio_thumbnails import studio_comparison, thumbnail_for_style
from telegram_bot import BotService
from tests.test_bot import FakeTelegram, TOKEN
from tests.test_customer_auth import Sms
from tests.test_sep_payments import Gateway, ORIGIN, PACKAGE, SETTINGS
from web_images import STUDIO_MAX_UPLOAD_BYTES, WebImages


def photo():
    stream = io.BytesIO()
    Image.new("RGB", (80, 100), "navy").save(stream, "PNG")
    stream.seek(0)
    return stream


class Generator:
    def __init__(self):
        self.prompts = []
        self.failed = False

    def executable(self):
        return "test-image-generator"

    def generate(self, image, style):
        self.prompts.append(style)
        if self.failed:
            raise BotError("internal error")
        return photo().getvalue()


class WebStudioTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sms, self.gateway, self.telegram, self.generator = Sms(), Gateway(), FakeTelegram(), Generator()
        database = str(Path(folder.name) / "test.sqlite3")
        self.app = create_app({"TESTING": True, "ADMIN_BOOTSTRAP_PASSWORD": "test-password", "DATABASE": database, "BOT_ENVIRONMENT": "website",
                               "SECRET_KEY": "test", "SESSION_COOKIE_SECURE": True, "EXTERNAL_BOT_WORKER": True,
                               "CUSTOMER_SMS_GATEWAY": self.sms, "WEBSITE_IMAGE_GENERATION": True,
                               "IMAGE_GENERATOR": self.generator, "TELEGRAM_CLIENT_FACTORY": self.telegram.factory,
                               "SEP_SETTINGS": SETTINGS, "SEP_GATEWAY": self.gateway})
        self.bot = self.app.extensions["telegram_bot"]
        self.bot.save(TOKEN, "بومیا")
        self.worker = BotService(database, self.telegram.factory)
        self.addCleanup(self.worker.shutdown)
        self.worker.customer_accounts = CustomerAccounts(self.worker)
        safety = self.app.extensions["image_safety"]
        self.assertTrue(safety.save([], safety.settings()["revision"]))
        self.worker.image_requests = ImageRequests(self.worker, safety, self.generator)
        self.web_worker = WebImages(self.worker.image_requests)
        root = self.bot.menu.categories()[0]
        parent = self.bot.menu.categories(parent_id=root["id"])[0]
        self.style = self.bot.menu.save(None, EXAMPLES[0].style, "", "", 0, False, True,
                                        parent_id=parent["id"], generation_prompt="Test approved art direction")
        self.client = self.app.test_client()

    def get(self, path, client=None):
        return (client or self.client).get(path, base_url=ORIGIN)

    def post(self, path, data, client=None):
        return (client or self.client).post(path, data=data, base_url=ORIGIN)

    @staticmethod
    def field(response, name):
        return re.search(fr'name="{name}" value="([^"]+)"', response.get_data(as_text=True))[1]

    def login(self, path="/account/sign-in", phone="09123456789", client=None):
        form = self.get(path, client)
        csrf = self.field(form, "csrf_token")
        sent = self.post("/account/sms", {"phone": phone, "csrf_token": csrf}, client)
        self.assertEqual(sent.status_code, 303)
        return self.post(sent.location, {"code": self.sms.messages[-1][1], "csrf_token": csrf}, client)

    def submit(self, page):
        data = {name: self.field(page, name) for name in ("csrf_token", "job_token")}
        data.update(style=str(self.style), photo=(photo(), "portrait.png"))
        return self.post("/studio/jobs", data)

    def process(self):
        self.web_worker._work(WorkerLock(self.worker.image_requests.generation_lock))

    def test_public_image_flows_do_not_advertise_toman_prices(self):
        routes = ("/", "/شروع", "/ویترین", "/ویترین/نمونه/" + EXAMPLES[0].url_slug)
        with patch.object(self.bot, "sep_payments", None):
            for path in routes:
                with self.subTest(path=path):
                    response = self.get(path)
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn("تومان", response.get_data(as_text=True))
        self.login()
        studio = self.get("/شروع").get_data(as_text=True)
        self.assertIn("data-style-option=", studio)
        self.assertIn("studio-example-preview", studio)
        self.assertIn("هزینهٔ ساخت موفق", studio)
        self.assertNotIn("تومان", studio)

    def test_gothic_stop_motion_is_seeded_once_and_used_for_generation(self):
        menu = CategoryMenu(self.bot.database)
        parent = next(category for category in menu.categories() if category["title"] == "چهره کارتونی")
        styles = [style for style in menu.categories(parent_id=parent["id"])
                  if style["title"] == GOTHIC_STOP_MOTION_TITLE]
        self.assertEqual(len(styles), 1)
        self.style = styles[0]["id"]
        prompt = menu.generation_option(self.style)["generation_prompt"]
        self.assertTrue(prompt.startswith("Output aspect ratio: source\n"))

        self.login()
        page = self.get(f"/شروع?style={self.style}")
        markup = page.get_data(as_text=True)
        self.assertIn(f'data-preview-for="{self.style}"', markup)
        self.assertIn("cartoon-gothic-stop-motion-thumb.webp", markup)
        self.assertIn("cartoon-gothic-stop-motion-after.webp", markup)
        self.assertTrue(self.submit(page).location.startswith("/studio/jobs/"))
        self.process()
        self.assertEqual(self.generator.prompts, [prompt])

    def test_occasion_becomes_a_studio_style_when_admin_saves_its_prompt(self):
        menu = self.bot.menu
        group = menu.save(None, "مناسبت‌ها", "", "", 0, False, True)
        occasion = menu.save(None, "یلدا", "", "", 0, False, True, parent_id=group)
        self.assertEqual(self.worker.menu.keyboard(group)["inline_keyboard"][0][0]["callback_data"],
                         f"category:{occasion}")
        self.assertIsNone(self.worker.menu.generation_option(occasion))
        self.login()
        self.assertNotIn(f'data-style-group="{group}"', self.get("/شروع").get_data(as_text=True))

        with self.client.session_transaction(base_url=ORIGIN) as session:
            session["admin_id"] = 1
        editor = self.get(f"/admin/categories?edit={occasion}")
        prompt = "Use warm lantern light and a pomegranate on a Yalda table."
        saved = self.post("/admin/categories/save", {
            "id": str(occasion), "title": "یلدا", "parent_id": str(group),
            "enabled": "on", "sort_order": "0", "generation_prompt": prompt,
            "csrf_token": self.field(editor, "csrf_token"),
        })
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(self.worker.menu.generation_option(occasion)["generation_prompt"], prompt)

        page = self.get(f"/شروع?style={occasion}")
        markup = page.get_data(as_text=True)
        self.assertIn(f'data-style-group="{group}"', markup)
        self.assertIn(f'data-style-option="{occasion}"', markup)
        self.assertIn(f'<option value="{occasion}" selected', markup)

        data = {name: self.field(page, name) for name in ("csrf_token", "job_token")}
        data.update(style=str(occasion), photo=(photo(), "portrait.png"))
        self.assertTrue(self.post("/studio/jobs", data).location.startswith("/studio/jobs/"))
        self.process()
        self.assertEqual(self.generator.prompts, [prompt])

    def test_telegram_activity_reports_only_successful_web_generation_with_both_photos(self):
        group = -100123456
        alerts = LoginAlerts(self.bot.database, self.telegram.factory(TOKEN), group)
        self.bot.activity_alerts = self.worker.activity_alerts = alerts
        self.app.jinja_env.globals["telegram_activity_alerts_enabled"] = True
        self.login()
        page = self.get("/شروع")
        self.assertIn("studio-upload-privacy", page.get_data(as_text=True))
        stream = io.BytesIO()
        Image.new("RGB", (88, 102), "red").save(stream, "PNG")
        stream.seek(0)
        data = {name: self.field(page, name) for name in ("csrf_token", "job_token")}
        data.update(style=str(self.style), photo=(stream, "portrait.png"))
        job_url = self.post("/studio/jobs", data).location
        self.assertEqual(self.submit(page).location, job_url)
        alerts.deliver_next()
        self.assertFalse(any(data.get("chat_id") == group for _, data in self.telegram.calls))

        self.process()
        alerts.deliver_next()
        self.generator.failed = True
        self.submit(self.get("/شروع"))
        self.process()
        alerts.deliver_next()
        sent = [data for method, data in self.telegram.calls if method == "sendMediaGroup" and data.get("chat_id") == group]
        self.assertEqual(len(sent), 1)
        self.assertIs(sent[0]["protect_content"], False)
        for text in (EXAMPLES[0].style, job_url.rsplit("/", 1)[1], "وب‌سایت", "حساب تلگرام پیوند نخورده است"):
            self.assertIn(text, sent[0]["media"][0]["caption"])
        with Image.open(io.BytesIO(sent[0]["input_photo"].data)) as received:
            self.assertEqual(received.size, (88, 102))
            self.assertGreater(received.getpixel((0, 0))[0], 200)
            self.assertFalse(received.getexif())
        with Image.open(io.BytesIO(sent[0]["result_photo"].data)) as received:
            self.assertGreater(received.getpixel((0, 0))[2], 80)
            self.assertLess(received.getpixel((0, 0))[0], 20)

    def test_sms_user_can_generate_and_download_from_the_original_example(self):
        path = "/شروع/" + EXAMPLES[0].url_slug
        guest = self.get(path)
        markup = guest.get_data(as_text=True)
        self.assertIn(EXAMPLES[0].slug + "-before.webp", markup)
        self.assertIn(EXAMPLES[0].slug + "-after.webp", markup)
        requested = re.search(r'action="(/account/sms\?[^"]+)"', markup)[1].replace("&amp;", "&")
        csrf = self.field(guest, "csrf_token")
        sent = self.post(requested, {"phone": "09123456789", "csrf_token": csrf})
        self.assertEqual(sent.status_code, 303)
        self.assertIn("تغییر شماره یا درخواست کد تازه", self.get(sent.location).get_data(as_text=True))
        signed_in = self.post(sent.location, {"code": self.sms.messages[-1][1], "csrf_token": csrf})
        self.assertEqual(unquote(signed_in.location), path)
        page = self.get(signed_in.location)
        self.assertIn(f'value="{self.style}" selected', page.get_data(as_text=True))
        self.assertIn("۲۰۰ اعتبار", page.get_data(as_text=True))
        queued = self.submit(page)
        self.assertTrue(queued.location.startswith("/studio/jobs/"))
        self.assertEqual(self.submit(page).location, queued.location)
        waiting = self.get(queued.location).get_data(as_text=True)
        self.assertIn("در صف ساخت", waiting)
        self.assertNotIn("data-studio-image-dialog", waiting)
        self.assertIn("ایده‌ها و ترندها", waiting)
        self.assertIn("از گالری اعضا", waiting)
        fragment_url = queued.location + "?fragment=status"
        fragment = self.get(fragment_url)
        self.assertEqual(fragment.headers["Cache-Control"], "no-store")
        self.assertIn('data-studio-state="queued"', fragment.get_data(as_text=True))
        self.assertNotIn('studio-job-discovery', fragment.get_data(as_text=True))
        self.process()
        self.assertEqual(self.generator.prompts, ["Test approved art direction"])
        finished = self.get(queued.location)
        finished_markup = finished.get_data(as_text=True)
        self.assertIn("دانلود تصویر", finished_markup)
        self.assertIn("js/studio.js", finished_markup)
        ready_fragment = self.get(fragment_url).get_data(as_text=True)
        self.assertIn('data-studio-state="ready"', ready_fragment)
        self.assertIn(f'href="{queued.location}/image" data-studio-preview', ready_fragment)
        self.assertIn("data-studio-image-dialog", ready_fragment)
        def requires_file_descriptor(file, _block_size):
            file.fileno()  # The production WSGI wrapper requires a real file descriptor.
            return iter(())

        image_url = queued.location + "/image"
        wrapper = {"wsgi.file_wrapper": requires_file_descriptor}
        for suffix, disposition in (("", "inline"), ("?download=1", "attachment")):
            with self.client.get(image_url + suffix, base_url=ORIGIN, environ_overrides=wrapper) as image:
                self.assertEqual((image.status_code, image.mimetype), (200, "image/webp"))
                self.assertEqual(image.headers["Content-Disposition"], f"{disposition}; filename=bomia.webp")
                self.assertEqual(image.headers["Cache-Control"], "no-store")
                with Image.open(io.BytesIO(image.data)) as decoded:
                    self.assertEqual(decoded.format, "WEBP")
                    decoded.load()
        partial = self.client.get(image_url, base_url=ORIGIN, headers={"Range": "bytes=0-11"}, environ_overrides=wrapper)
        self.assertEqual(partial.status_code, 206)
        self.assertEqual((partial.data[:4], partial.data[8:]), (b"RIFF", b"WEBP"))
        self.assertIn("۱۹۵ اعتبار", self.get(path).get_data(as_text=True))
        self.assertFalse(any(method == "sendPhoto" for method, _ in self.telegram.calls))
        other = self.app.test_client()
        self.login(phone="09120000000", client=other)
        for url in (queued.location, queued.location + "/image", fragment_url):
            self.assertEqual(self.get(url, other).status_code, 404)
            self.assertEqual(self.get(url, self.app.test_client()).status_code, 404)

    def test_failed_image_leaves_credit_untouched(self):
        self.login()
        self.generator.failed = True
        created = self.submit(self.get("/شروع"))
        self.process()
        self.assertIn("اعتباری کم نشد", self.get(created.location).get_data(as_text=True))
        self.assertEqual(self.get(created.location + "/image").status_code, 404)
        self.assertIn("۲۰۰ اعتبار", self.get("/شروع").get_data(as_text=True))

    def test_widescreen_prompt_is_downloaded_at_the_same_ratio(self):
        self.login()
        previous = self.bot.menu.generation_option(self.style)["generation_prompt"]
        self.bot.menu.save_generation_prompt(self.style, "Output aspect ratio: 16:9\nWide composition", previous)
        created = self.submit(self.get("/شروع"))
        landscape = io.BytesIO()
        Image.new("RGB", (1200, 800), "navy").save(landscape, "PNG")
        with patch.object(self.generator, "generate", return_value=landscape.getvalue()):
            self.process()
        page = self.get(created.location).get_data(as_text=True)
        self.assertIn('data-result-frame="wide"', page)
        self.assertIn('width="1536" height="864"', page)
        with self.get(created.location + "/image?download=1") as response:
            self.assertEqual(response.status_code, 200)
            with Image.open(io.BytesIO(response.data)) as result:
                self.assertEqual(result.size, WIDESCREEN_SIZE)
                self.assertLess(result.getpixel((0, 0))[0], 10)

    def test_square_and_source_formats_keep_their_dimensions_on_download_and_preview(self):
        self.login()
        for frame, expected in (("1:1", (1024, 1024)), ("1:1\nOutput size: 1536x1536", (1536, 1536)),
                                ("source", (120, 80))):
            with self.subTest(frame=frame):
                current = self.bot.menu.generation_option(self.style)["generation_prompt"]
                self.bot.menu.save_generation_prompt(self.style, f"Output aspect ratio: {frame}\nEdit the photo.", current)
                source = io.BytesIO()
                Image.new("RGB", (120, 80), "navy").save(source, "PNG")
                source.seek(0)
                form = self.get("/شروع")
                data = {name: self.field(form, name) for name in ("csrf_token", "job_token")}
                data.update(style=str(self.style), photo=(source, "landscape.png"))
                queued = self.post("/studio/jobs", data)
                self.assertEqual(queued.status_code, 303)
                generated = io.BytesIO()
                Image.new("RGB", (1200, 800) if frame == "source" else (1024, 1024), "navy").save(generated, "PNG")
                with patch.object(self.generator, "generate", return_value=generated.getvalue()):
                    self.process()
                page = self.get(queued.location).get_data(as_text=True)
                self.assertIn(f'width="{expected[0]}" height="{expected[1]}"', page)
                self.assertEqual('data-result-frame="wide"' in page, frame == "source")
                with self.get(queued.location + "/image?download=1") as response:
                    self.assertEqual(response.status_code, 200)
                    with Image.open(io.BytesIO(response.data)) as result:
                        self.assertEqual(result.size, expected)
                        self.assertLess(result.getpixel((0, 0))[0], 10)

    def test_all_cinematic_and_art_styles_have_matching_comparisons(self):
        plan = Path(self.app.root_path, "content/cinematic-and-art-styles.json")
        styles = json.loads(plan.read_text(encoding="utf-8"))["styles"]
        self.assertEqual(len(styles), 12)
        self.assertEqual(sum(style["frame"] == "16:9" for style in styles), 5)
        for style in styles:
            with self.subTest(style=style["title"]):
                comparison = studio_comparison(title=style["title"])
                self.assertEqual(comparison.wide, style["frame"] == "16:9")
                for asset in (comparison.before, comparison.after, thumbnail_for_style(style["title"])):
                    with self.get("/static/" + asset) as response:
                        self.assertEqual(response.status_code, 200)
                        with Image.open(io.BytesIO(response.data)) as image:
                            if asset == comparison.after:
                                self.assertEqual(image.size, (960, 540) if comparison.wide else (640, 800))

    def test_search_indexes_only_the_public_studio_landing(self):
        path = "/شروع"
        public_origin = self.app.config["PUBLIC_SITE_URL"]
        canonical = f'<link rel="canonical" href="{public_origin}{quote(path)}">'
        public = self.get(path + "?utm_source=test").get_data(as_text=True)
        self.assertIn('name="robots" content="index,follow,max-image-preview:large"', public)
        self.assertIn(canonical, public)
        self.assertIn("ساخت عکس با هوش مصنوعی آنلاین", public)
        for variant in (path + "?style=1", path + "/" + EXAMPLES[0].url_slug):
            self.assertIn('name="robots" content="noindex,follow"', self.get(variant).get_data(as_text=True))
        self.login()
        signed_in = self.get(path)
        self.assertEqual(signed_in.headers["Cache-Control"], "no-store")
        self.assertIn('name="robots" content="noindex,follow"', signed_in.get_data(as_text=True))
        sitemap = ElementTree.fromstring(self.get("/sitemap.xml").data)
        self.assertEqual([unquote(node.text) for node in sitemap.findall("{*}url/{*}loc")
                          if unquote(node.text).startswith(public_origin + path)], [public_origin + path])

    def test_studio_accepts_an_eight_megabyte_photo_and_rejects_larger_files(self):
        def png_with_metadata(length):
            image = Image.new("RGB", (80, 100), "navy")
            stream = io.BytesIO()
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("Comment", "x" * length)
            image.save(stream, "PNG", pnginfo=metadata)
            stream.seek(0)
            return stream

        self.login()
        page = self.get("/شروع")
        self.assertIn("حداکثر ۸ مگابایت", page.get_data(as_text=True))
        metadata_size = STUDIO_MAX_UPLOAD_BYTES - len(png_with_metadata(0).getvalue())
        data = {name: self.field(page, name) for name in ("csrf_token", "job_token")}
        data["style"] = str(self.style)

        def submit_photo(stream):
            with closing(EnvironBuilder(path="/studio/jobs", method="POST", base_url=ORIGIN,
                                        data={**data, "photo": (stream, "portrait.png")})) as builder:
                environ = builder.get_environ()
                with environ["wsgi.input"]:
                    return self.client.open(environ)

        for length in (STUDIO_MAX_UPLOAD_BYTES + 1, STUDIO_MAX_UPLOAD_BYTES + 64 * 1024):
            with self.subTest(length=length):
                rejected = submit_photo(io.BytesIO(b"x" * length))
                self.assertEqual(rejected.status_code, 303)
                self.assertIn("حداکثر ۸ مگابایت", self.get(rejected.location).get_data(as_text=True))

        exact = png_with_metadata(metadata_size)
        self.assertEqual(len(exact.getvalue()), STUDIO_MAX_UPLOAD_BYTES)
        accepted = submit_photo(exact)
        self.assertTrue(accepted.location.startswith("/studio/jobs/"))

        upload = FileStorage(png_with_metadata(metadata_size), filename="portrait.png")
        self.assertEqual(check_upload(upload, max_upload_bytes=MAX_UPLOAD_BYTES)[0].code, "file_too_large")

    def test_signed_in_pages_share_the_profile_menu_and_sign_out(self):
        self.assertNotIn('class="account-profile"', self.get("/شروع").get_data(as_text=True))
        self.login()
        composer = self.get("/شروع")
        job = self.submit(composer).location
        pending = self.get(job)
        self.process()
        finished = self.get(job)
        csrf = self.field(finished, "csrf_token")
        share = {"action": "share", "csrf_token": csrf}
        job_id = job.rsplit("/", 1)[1]
        self.assertEqual(self.post(f"/community/share/{job_id}", share).status_code, 303)
        post_id = self.app.extensions["community"].shares([job_id])[job_id]

        pages = (self.get("/account"), composer, pending, finished, self.get("/community"), self.get(f"/community/{post_id}"))
        for page in pages:
            html = page.get_data(as_text=True)
            self.assertEqual(html.count('class="account-profile"'), 1)
            self.assertIn('action="/account/sign-out" method="post"', html)
            self.assertIn("js/account.js", html)
        self.assertEqual(self.post("/account/sign-out", {"csrf_token": csrf}).location, "/account/sign-in")
        self.assertEqual(self.get(job).status_code, 404)

    def test_account_history_shows_only_the_owners_recent_jobs_across_sessions(self):
        self.assertEqual(self.get("/account").status_code, 303)
        self.login()
        self.assertIn("هنوز تصویری", self.get("/account").get_data(as_text=True))
        ready_url = self.submit(self.get("/شروع")).location
        self.process()
        queued_url = self.submit(self.get("/شروع")).location

        account = self.get("/account")
        self.assertEqual(account.headers["Cache-Control"], "no-store")
        self.assertEqual(self.post("/account/sign-out", {"csrf_token": self.field(account, "csrf_token")}).status_code, 303)
        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE customer_sms_challenges SET created_at=0")
        self.login()
        history = self.get("/account").get_data(as_text=True)
        self.assertIn('id="recent-images"', history)
        self.assertLess(history.index(queued_url), history.index(ready_url))
        self.assertIn("در صف ساخت", history)
        self.assertNotIn(queued_url + "/image", history)
        self.assertIn(f'src="{ready_url}/image"', history)
        self.assertIn(f'href="{ready_url}/image?download=1"', history)
        self.assertIn('/account#recent-images', self.get(ready_url).get_data(as_text=True))

        other = self.app.test_client()
        self.login(phone="09120000000", client=other)
        other_history = self.get("/account", other).get_data(as_text=True)
        self.assertNotIn(ready_url, other_history)
        self.assertNotIn(queued_url, other_history)
        self.assertEqual(self.get(ready_url + "/image", other).status_code, 404)

        self.generator.failed = True
        self.process()
        stale_job = "a" * 32
        with closing(self.bot._db()) as db, db:
            ready_id = ready_url.rsplit("/", 1)[1]
            db.execute("UPDATE web_image_jobs SET finished_at=1 WHERE id=?", (ready_id,))
            db.execute("""INSERT INTO web_image_jobs (id, account_id, style, prompt, state, image, created_at)
                SELECT ?, account_id, style, prompt, 'queued', ?, 1 FROM web_image_jobs WHERE id=?""",
                       (stale_job, photo().getvalue(), ready_id))
        self.web_worker.kick()
        with closing(self.bot._db()) as db:
            self.assertIsNone(db.execute("SELECT id FROM web_image_jobs WHERE id=?", (stale_job,)).fetchone())
        history = self.get("/account").get_data(as_text=True)
        self.assertIn(ready_url, history)
        self.assertIn(queued_url, history)
        self.assertIn("ناموفق", history)
        self.assertEqual(self.get(ready_url + "/image?download=1").status_code, 200)
        self.assertEqual(self.get(ready_url + "/image", other).status_code, 404)

    def test_account_history_pages_through_older_finished_images(self):
        self.login()
        url = self.submit(self.get("/شروع")).location
        job_id = url.rsplit("/", 1)[1]
        self.process()
        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE web_image_jobs SET created_at=1, finished_at=2 WHERE id=?", (job_id,))
            db.executemany("""INSERT INTO web_image_jobs (id, account_id, style, prompt, state, image, created_at, finished_at)
                SELECT ?, account_id, style, prompt, state, image, ?, ? FROM web_image_jobs WHERE id=?""",
                           [(f"{number:032x}", number, number + 1, job_id) for number in range(3, 15)])
        first_page = self.get("/account").get_data(as_text=True)
        self.assertNotIn(url, first_page)
        self.assertIn('/account?images_page=2#recent-images', first_page)
        second_page = self.get("/account?images_page=2").get_data(as_text=True)
        self.assertIn(f'href="{url}/image?download=1"', second_page)
        self.assertIn('/account#recent-images', second_page)
        self.assertEqual(self.get("/account?images_page=3").status_code, 404)

    def test_job_page_shows_up_to_twelve_other_owned_results_with_private_thumbnails(self):
        self.login()
        url = self.submit(self.get("/شروع")).location
        job_id = url.rsplit("/", 1)[1]
        self.process()
        thumb_source = io.BytesIO()
        Image.new("RGB", (480, 720), "navy").save(thumb_source, "WEBP")
        with closing(self.bot._db()) as db, db:
            db.executemany("""INSERT INTO web_image_jobs (id, account_id, style, prompt, state, image, created_at)
                SELECT ?, account_id, style, prompt, ?, ?, ? FROM web_image_jobs WHERE id=?""",
                           [(f"{n:032x}", "ready", thumb_source.getvalue(), n, job_id) for n in range(1, 15)]
                           + [("f" * 32, "failed", None, 15, job_id)])
        page = self.get(url).get_data(as_text=True)
        self.assertEqual(page.count("/image?thumbnail=1"), 12)
        self.assertNotIn(url + "/image?thumbnail=1", page)
        newest = f"/studio/jobs/{14:032x}/image?thumbnail=1"
        self.assertLess(page.index(newest), page.index(f"/studio/jobs/{3:032x}/image?thumbnail=1"))
        self.assertNotIn(f"/studio/jobs/{2:032x}/image?thumbnail=1", page)
        self.assertNotIn(f"/studio/jobs/{'f' * 32}/image?thumbnail=1", page)
        self.assertIn("/account#recent-images", page)
        self.assertNotIn("studio-job-history-title", self.get(url + "?fragment=status").get_data(as_text=True))
        thumb = self.get(newest)
        self.assertEqual(thumb.headers["Cache-Control"], "no-store")
        with Image.open(io.BytesIO(thumb.data)) as received:
            self.assertEqual(received.size, (240, 360))
        other = self.app.test_client()
        self.login(phone="09120000000", client=other)
        self.assertEqual(self.get(newest, other).status_code, 404)

    def test_community_requires_opt_in_and_supports_likes_comments_and_unsharing(self):
        self.login()
        job = self.submit(self.get("/شروع")).location
        job_id = job.rsplit("/", 1)[1]
        share = f"/community/share/{job_id}"
        csrf = self.field(self.get("/account"), "csrf_token")
        publish = {"action": "share", "csrf_token": csrf}
        self.assertEqual(self.post(share, publish).status_code, 404)
        self.process()
        self.assertIn(f'{job}#share-image', self.get("/account").get_data(as_text=True))
        self.assertIn("تصویر فعلاً خصوصی است", self.get(job).get_data(as_text=True))
        self.assertNotIn("community-card-image", self.get("/community").get_data(as_text=True))

        reader = self.app.test_client()
        self.login(phone="09120000000", client=reader)
        reader_csrf = self.field(self.get("/account", reader), "csrf_token")
        self.assertEqual(self.post(share, {"action": "share", "csrf_token": reader_csrf}, reader).status_code, 404)
        self.assertEqual(self.post(share, {"action": "share"}).status_code, 400)
        for _ in range(2):
            self.assertEqual(self.post(share, publish).status_code, 303)
        post_id = self.app.extensions["community"].shares([job_id])[job_id]
        post = f"/community/{post_id}"
        feed = self.get("/community", reader).get_data(as_text=True)
        self.assertEqual(feed.count(f'id="post-{post_id}"'), 1)
        self.assertNotIn(job_id, feed)
        pending_job = self.submit(self.get("/شروع")).location
        self.assertIn(f'href="{post}"', self.get(pending_job).get_data(as_text=True))
        self.assertNotIn(post_id, self.get(pending_job + "?fragment=status").get_data(as_text=True))
        self.assertIn("مدیریت اشتراک", self.get("/account").get_data(as_text=True))
        self.assertEqual(self.get(job + "/image", reader).status_code, 404)
        self.assertEqual(self.get(post + "/image", self.app.test_client()).status_code, 404)
        with self.get(post + "/image", reader) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["X-Robots-Tag"], "noindex, nofollow")
            with Image.open(io.BytesIO(response.data)) as image:
                self.assertEqual(image.format, "WEBP")
                image.load()

        for _ in range(2):
            liked = self.post(post + "/like", {"csrf_token": reader_csrf, "liked": "1", "from_feed": 1}, reader)
            self.assertEqual(liked.location, f"/community#post-{post_id}")
        reader_feed = self.get("/community", reader).get_data(as_text=True)
        self.assertIn('aria-pressed="true"', reader_feed)
        self.assertIn("۱ پسند", reader_feed)
        self.assertEqual(self.post(post + "/like", {"csrf_token": reader_csrf, "liked": "0"}, reader).status_code, 303)
        self.assertIn("۰ پسند", self.get("/community", reader).get_data(as_text=True))

        body = "عالی <script>hi</script>"
        self.assertEqual(self.post(post + "/comments", {"csrf_token": csrf, "comment": body}).status_code, 303)
        discussion = self.get(post, reader).get_data(as_text=True)
        self.assertIn("عالی &lt;script&gt;hi&lt;/script&gt;", discussion)
        self.assertNotIn(body, discussion)
        self.assertEqual(self.post(post + "/comments/1/remove", {"csrf_token": reader_csrf}, reader).status_code, 404)
        self.assertEqual(self.post(post + "/comments", {"csrf_token": reader_csrf, "comment": "نور خیلی خوبه"}, reader).status_code, 303)
        self.assertIn("نور خیلی خوبه", self.get(post).get_data(as_text=True))
        self.assertEqual(self.post(post + "/comments/2/remove", {"csrf_token": reader_csrf}, reader).status_code, 303)
        self.assertNotIn("نور خیلی خوبه", self.get(post).get_data(as_text=True))

        self.assertEqual(self.post(share, {"action": "unshare", "csrf_token": reader_csrf}, reader).status_code, 404)
        self.assertEqual(self.post(share, {"action": "unshare", "csrf_token": csrf}).status_code, 303)
        self.assertNotIn(post_id, self.get("/community", reader).get_data(as_text=True))
        self.assertEqual(self.get(post, reader).status_code, 404)
        self.assertEqual(self.get(post + "/image", reader).status_code, 404)
        self.assertEqual(self.post(post + "/comments", {"csrf_token": reader_csrf, "comment": "سلام"}, reader).status_code, 404)
        self.assertEqual(self.get(job + "/image").status_code, 200)
        self.assertEqual(self.post(share, publish).status_code, 303)
        self.assertIn("عالی &lt;script&gt;hi&lt;/script&gt;", self.get(post, reader).get_data(as_text=True))

    def test_admin_directory_combines_website_and_telegram_accounts(self):
        self.login(phone="09123456789")
        bot_id = self.bot.status()["bot_id"]
        for chat_id in (7, 8):
            self.bot.audience.record(bot_id, {"chat": {"type": "private", "id": chat_id}}, starting=True)
        self.bot.audience.record(42, {"chat": {"type": "private", "id": 9}}, starting=True)
        self.login(phone="09123456780", client=self.app.test_client())
        with closing(self.bot._db()) as db, db:
            linked = db.execute("SELECT * FROM customer_accounts WHERE phone='09123456780'").fetchone()
            CustomerAccounts.bind_telegram(db, linked, None, (bot_id, 8))
            site = db.execute("SELECT id FROM customer_accounts WHERE phone='09123456789'").fetchone()["id"]
        job = self.submit(self.get("/شروع")).location.rsplit("/", 1)[1]
        self.process()

        admin = self.app.test_client()
        with admin.session_transaction(base_url=ORIGIN) as session:
            session["admin_id"] = 1
        path = "/admin/users"
        snapshot = self.get(path + "/snapshot", admin).get_json()
        self.assertEqual(snapshot["stats"]["total"], 3)
        self.assertEqual(snapshot["stats"]["reachable"], 2)
        self.assertEqual({row["source"] for row in snapshot["directory"]["rows"]}, {"telegram", "web", "linked"})
        site_row = next(row for row in snapshot["directory"]["rows"] if row["source"] == "web")
        self.assertEqual(site_row["account_id"], site)
        self.assertEqual(site_row["credit_balance"], 195)
        self.assertIsNone(site_row["message_url"])
        self.assertIsNone(site_row["delete_url"])
        self.assertIn(site_row["images_url"], self.get(path, admin).get_data(as_text=True))
        current = self.get(path + "/snapshot?today=1", admin).get_json()
        self.assertEqual(current["directory"]["total"], 3)
        result = self.get(path + "/snapshot?q=۰۹۱۲۳۴۵۶۷۸۰", admin).get_json()["directory"]["rows"]
        self.assertEqual([(row["source"], row["chat_id"]) for row in result], [("linked", 8)])

        image_url = site_row["images_url"] + "/web/" + job
        self.assertIn(image_url, self.get(site_row["images_url"], admin).get_data(as_text=True))
        self.assertEqual(self.get(image_url, self.client).status_code, 302)
        image = self.get(image_url, admin)
        self.assertEqual((image.status_code, image.mimetype, image.headers["Cache-Control"]), (200, "image/webp", "no-store"))
        self.assertEqual(self.get(f"{path}/website/{linked['id']}/images/web/{job}", admin).status_code, 404)

        website_credits = site_row["credits_url"]
        self.assertIn(website_credits, self.get(path, admin).get_data(as_text=True))
        self.assertEqual(self.get(website_credits).status_code, 302)
        grant_form = self.get(website_credits, admin)
        fields = {name: self.field(grant_form, name) for name in ("csrf_token", "bot_id", "wallet_chat_id", "reference")}
        fields.update(amount="۳۵", note="آزمایش افزایش اعتبار")
        for _ in range(2):
            self.assertEqual(self.post(website_credits, fields, admin).status_code, 302)
        self.assertEqual(self.web_worker.balance(site), 230)
        self.assertIn(fields["note"], self.get(website_credits, admin).get_data(as_text=True))
        self.assertEqual(self.post(website_credits, fields | {"wallet_chat_id": "80"}, admin).status_code, 409)

        with closing(self.bot._db()) as db, db:
            account = db.execute("SELECT * FROM customer_accounts WHERE id=?", (site,)).fetchone()
            CustomerAccounts.bind_telegram(db, account, None, (bot_id, 7))
        self.assertEqual(self.post(website_credits, fields, admin).status_code, 400)
        self.assertEqual(self.bot.audience.user(bot_id, 7)["credit_balance"], 235)

    def test_admin_archive_keeps_only_finished_results_for_the_selected_user_after_pruning(self):
        self.login()
        web_job = self.submit(self.get("/شروع")).location.rsplit("/", 1)[1]
        self.process()
        bot_id = self.bot.status()["bot_id"]
        for chat_id in (7, 8):
            self.bot.audience.record(bot_id, {"chat": {"type": "private", "id": chat_id}}, starting=True)
        telegram_id, expired_id, pending_id, other_id = (digit * 32 for digit in "1234")
        stamp = time.time()
        preview = request_preview(photo().getvalue())
        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE customer_accounts SET bot_id=?, chat_id=7", (bot_id,))
            db.executemany("""INSERT INTO bot_image_requests
                (id, bot_id, chat_id, message_id, category_id, title, prompt, state, created_at, result_preview)
                VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?)""", [
                (telegram_id, bot_id, 7, 1, self.style, "Telegram result", "delivered", stamp, preview),
                (expired_id, bot_id, 7, 2, self.style, "Expired", "delivered", stamp - REQUEST_TTL - 1, preview),
                (pending_id, bot_id, 7, 3, self.style, "Unapproved", "output", stamp, preview),
                (other_id, bot_id, 8, 4, self.style, "Other user", "delivered", stamp, preview),
            ])
        path = "/admin/users/7/images"
        telegram_link = f"{path}/telegram/{telegram_id}"
        web_link = f"{path}/web/{web_job}"
        for url in (path, telegram_link, web_link):
            self.assertEqual(self.get(url).status_code, 302)  # A customer session grants no admin access.

        admin = self.app.test_client()
        with admin.session_transaction(base_url=ORIGIN) as session:
            session["admin_id"] = 1
        self.assertIn(f'href="{path}"', self.get("/admin/users", admin).get_data(as_text=True))
        rows = self.get("/admin/users/snapshot", admin).get_json()["directory"]["rows"]
        self.assertIn(path, [row["images_url"] for row in rows])
        listing = self.get(path, admin).get_data(as_text=True)
        self.assertIn(telegram_link, listing)
        self.assertIn(web_link, listing)
        self.assertIn(expired_id, listing)
        self.assertNotIn(pending_id, listing)
        self.assertNotIn(other_id, listing)
        for link in (telegram_link, web_link):
            image = self.get(link, admin)
            self.assertEqual((image.status_code, image.mimetype), (200, "image/webp"))
            self.assertEqual(image.headers["Cache-Control"], "no-store")
            self.assertEqual(self.get(link.replace("/7/", "/8/"), admin).status_code, 404)
        self.assertEqual(self.get(f"{path}/telegram/{expired_id}", admin).status_code, 200)
        self.assertEqual(self.get(f"{path}/telegram/{pending_id}", admin).status_code, 404)
        with closing(self.bot._db()) as db, db:
            db.execute("UPDATE bot_image_requests SET created_at=1 WHERE id=?", (telegram_id,))
            db.execute("UPDATE web_image_jobs SET finished_at=1 WHERE id=?", (web_job,))
            self.worker.image_requests._prune(db)
        self.web_worker.kick()
        with closing(self.bot._db()) as db:
            self.assertIsNone(db.execute("SELECT id FROM bot_image_requests WHERE id=?", (telegram_id,)).fetchone())
            self.assertIsNotNone(db.execute("SELECT id FROM web_image_jobs WHERE id=?", (web_job,)).fetchone())
        self.assertEqual(self.get(f"/studio/jobs/{web_job}/image").status_code, 200)
        self.assertEqual(self.get(telegram_link, admin).status_code, 200)
        self.assertEqual(self.get(web_link, admin).status_code, 200)

        plan = self.bot.audience.deletion_preview(bot_id, 7)
        self.bot.audience.delete_users(bot_id, plan["fingerprint"], 7)
        self.bot.audience.record(bot_id, {"chat": {"type": "private", "id": 7}}, starting=True)
        self.assertEqual(self.get(telegram_link, admin).status_code, 404)
        self.assertEqual(self.get(web_link, admin).status_code, 404)

    def test_start_showcase_uses_the_selected_style_and_keeps_the_linked_example(self):
        self.login()
        parent_id = self.bot.menu.category(self.style)["parent_id"]
        unillustrated = self.bot.menu.save(None, "آزمایشی", "", "", 0, False, True,
                                           parent_id=parent_id, generation_prompt="Test art direction")
        illustrated = self.bot.menu.save(None, "مینیمال و آتلیه‌ای", "", "", 0, False, True,
                                         parent_id=parent_id, generation_prompt="Test art direction")
        princess = self.bot.menu.save(None, "تولد پرنسسی", "", "", 0, False, True,
                                      parent_id=parent_id, generation_prompt="Test art direction")
        linked = EXAMPLES[3]
        path = "/شروع/" + linked.url_slug
        alternate = self.get(path).get_data(as_text=True)
        self.assertIn(f'id="studio-showcase-title">{linked.title}', alternate)
        self.assertIn(f'{linked.slug}-before.webp', alternate)
        asset = "/static/images/style-thumbnails/birthday-minimal.webp"
        self.assertIn(f'src="{asset}?v=birthday-framing-1"', alternate)
        self.assertIn(f'data-preview-for="{illustrated}"', alternate)
        with self.get(asset) as thumbnail:
            self.assertEqual((thumbnail.status_code, thumbnail.mimetype), (200, "image/webp"))
        minimal = self.get(f"/شروع?style={illustrated}").get_data(as_text=True)
        self.assertIn('src="/static/images/comparisons/birthday-amber-before.webp"', minimal)
        self.assertIn('src="/static/images/style-thumbnails/birthday-minimal-after.webp"', minimal)

        ordinary = self.get(f"/شروع?style={self.style}").get_data(as_text=True)
        self.assertIn(f'id="studio-showcase-title">{EXAMPLES[0].title}', ordinary)
        self.assertIn('data-showcase-empty role="status" hidden', ordinary)

        missing = self.get(f"{path}?style={unillustrated}").get_data(as_text=True)
        self.assertIn('id="studio-showcase-title">آزمایشی', missing)
        self.assertIn('data-showcase-pair hidden', missing)
        self.assertIn('data-showcase-empty role="status">', missing)
        self.assertIn('class="studio-style-thumbnail-placeholder"', missing)

        birthday = self.get(f"/شروع?style={princess}").get_data(as_text=True)
        new_pair_image = "/static/images/style-thumbnails/birthday-princess-after.webp"
        self.assertIn(f'data-after-src="{new_pair_image}"', birthday)
        self.assertIn(f'src="{new_pair_image}"', birthday)
        self.assertIn('birthday-lilac-before.webp', birthday)
        footer = birthday.split('class="studio-preview-actions">', 1)[1].split("</div>", 1)[0]
        self.assertIn('data-preview-close>برگشت</button>', footer)
        self.assertEqual(footer.count("<svg"), 1)
        self.assertIn('data-preview-photos data-state="loading"', birthday)

    def test_website_purchase_and_result_follow_a_later_telegram_link(self):
        self.login()
        image_job = self.submit(self.get("/شروع")).location
        self.process()
        credits = self.get("/payments/credits")
        self.assertEqual(credits.status_code, 200)
        csrf = self.field(credits, "csrf_token")
        checkout = self.post("/payments/credits", {"csrf_token": csrf, "package": PACKAGE.id,
                                                  "order": self.field(credits, "order")})
        self.assertEqual(checkout.status_code, 200)
        order, callback = self.gateway.tokens[-1]
        self.assertEqual(order["bot_id"], 0)

        job_id = image_job.rsplit("/", 1)[1]
        self.assertEqual(self.post(f"/community/share/{job_id}", {"action": "share", "csrf_token": csrf}).status_code, 303)
        community = self.app.extensions["community"]
        post_id = community.shares([job_id])[job_id]
        post = f"/community/{post_id}"
        self.post(post + "/like", {"liked": "1", "csrf_token": csrf})
        self.post(post + "/comments", {"comment": "نظر قبل از اتصال حساب", "csrf_token": csrf})
        bot_id = int(TOKEN.split(":")[0])
        with closing(self.bot._db()) as db, db:
            target = db.execute("INSERT INTO customer_accounts(bot_id, chat_id) VALUES (?, 123)", (bot_id,)).lastrowid
        self.assertTrue(community.like(post_id, target, True))

        landing = self.post("/account/telegram", {"csrf_token": csrf})
        token = landing.location.rsplit("/", 1)[1]
        client = self.telegram.factory(TOKEN)
        chat = {"type": "private", "id": 123}
        self.worker._reply(client, {"message": {"text": "/start acct_" + token, "chat": chat}})
        self.worker._reply(client, {"callback_query": {"id": "test", "data": "acct:" + token,
                                                       "from": {"id": 123}, "message": {"chat": chat}}})
        self.assertEqual(self.post(landing.location, {"csrf_token": csrf}).location, "/account")
        self.assertEqual(self.get(image_job + "/image").status_code, 200)
        discussion = self.get(post).get_data(as_text=True)
        self.assertIn("مدیریت اشتراک", discussion)
        self.assertIn('aria-pressed="true"', discussion)
        self.assertIn("۱ پسند", discussion)
        self.assertIn("نظر قبل از اتصال حساب", discussion)
        self.assertTrue(community.detail(target, post_id, 1, 0)[1][0]["mine"])
        response = self.post(callback.removeprefix(ORIGIN), {"Status": 2, "State": "OK", "Token": "sep-token-1",
            "RefNum": "website-payment", "ResNum": order["res_num"], "TerminalId": SETTINGS.terminal_id,
            "Amount": PACKAGE.amount_rials}, self.app.test_client())
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.bot.audience.user(bot_id, 123)["credit_balance"], 200 + PACKAGE.credits)
        with closing(self.bot._db()) as db:
            self.assertEqual(db.execute("SELECT bot_id, chat_id FROM sep_orders WHERE id=?", (order["id"],)).fetchone()[0],
                             bot_id)
