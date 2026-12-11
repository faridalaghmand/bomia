import io
import json
import unittest
from email.parser import BytesParser
from email.policy import default
from unittest.mock import patch

from PIL import Image

import test_menu
from category_images import IMAGE_NAME, MAX_IMAGE_BYTES, PhotoUpload
from bot_menu import CategoryMenu
from telegram_bot import BotError, TelegramClient


def sample_image():
    output = io.BytesIO()
    Image.new("RGBA", (320, 220), (120, 65, 170, 120)).save(output, "PNG")
    output.seek(0)
    return output


class CategoryImageTests(unittest.TestCase):
    setUp = test_menu.CategoryMenuTests.setUp
    tearDown = test_menu.CategoryMenuTests.tearDown
    authenticate = test_menu.CategoryMenuTests.authenticate
    callback = test_menu.CategoryMenuTests.callback
    save = test_menu.CategoryMenuTests.save

    def post_image(self, category, image=None, **changes):
        data = dict(csrf_token="test-csrf", id=category["id"], title=category["title"],
                    parent_id=category["parent_id"] or "", sort_order="1", enabled="on")
        data.update(changes)
        if image is not None:
            data["image"] = (image, "../../pretend.svg")
        response = self.client.post("/admin/categories/save", data=data, content_type="multipart/form-data")
        # Close the test builder's spooled request body even when a 413 rejects it before parsing.
        response.request.input_stream.close()
        if image is not None:
            image.close()
        return response

    def upload(self):
        self.authenticate()
        root = self.bot.menu.categories()[0]
        child = self.bot.menu.categories(parent_id=root["id"])[0]
        self.assertEqual(self.post_image(child, sample_image()).status_code, 302)
        return self.bot.menu.category(child["id"])

    def test_upload_normalizes_image_and_private_preview_requires_login(self):
        category = self.upload()
        name = category["image_file"]
        self.assertRegex(name, IMAGE_NAME)
        self.assertEqual(category["image_url"], "")
        data = self.bot.images.photo(name).data
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(image.size, (320, 220))
            self.assertFalse(image.getexif())
        url = "/admin/categories/images/" + name
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/jpeg")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.data, data)
        response.close()
        self.assertEqual(self.app.test_client().get(url).status_code, 302)
        for invalid in ("preview.jpg", "0" * 32 + ".jpg", "../secret.key"):
            self.assertEqual(self.client.get("/admin/categories/images/" + invalid).status_code, 404)
        self.assertEqual(self.client.get("/static/category-images/" + name).status_code, 404)
        html = self.client.get("/admin/categories", query_string={"edit":category["id"]}).get_data(as_text=True)
        self.assertIn('enctype="multipart/form-data"', html)
        self.assertIn('name="image"', html)
        self.assertIn(url, html)

    def test_invalid_oversized_and_failed_edits_keep_existing_image(self):
        category = self.upload()
        original = category["image_file"]
        for data in (b"not an image", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', b"x" * (MAX_IMAGE_BYTES + 1)):
            response = self.post_image(category, io.BytesIO(data))
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.bot.menu.category(category["id"])["image_file"], original)
        response = self.post_image(category, sample_image(), title="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(self.bot.images.directory.iterdir()), [self.bot.images.path(original)])
        self.assertEqual(self.post_image(category, io.BytesIO(b"x" * (9 * 1024 * 1024))).status_code, 413)
        self.assertEqual(self.client.post("/admin/categories/intro", data={"intro":"x" * 70000}).status_code, 413)

    def test_preserve_replace_and_remove_do_not_delete_shared_assets(self):
        category = self.upload()
        first = category["image_file"]
        self.assertEqual(self.post_image(category).status_code, 302)
        self.assertEqual(self.bot.menu.category(category["id"])["image_file"], first)
        self.assertEqual(self.post_image(category, sample_image()).status_code, 302)
        second = self.bot.menu.category(category["id"])["image_file"]
        self.assertNotEqual(first, second)
        self.assertTrue(self.bot.images.path(first).exists())
        self.assertEqual(self.post_image(category, remove_image="on").status_code, 302)
        self.assertEqual(self.bot.menu.category(category["id"])["image_file"], "")
        self.assertTrue(self.bot.images.path(second).exists())

    def test_uploaded_photo_precedes_final_choices_with_back_and_keeps_history(self):
        category = self.upload()
        self.fake.calls.clear()
        self.callback(f"category:{category['id']}")
        method, payload = self.fake.calls[-1]
        self.assertEqual(method, "sendPhoto")
        self.assertIsInstance(payload["photo"], PhotoUpload)
        self.assertIn(category["title"], payload["caption"])
        buttons = payload["reply_markup"]["inline_keyboard"]
        leaf = self.bot.menu.categories(parent_id=category["id"])[0]
        self.assertIn(f"category:{leaf['id']}", str(buttons))
        self.assertEqual(buttons[-1][0]["callback_data"], f"category:{category['parent_id']}")
        self.save(category_id=category["id"], parent_id=category["parent_id"], response_text="آ" * 1500)
        self.fake.calls.clear()
        self.callback(f"category:{category['id']}")
        self.assertEqual([method for method,_ in self.fake.calls if method in {"sendPhoto", "sendMessage"}],
                         ["sendPhoto", "sendMessage"])
        self.assertIn("reply_markup", self.fake.calls[-1][1])
        self.assertFalse(any(method.startswith("editMessage") or method=="deleteMessage" for method,_ in self.fake.calls))

    def test_root_back_sends_current_welcome_and_missing_photo_falls_back_to_text(self):
        self.assertEqual(self.bot.menu.keyboard()["inline_keyboard"][-1][0]["callback_data"], "menu:welcome")
        self.bot.save_messages("معرفی", "خوش آمدید به بومیا")
        self.callback("menu:welcome")
        self.assertEqual(self.fake.calls[-1], ("sendMessage", {"chat_id":7,"text":"خوش آمدید به بومیا","reply_markup":self.bot.menu.welcome_keyboard()}))
        category = self.upload()
        self.bot.images.path(category["image_file"]).unlink()
        self.callback(f"category:{category['id']}")
        self.assertEqual(self.fake.calls[-1][0], "sendMessage")
        self.assertIn(category["title"], self.fake.calls[-1][1]["text"])

    def test_telegram_multipart_contains_binary_caption_and_json_buttons(self):
        photo = PhotoUpload(b"\xff\xd8binary-photo\xff\xd9")
        markup = {"inline_keyboard":[[{"text":"بازگشت","callback_data":"menu:home"}]]}
        with patch("telegram_bot.urlopen", return_value=io.BytesIO(b'{"ok":true,"result":{"message_id":1}}')) as send:
            result = TelegramClient("test-only").call("sendPhoto", chat_id=7, photo=photo, caption="تصویر بومیا", reply_markup=markup)
        self.assertEqual(result["message_id"], 1)
        request = send.call_args.args[0]
        message = BytesParser(policy=default).parsebytes(
            ("Content-Type: " + request.get_header("Content-type") + "\r\nMIME-Version: 1.0\r\n\r\n").encode() + request.data)
        parts = {part.get_param("name", header="content-disposition"):part for part in message.iter_parts()}
        self.assertEqual(parts["photo"].get_payload(decode=True), photo.data)
        self.assertEqual(parts["photo"].get_content_type(), "image/jpeg")
        self.assertEqual(parts["caption"].get_payload(decode=True).decode(), "تصویر بومیا")
        self.assertEqual(json.loads(parts["reply_markup"].get_payload(decode=True)), markup)
        self.assertEqual(parts["chat_id"].get_payload(decode=True), b"7")

    def post_menu_image(self, category_id, image=None, **changes):
        data = dict(csrf_token="test-csrf", category_id=category_id, action="save")
        data.update(changes)
        if image is not None:
            data["image"] = (image, "collage.png")
        response = self.client.post('/admin/categories/menu-image', data=data,
                                    headers={"Accept":"application/json"}, content_type='multipart/form-data')
        response.request.input_stream.close()
        if image is not None:
            image.close()
        return response

    def test_selected_menu_image_upload_needs_no_new_title_and_preserves_all_options(self):
        self.authenticate()
        root = self.bot.menu.categories()[0]
        child = self.bot.menu.categories(parent_id=root["id"])[0]
        before = self.bot.menu.all_categories()
        # More than the normal 64 KB form limit, while still a valid image.
        image = io.BytesIO(sample_image().getvalue() + b"\0" * 100_000)
        response = self.post_menu_image(child["id"], image)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["ok"])
        current = self.bot.menu.category(child["id"])
        self.assertRegex(current["image_file"], IMAGE_NAME)
        self.assertEqual(response.json["category"]["image_file"], current["image_file"])
        # A fresh database reader and page render must see the committed image.
        reopened = CategoryMenu(self.bot.database)
        self.assertEqual(reopened.category(child["id"])["image_file"], current["image_file"])
        page = self.client.get('/admin/categories', query_string={"parent":child["id"]})
        self.assertIn(current["image_file"], page.get_data(as_text=True))
        self.assertTrue(self.bot.images.path(current["image_file"]).is_file())
        self.assertEqual(len(before), len(self.bot.menu.all_categories()))
        self.assertEqual({key:value for key,value in child.items() if key not in {"image_file","image_url"}},
                         {key:value for key,value in current.items() if key not in {"image_file","image_url"}})
        self.callback(f"category:{child['id']}")
        method, payload = self.fake.calls[-1]
        self.assertEqual(method, "sendPhoto")
        self.assertIsInstance(payload["photo"], PhotoUpload)
        leaf = self.bot.menu.categories(parent_id=child["id"])[0]
        self.assertIn(f"category:{leaf['id']}", str(payload["reply_markup"]))
        self.assertIn(b'data-menu-image-form', self.client.get('/admin/categories').data)

    def test_selected_menu_image_validation_and_removal_are_scoped(self):
        category = self.upload()
        original = category["image_file"]
        for target, image in ((category["id"], None), (category["id"], io.BytesIO(b"invalid")), (999999, sample_image())):
            response = self.post_menu_image(target, image)
            self.assertEqual(response.status_code, 400)
            self.assertFalse(response.json["ok"])
        response = self.post_menu_image(category["id"], io.BytesIO(b"x" * (9 * 1024 * 1024)))
        self.assertEqual(response.status_code, 413)
        self.assertFalse(response.json["ok"])
        self.assertEqual(self.bot.menu.category(category["id"])["image_file"], original)
        self.assertEqual(self.post_menu_image(category["id"], action="remove").status_code, 200)
        self.assertEqual(self.bot.menu.category(category["id"])["image_file"], "")
        self.assertTrue(self.bot.images.path(original).exists())

    def test_selected_menu_image_requires_auth_and_cleans_failed_upload(self):
        category = self.upload()
        files = set(self.bot.images.directory.iterdir())
        with patch.object(self.bot.menu, 'save_image', side_effect=BotError('دسته حذف شده است.')):
            self.assertEqual(self.post_menu_image(category["id"], sample_image()).status_code, 400)
        self.assertEqual(set(self.bot.images.directory.iterdir()), files)
        self.assertEqual(self.client.post('/admin/categories/menu-image', data={"category_id":category["id"]}).status_code, 400)
        anonymous = self.app.test_client()
        with anonymous.session_transaction() as session:
            session["csrf_token"] = "test-csrf"
        self.assertEqual(anonymous.post('/admin/categories/menu-image', data={"csrf_token":"test-csrf","category_id":category["id"]}).status_code, 302)

    def test_menu_image_json_errors_distinguish_expired_form_and_expired_login(self):
        self.authenticate()
        headers = {"Accept":"application/json"}
        expired_form = self.client.post('/admin/categories/menu-image', data={"csrf_token":"wrong"}, headers=headers)
        self.assertEqual(expired_form.status_code, 400)
        self.assertFalse(expired_form.json["ok"])
        self.assertIn("فرم منقضی", expired_form.json["message"])
        anonymous = self.app.test_client()
        with anonymous.session_transaction() as session:
            session["csrf_token"] = "test-csrf"
        expired_login = anonymous.post('/admin/categories/menu-image', data={"csrf_token":"test-csrf"}, headers=headers)
        self.assertEqual(expired_login.status_code, 401)
        self.assertFalse(expired_login.json["ok"])
        self.assertIn("نشست شما پایان یافته", expired_login.json["message"])
