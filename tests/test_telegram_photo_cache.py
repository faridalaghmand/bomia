import sqlite3
import unittest
from unittest.mock import patch

import test_category_images as image_tests
import test_menu
from category_images import CategoryImages, PhotoUpload
from telegram_bot import BotError


class PhotoClient:
    def __init__(self):
        self.calls = []
        self.reject = None
        self.result = {"message_id":1, "photo":[
            {"file_id":"large-photo-id", "width":1200, "height":800, "file_size":50000},
            {"file_id":"small-photo-id", "width":90, "height":60, "file_size":1000},
        ]}

    def call(self, method, **payload):
        self.calls.append((method, payload))
        if self.reject:
            error = self.reject(payload)
            if error:
                raise error
        return self.result


class TelegramPhotoCacheTests(unittest.TestCase):
    setUp = test_menu.CategoryMenuTests.setUp
    tearDown = test_menu.CategoryMenuTests.tearDown
    authenticate = test_menu.CategoryMenuTests.authenticate
    save = test_menu.CategoryMenuTests.save
    callback = test_menu.CategoryMenuTests.callback
    post_image = image_tests.CategoryImageTests.post_image
    upload = image_tests.CategoryImageTests.upload

    def test_first_upload_then_reuse_largest_id_across_users_and_restart(self):
        category = self.upload()
        client = PhotoClient()
        self.bot._menu_callback(client, {"id":"one", "data":f"category:{category['id']}", "from":{"id":7},
                                       "message":{"message_id":1,"chat":{"id":7,"type":"private"}}}, 123)
        self.assertEqual(client.calls[-2], ('sendChatAction', {'chat_id': 7, 'action': 'upload_photo'}))
        self.assertIsInstance(client.calls[-1][1]["photo"], PhotoUpload)
        # Re-open the cache as on Flask restart; no file bytes should be read.
        self.bot.images = CategoryImages(self.bot.database)
        with patch.object(self.bot.images, 'photo', side_effect=AssertionError('Must not re-read cached image')):
            self.bot._menu_callback(client, {"id":"two", "data":f"category:{category['id']}", "from":{"id":8},
                                           "message":{"message_id":2,"chat":{"id":8,"type":"private"}}}, 123)
        self.assertEqual(client.calls[-1][1]["photo"], "large-photo-id")
        self.assertEqual(client.calls[-1][1]["chat_id"], 8)
        self.assertFalse(any(method.startswith('editMessage') or method=='deleteMessage' for method,_ in client.calls))

    def test_cache_is_scoped_to_bot_and_replacing_image_uses_new_upload(self):
        category = self.upload()
        client = PhotoClient()
        images, name = self.bot.images, category["image_file"]
        for bot_id in (123, 456, 123):
            images.send_photo(client, bot_id, name, chat_id=7)
        self.assertIsInstance(client.calls[0][1]["photo"], PhotoUpload)
        self.assertIsInstance(client.calls[1][1]["photo"], PhotoUpload)
        self.assertEqual(client.calls[2][1]["photo"], "large-photo-id")
        self.assertEqual(self.post_image(category, image_tests.sample_image()).status_code, 302)
        new_name = self.bot.menu.category(category["id"])["image_file"]
        self.assertNotEqual(new_name, name)
        images.send_photo(client, 123, new_name, chat_id=7)
        self.assertIsInstance(client.calls[-1][1]["photo"], PhotoUpload)

    def test_rejected_cached_id_reuploads_once_and_refreshes_cache(self):
        category = self.upload()
        images, name, client = self.bot.images, category["image_file"], PhotoClient()
        images.send_photo(client, 123, name, chat_id=7)
        client.calls.clear()
        client.reject = lambda payload: BotError('Invalid file id',400) if payload['photo']=='large-photo-id' else None
        client.result = {"photo":[{"file_id":"replacement-id","width":800,"height":600}]}
        images.send_photo(client, 123, name, chat_id=7, caption='fresh caption')
        self.assertEqual(len(client.calls),2)
        self.assertEqual(client.calls[0][1]["photo"], 'large-photo-id')
        self.assertIsInstance(client.calls[1][1]["photo"], PhotoUpload)
        self.assertEqual(client.calls[1][1]["caption"], 'fresh caption')
        images.send_photo(client, 123, name, chat_id=7)
        self.assertEqual(client.calls[-1][1]["photo"], 'replacement-id')

    def test_failed_sends_do_not_retry_or_evict_valid_cached_photo(self):
        category = self.upload()
        images, name, client = self.bot.images, category["image_file"], PhotoClient()
        images.send_photo(client, 123, name, chat_id=7)
        for code in (0, 403, 429, 500):
            client.calls.clear()
            client.reject = lambda payload, code=code: BotError('send failed',code)
            with self.subTest(code=code), self.assertRaises(BotError):
                images.send_photo(client,123,name,chat_id=7)
            self.assertEqual(len(client.calls),1)
            self.assertEqual(client.calls[0][1]['photo'],'large-photo-id')
        client.reject = None
        images.send_photo(client,123,name,chat_id=7)
        self.assertEqual(client.calls[-1][1]['photo'],'large-photo-id')

    def test_cached_photo_keeps_current_caption_buttons_and_long_description(self):
        category = self.upload()
        client = PhotoClient()
        query = {"id":"one", "data":f"category:{category['id']}", "from":{"id":7},
                 "message":{"message_id":1,"chat":{"id":7,"type":"private"}}}
        self.bot._menu_callback(client,query,123)
        self.save(category_id=category["id"], parent_id=category["parent_id"], response_text='توضیح تازه')
        self.bot._menu_callback(client,query,123)
        self.assertEqual(client.calls[-1][1]['photo'],'large-photo-id')
        self.assertIn('توضیح تازه',client.calls[-1][1]['caption'])
        self.assertEqual(client.calls[-1][1]['reply_markup'],self.bot.menu.category_keyboard(category))
        self.save(category_id=category["id"], parent_id=category["parent_id"], response_text='آ'*1500)
        client.calls.clear()
        self.bot._menu_callback(client,query,123)
        replies = [(method, payload) for method, payload in client.calls if method != 'answerCallbackQuery']
        self.assertEqual([method for method, _ in replies],
                         ['sendChatAction', 'sendPhoto', 'sendChatAction', 'sendMessage'])
        self.assertEqual([payload['action'] for method, payload in client.calls if method == 'sendChatAction'],
                         ['upload_photo', 'typing'])
        self.assertEqual(replies[1][1]['photo'], 'large-photo-id')
        self.assertNotIn('caption', replies[1][1])
        self.assertIn('آ'*1500,client.calls[-1][1]['text'])

    def test_success_without_photo_ids_and_cache_write_failure_never_duplicate_delivery(self):
        category = self.upload()
        images, name, client = self.bot.images, category["image_file"], PhotoClient()
        for response in ({"message_id":1}, {"photo":None}, {"photo":[{"file_unique_id":"not-a-file-id"}]}):
            client.result = response
            images.send_photo(client,123,name,chat_id=7)
        self.assertTrue(all(isinstance(payload['photo'],PhotoUpload) for _,payload in client.calls))
        client.calls.clear()
        client.result = {"photo":[{"file_id":"valid-id","width":800,"height":600}]}
        with patch.object(images,'_db',side_effect=sqlite3.OperationalError('cache unavailable')):
            result = images.send_photo(client,123,name,chat_id=7)
        self.assertEqual(result,client.result)
        self.assertEqual(len(client.calls),1)

    def test_removed_source_still_works_when_telegram_has_cached_photo(self):
        category = self.upload()
        images, name, client = self.bot.images, category["image_file"], PhotoClient()
        images.send_photo(client,123,name,chat_id=7)
        images.path(name).unlink()
        images.send_photo(client,123,name,chat_id=7)
        self.assertEqual(client.calls[-1][1]['photo'],'large-photo-id')

    def test_rejected_cache_and_rejected_reupload_stop_after_one_reupload(self):
        category = self.upload()
        images, name, client = self.bot.images, category["image_file"], PhotoClient()
        images.send_photo(client,123,name,chat_id=7)
        client.calls.clear()
        client.reject = lambda payload: BotError('rejected',400)
        with self.assertRaises(BotError):
            images.send_photo(client,123,name,chat_id=7)
        self.assertEqual(len(client.calls),2)
        self.assertEqual(client.calls[0][1]['photo'],'large-photo-id')
        self.assertIsInstance(client.calls[1][1]['photo'],PhotoUpload)
        self.assertIsNone(images._cached_file_id(123,name))
