import unittest
from html.parser import HTMLParser

import test_menu
from telegram_bot import BotError


class ParentFields(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.inputs = {}
        self.selects = {}
        self.forms = {}
        self.delete_button = None
        self.current_select = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id"):
            self.forms[attrs["id"]] = attrs
        if tag == "button" and "data-category-delete-button" in attrs:
            self.delete_button = attrs
        if tag == "input" and attrs.get("name"):
            self.inputs[attrs["name"]] = attrs
        if tag == "select":
            self.current_select = attrs.get("name")
            self.selects[self.current_select] = dict(attrs, options={})
        if tag == "option" and self.current_select:
            self.selects[self.current_select]["options"][attrs.get("value", "")] = attrs

    def handle_endtag(self, tag):
        if tag == "select":
            self.current_select = None


class CategoryHierarchyTests(unittest.TestCase):
    setUp = test_menu.CategoryMenuTests.setUp
    tearDown = test_menu.CategoryMenuTests.tearDown
    authenticate = test_menu.CategoryMenuTests.authenticate
    save = test_menu.CategoryMenuTests.save
    callback = test_menu.CategoryMenuTests.callback
    def branch(self):
        root=self.bot.menu.categories()[0]
        child=self.bot.menu.categories(parent_id=root["id"])[0]
        leaf=self.bot.menu.categories(parent_id=child["id"])[0]
        return root,child,leaf

    def test_three_levels_and_back_send_new_messages(self):
        root,child,leaf=self.branch()
        self.assertEqual(len(self.bot.menu.categories()),16)
        self.assertEqual(len(self.bot.menu.categories(parent_id=root["id"])),1)
        root_buttons=str(self.bot.menu.keyboard())
        self.assertNotIn(f"category:{child['id']}",root_buttons)
        for selected,expected_child,back in ((root,child,"menu:home"),(child,leaf,f"category:{root['id']}"),(leaf,None,f"category:{child['id']}")):
            self.callback(f"category:{selected['id']}")
            method,payload=self.fake.calls[-1]
            self.assertEqual(method,"sendMessage")
            self.assertIn(selected["title"],payload["text"])
            keyboard=payload["reply_markup"]["inline_keyboard"]
            self.assertEqual(keyboard[-1][0]["callback_data"],back)
            if expected_child:
                self.assertIn(f"category:{expected_child['id']}",str(keyboard))
        self.assertFalse(any(method.startswith('editMessage') or method=='deleteMessage' for method,_ in self.fake.calls))

    def test_hidden_parent_blocks_old_child_callbacks(self):
        root,child,leaf=self.branch()
        self.save(category_id=root["id"],title=root["title"],enabled=False)
        self.assertIsNone(self.bot.menu.category(leaf["id"],active_only=True))
        self.callback(f"category:{leaf['id']}")
        self.assertEqual(self.fake.calls[-1][1]["text"],self.bot.menu.content())

    def test_cycles_fourth_level_and_subtree_moves_are_rejected(self):
        root,child,leaf=self.branch()
        for changes in ({"parent_id":leaf["id"]}, {"category_id":root["id"],"parent_id":child["id"]},
                        {"category_id":root["id"],"parent_id":self.bot.menu.categories()[1]["id"]},
                        {"parent_id":999999}):
            with self.subTest(changes=changes),self.assertRaises(BotError):
                self.save(**changes)
        with self.assertRaises(BotError):
            self.bot.menu.delete(root["id"])
        self.assertIsNotNone(self.bot.menu.category(child["id"]))

    def test_admin_nested_create_edit_and_preview_catalog(self):
        self.authenticate()
        root,child,leaf=self.branch()
        for parent in (None,root["id"],child["id"]):
            response=self.client.get('/admin/categories',query_string={"parent":parent} if parent else {})
            self.assertEqual(response.status_code,200)
            self.assertIn(b'name="parent_id"',response.data)
            self.assertIn(b'name="image_url"',response.data)
        response=self.client.post('/admin/categories/save',data={"csrf_token":"test-csrf","title":"سبک جدید", "parent_id":child["id"],"sort_order":"-10","enabled":"on"})
        self.assertEqual(response.status_code,302)
        self.assertIn(f"parent={child['id']}",response.location)
        created=self.bot.menu.categories(parent_id=child["id"])[0]
        self.assertEqual(created["title"],"سبک جدید")
        self.assertNotIn(created["id"],[item["id"] for item in self.bot.menu.categories()])
        self.assertEqual(self.client.get('/admin/categories',query_string={"parent":leaf["id"]}).status_code,404)

    def test_optional_photo_with_caption_and_long_text(self):
        root,child,leaf=self.branch()
        for description,expected in (("توضیح تصویر",["sendPhoto"]),("آ"*1500,["sendPhoto","sendMessage"])):
            self.save(category_id=child["id"],parent_id=root["id"],response_text=description,image_url="https://bomia.ir/static/images/website/hero-warm.jpg")
            self.fake.calls.clear()
            self.callback(f"category:{child['id']}")
            sends = [method for method, _ in self.fake.calls if method in {'sendPhoto', 'sendMessage'}]
            self.assertEqual(sends,expected)
            self.assertIn(f"category:{leaf['id']}",str(self.fake.calls[-1][1]["reply_markup"]))
        for url in ('http://example.com/a.jpg','javascript:alert(1)','https://user:pass@example.com/a.jpg','https://['):
            with self.subTest(url=url),self.assertRaises(BotError):
                self.save(image_url=url)

    def test_inline_prompt_updates_only_final_style_and_rejects_stale_edits(self):
        self.authenticate()
        _, parent, leaf = self.branch()
        url = f"/admin/categories/{leaf['id']}/prompt"
        normalized = "خط اول\n" + "Describe the lighting.\n" * 23000 + "خط آخر"
        raw_prompt = normalized.replace("\n", "\r\n") + " "
        data = {"csrf_token": "test-csrf", "previous": "", "generation_prompt": raw_prompt}
        self.assertEqual(self.client.post(url, data=dict(data, csrf_token="invalid")).status_code, 400)
        self.assertEqual(self.client.post(f"/admin/categories/{parent['id']}/prompt", data=data).status_code, 404)
        result = self.client.post(url, data=data)
        self.assertEqual(result.json, {"ok": True, "prompt": normalized})
        self.assertEqual(self.bot.menu.category(leaf["id"]), dict(leaf, generation_prompt=normalized))
        self.assertEqual(self.client.post(url, data=data).status_code, 409)
        result = self.client.post(url, data=dict(data, previous=raw_prompt, generation_prompt=""))
        self.assertEqual(result.json, {"ok": True, "prompt": ""})

    def test_second_level_prompt_is_available_until_option_becomes_a_menu(self):
        self.authenticate()
        root, _, _ = self.branch()
        category = self.bot.menu.save(None, "سبک دوم", "", "", 100, False, True,
                                      parent_id=root["id"], generation_prompt="Use warm window light.")
        self.assertEqual(self.bot.menu.generation_option(category)["generation_prompt"], "Use warm window light.")
        url = f"/admin/categories/{category}/prompt"
        data = {"csrf_token": "test-csrf", "previous": "Use warm window light.", "generation_prompt": "Use daylight."}
        self.assertEqual(self.client.post(url, data=data).json, {"ok": True, "prompt": "Use daylight."})
        self.bot.menu.save(None, "سبک سوم", "", "", 100, False, False, parent_id=category)
        self.assertIsNone(self.bot.menu.generation_option(category))
        self.assertEqual(self.client.post(url, data=data).status_code, 404)

    def test_cascading_parents_keep_levels_separate_and_preserve_selected_path(self):
        self.authenticate()
        root, child, leaf = self.branch()
        response = self.client.get('/admin/categories', query_string={"edit":leaf["id"]})
        html = response.get_data(as_text=True)
        fields = ParentFields(html)
        self.assertNotIn("parent_id", fields.selects)
        roots = fields.selects["parent_level_1"]["options"]
        children = fields.selects["parent_level_2"]["options"]
        self.assertIn("selected", roots[str(root["id"])])
        self.assertNotIn(str(child["id"]), roots)
        self.assertIn("selected", children[str(child["id"])])
        self.assertNotIn(str(leaf["id"]), children)
        self.assertEqual(fields.inputs["parent_id"]["value"], str(child["id"]))
        self.assertIn(f'{root["title"]} / {child["title"]}', html)

    def test_parent_picker_excludes_moves_that_would_make_subtree_too_deep(self):
        self.authenticate()
        root, child, leaf = self.branch()
        root_fields = ParentFields(self.client.get('/admin/categories', query_string={"edit":root["id"]}).get_data(as_text=True))
        self.assertEqual(set(root_fields.selects["parent_level_1"]["options"]), {""})
        self.assertEqual(root_fields.inputs["parent_id"]["value"], "")
        self.assertIn("disabled", root_fields.selects["parent_level_2"])
        child_fields = ParentFields(self.client.get('/admin/categories', query_string={"edit":child["id"]}).get_data(as_text=True))
        self.assertIn("selected", child_fields.selects["parent_level_1"]["options"][str(root["id"])])
        self.assertEqual(set(child_fields.selects["parent_level_2"]["options"]), {""})
        self.assertNotIn(str(leaf["id"]), child_fields.selects["parent_level_1"]["options"])

    def test_cascading_parent_save_uses_deepest_choice_and_rejects_mixed_branches(self):
        self.authenticate()
        root, child, leaf = self.branch()
        other = self.bot.menu.categories()[1]
        form = dict(csrf_token="test-csrf", id=leaf["id"], title=leaf["title"],
                    sort_order="1", enabled="on", parent_id=root["id"],
                    parent_level_1=root["id"], parent_level_2=child["id"])
        self.assertEqual(self.client.post('/admin/categories/save', data=form).status_code, 302)
        self.assertEqual(self.bot.menu.category(leaf["id"])["parent_id"], child["id"])
        form["parent_level_1"] = other["id"]
        self.assertEqual(self.client.post('/admin/categories/save', data=form).status_code, 400)
        self.assertEqual(self.bot.menu.category(leaf["id"])["parent_id"], child["id"])
        form["parent_level_2"] = ""
        self.assertEqual(self.client.post('/admin/categories/save', data=form).status_code, 302)
        self.assertEqual(self.bot.menu.category(leaf["id"])["parent_id"], other["id"])
        form["parent_level_1"] = ""
        self.assertEqual(self.client.post('/admin/categories/save', data=form).status_code, 302)
        self.assertIsNone(self.bot.menu.category(leaf["id"])["parent_id"])

    def test_selected_delete_control_uses_independent_form_and_existing_protected_route(self):
        self.authenticate()
        root, child, leaf = self.branch()
        page = self.client.get('/admin/categories', query_string={"parent":child["id"]})
        fields = ParentFields(page.get_data(as_text=True))
        self.assertEqual(fields.delete_button["form"], "category-delete-selected-form")
        self.assertEqual(fields.forms["category-delete-selected-form"]["method"], "post")
        # A fresh category title is deliberately not supplied to this separate form.
        response = self.client.post(f'/admin/categories/{leaf["id"]}/delete', data={"csrf_token":"test-csrf"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(f'parent={child["id"]}', response.location)
        self.assertIsNone(self.bot.menu.category(leaf["id"]))
        self.client.post(f'/admin/categories/{root["id"]}/delete', data={"csrf_token":"test-csrf"})
        self.assertIsNotNone(self.bot.menu.category(root["id"]))
        self.assertEqual(self.client.post(f'/admin/categories/{child["id"]}/delete').status_code, 400)
