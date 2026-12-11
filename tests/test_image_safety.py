import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from main import create_app
from image_safety import MAX_UPLOAD_BYTES, MODULE_IDS, SafetyService, POLICY_VERSION, run_pipeline


def picture(format='PNG', size=(80, 50), filename=None):
    data = io.BytesIO()
    Image.new('RGB', size, '#9174ac').save(data, format)
    data.seek(0)
    return SimpleNamespace(filename=filename or ('photo.jpg' if format == 'JPEG' else 'تصویر.png'), stream=data)


class InputPipelineTests(unittest.TestCase):
    def test_allowed_image_is_reencoded_without_metadata(self):
        source=Image.new('RGB',(30,50),'green')
        exif=Image.Exif();exif[274]=6;exif[270]='private location metadata'
        data=io.BytesIO();source.save(data,'JPEG',exif=exif);data.seek(0)
        result=run_pipeline(['upload_security'],upload=SimpleNamespace(filename='portrait.jpg',stream=data))
        self.assertEqual(result.status,'ALLOW')
        with Image.open(io.BytesIO(result.cleaned_image)) as clean:
            self.assertEqual(clean.format,'WEBP')
            self.assertEqual(clean.size,(50,30))
            self.assertFalse(clean.getexif())
            self.assertNotIn('exif',clean.info)
            self.assertNotIn('xmp',clean.info)
        self.assertNotIn('private location',str(result.public()))

    def test_invalid_uploads_stop_the_pipeline(self):
        cases=[('../photo.png',b'x','unsafe_filename'),('C:\\photo.png',b'x','unsafe_filename'),
               ('photo.exe',b'x','unsupported_extension'),('photo.png',b'','empty_file'),
               ('photo.png',b'not an image','invalid_image'),
               ('photo.png',b'x'*(MAX_UPLOAD_BYTES+1),'file_too_large')]
        for filename,data,code in cases:
            with self.subTest(code=code):
                result=run_pipeline(MODULE_IDS,upload=SimpleNamespace(filename=filename,stream=io.BytesIO(data)))
                self.assertEqual(result.status,'BLOCK')
                self.assertEqual(result.layers[0].code,code)
                self.assertEqual(result.layers[1].code,'previous_failure')
                self.assertIsNone(result.cleaned_image)

    def test_format_mismatch_pixel_limit_animation_and_corruption(self):
        result=run_pipeline(MODULE_IDS,upload=picture(filename='fake.jpg'))
        self.assertEqual(result.layers[0].code,'format_mismatch')
        with patch('image_safety.MAX_IMAGE_PIXELS',100):
            result=run_pipeline(MODULE_IDS,upload=picture())
            self.assertEqual(result.layers[0].code,'pixel_limit')
        data=io.BytesIO();frames=[Image.new('RGB',(10,10),c) for c in ['red','blue']]
        frames[0].save(data,'WEBP',save_all=True,append_images=frames[1:]);data.seek(0)
        result=run_pipeline(MODULE_IDS,upload=SimpleNamespace(filename='animated.webp',stream=data))
        self.assertEqual(result.layers[0].code,'animated_image')
        upload=picture();upload.stream=io.BytesIO(upload.stream.read()[:30])
        self.assertEqual(run_pipeline(MODULE_IDS,upload=upload).status,'BLOCK')

    def test_nudity_detection_blocks_preview_and_later_checks(self):
        with patch('image_safety.explicit_nudity_detected', return_value=True):
            result = run_pipeline(MODULE_IDS, picture(), lab=True, reviews={'nudity': 'clear'})
        self.assertEqual(result.status, 'BLOCK')
        self.assertEqual(result.layers[1].code, 'nudity_detected')
        self.assertEqual(result.layers[2].code, 'previous_failure')
        self.assertIsNone(result.cleaned_image)

    def test_unknown_reviews_hold_image_but_do_not_hide_later_results(self):
        with patch('image_safety.explicit_nudity_detected', return_value=False):
            result = run_pipeline(MODULE_IDS, picture(), lab=True)
        self.assertEqual(result.status, 'REVIEW')
        self.assertEqual([layer.status for layer in result.layers],
                         ['ALLOW', 'REVIEW', 'REVIEW', 'REVIEW', 'REVIEW', 'SKIP'])
        self.assertIsNone(result.cleaned_image)

    def test_child_concern_skips_decoding(self):
        with patch('image_safety.check_upload') as decoder:
            result = run_pipeline(MODULE_IDS, picture(), lab=True,
                                  reviews={'child_protection': 'unsafe'})
        decoder.assert_not_called()
        self.assertEqual(result.layers[2].status, 'BLOCK')
        self.assertEqual(result.layers[0].status, 'SKIP')

    def test_harm_and_consent_rejections_have_distinct_owners(self):
        for module, reason in [('harmful_content', 'violence'), ('consent_privacy', 'no_consent')]:
            with self.subTest(module=module, reason=reason):
                result = run_pipeline(['upload_security', module], picture(), lab=True,
                                      reviews={module: reason})
                self.assertEqual(result.status, 'BLOCK')
                self.assertEqual(next(layer.code for layer in result.layers if layer.module == module), reason)
                self.assertIsNone(result.cleaned_image)

    def test_isolation_blocks_generation_even_with_cleared_input(self):
        selected = ['upload_security', 'generation_isolation']
        request = run_pipeline(selected, picture())
        lab = run_pipeline(selected, picture(), lab=True)
        self.assertEqual(request.status, 'BLOCK')
        self.assertEqual(request.layers[-1].code, 'isolation_unavailable')
        self.assertIsNone(request.cleaned_image)
        self.assertEqual(lab.status, 'ALLOW')
        self.assertEqual(lab.layers[-1].code, 'lab_no_generation')

    def test_disabled_checks_and_required_visual_input(self):
        with patch('image_safety.check_upload', side_effect=AssertionError('must not run')):
            result = run_pipeline(['child_protection'], picture(), lab=True,
                                  reviews={'child_protection': 'guardian'})
            self.assertEqual(result.status, 'ALLOW')
            self.assertEqual(result.layers[0].code, 'disabled')
        self.assertEqual(run_pipeline([], picture()).status, 'SKIP')
        self.assertEqual(run_pipeline(MODULE_IDS, lab=True).status, 'SKIP')
        self.assertEqual(run_pipeline(['unknown'], picture()).status, 'ERROR')
        self.assertEqual(run_pipeline(['nudity'], picture()).layers[1].code, 'validated_image_required')
        with patch('image_safety.explicit_nudity_detected', side_effect=ImportError):
            result = run_pipeline(MODULE_IDS, picture(), lab=True)
        self.assertEqual(result.status, 'ERROR')
        self.assertEqual(result.layers[1].code, 'detector_unavailable')

    def test_internal_failures_fail_closed_without_exposing_exception(self):
        with patch('image_safety.check_upload',side_effect=RuntimeError('secret path and key')):
            result=run_pipeline(MODULE_IDS,upload=picture())
        self.assertEqual(result.status,'ERROR')
        self.assertEqual(result.layers[1].code,'previous_failure')
        self.assertNotIn('secret path',str(result.public()))


class SafetyAdminTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.database=str(Path(self.temp.name)/'test.sqlite3')
        self.app=create_app(dict(TESTING=True,ADMIN_BOOTSTRAP_PASSWORD='test-password',
                                 BOT_ENVIRONMENT='local',DATABASE=self.database,SECRET_KEY='safety-test'))
        self.client=self.app.test_client()

    def tearDown(self):
        self.app.extensions['telegram_bot'].shutdown()
        self.temp.cleanup()

    def auth(self):
        with self.client.session_transaction() as session:
            session.update(admin_id=1,csrf_token='test-csrf')

    def fields(self,**values):
        fields=dict(csrf_token='test-csrf',profile='local',revision='1',modules=list(MODULE_IDS),action='test')
        fields.update(values)
        return fields

    def test_panel_is_private_and_requires_csrf(self):
        self.assertEqual(self.client.get('/admin/safety').status_code,302)
        self.auth()
        response=self.client.get('/admin/safety')
        self.assertEqual(response.status_code,200)
        self.assertIn('noindex',response.headers['X-Robots-Tag'])
        self.assertNotIn('js/analytics.js',response.get_data(as_text=True))
        self.assertEqual(self.client.post('/admin/safety',data=dict(action='save')).status_code,400)

    def test_toggle_persistence_profile_isolation_and_concurrent_save(self):
        self.auth();service=self.app.extensions['image_safety']
        response=self.client.post('/admin/safety',data=self.fields(action='save',modules=['child_protection']))
        self.assertEqual(response.status_code,302)
        self.assertEqual(service.settings()['selected'],['child_protection'])
        self.assertEqual(service.settings()['revision'],2)
        website=SafetyService(self.database,'website')
        self.assertEqual(website.settings()['selected'],list(MODULE_IDS))
        self.assertEqual(self.client.post('/admin/safety',data=self.fields(action='save',modules=[])).status_code,409)
        self.assertEqual(service.settings()['selected'],['child_protection'])
        self.assertEqual(self.client.post('/admin/safety',data=self.fields(action='save',profile='website')).status_code,400)
        self.assertEqual(self.client.post('/admin/safety',data=self.fields(action='save',modules=['not-real'])).status_code,400)

    def test_unsaved_test_selection_and_private_audit(self):
        self.auth()
        upload = picture()
        response=self.client.post('/admin/safety',data=self.fields(image=(upload.stream, 'private-photo.png'),modules=[]))
        self.assertEqual(response.status_code,200)
        self.assertIn('اجرا نشد',response.get_data(as_text=True))
        service=self.app.extensions['image_safety']
        self.assertEqual(service.settings()['selected'],list(MODULE_IDS))
        with closing(sqlite3.connect(self.database)) as db:
            value=db.execute('SELECT result_json FROM image_safety_audit').fetchone()[0]
        self.assertNotIn('private-photo.png',value)
        self.assertEqual(json.loads(value)['selection_source'],'admin_preview')
        self.assertEqual(self.client.post('/admin/safety',data=self.fields()).status_code,422)

    def test_image_test_and_oversize_request(self):
        self.auth();upload=picture()
        response=self.client.post('/admin/safety',data=self.fields(image=(upload.stream,'image.png'), modules=['upload_security']))
        self.assertEqual(response.status_code,200)
        self.assertIn('data:image/webp;base64,',response.get_data(as_text=True))
        response=self.client.post('/admin/safety',data=self.fields(image=(io.BytesIO(b'x'*(6*1024*1024)),'image.png')))
        self.assertEqual(response.status_code,413)
        self.assertIn('۵ مگابایت',response.get_data(as_text=True))
        self.assertIn('request_limit',response.get_data(as_text=True))

    def test_image_lab_identifies_failed_check_and_preserves_it_in_history(self):
        self.auth()
        upload = picture(format='PNG')
        response = self.client.post('/admin/safety', data=self.fields(image=(upload.stream, 'wrong.jpg')))
        self.assertEqual(response.status_code, 200)
        report = response.get_data(as_text=True)
        for expected in (
            'data-stopped-module="upload_security"',
            'data-check="size" data-status="ALLOW"',
            'data-check="format" data-status="BLOCK"',
            'data-check="integrity" data-status="SKIP"',
            'data-layer="nudity" data-status="SKIP"',
            'format_mismatch',
        ):
            self.assertIn(expected, report)
        self.assertNotIn('data:image/webp;base64,', report)
        history = self.client.get('/admin/safety').get_data(as_text=True)
        self.assertIn('فرمت واقعی', history)
        self.assertIn('format_mismatch', history)
        self.assertNotIn('wrong.jpg', history)

    def test_lab_shows_review_state_and_active_modules(self):
        self.auth()
        with patch('image_safety.explicit_nudity_detected', return_value=False):
            response = self.client.post('/admin/safety', data=self.fields(
                image=(picture().stream, 'image.png'),
                review_nudity='clear', review_child_protection='guardian',
                review_harmful_content='clear', review_consent_privacy='private_data'))
        self.assertEqual(response.status_code, 200)
        report = response.get_data(as_text=True)
        self.assertIn('data-layer="nudity" data-status="ALLOW"', report)
        self.assertIn('data-stopped-module="consent_privacy"', report)
        self.assertIn('private_data', report)
        self.assertNotIn('data:image/webp;base64,', report)
        self.assertNotIn('name="prompt"', report)
        self.assertNotIn('value="prompt_screening"', report)

    def test_legacy_selection_migrates_once(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute('DELETE FROM image_safety_migrations WHERE profile=? AND version=?', ('local', POLICY_VERSION))
            db.execute('UPDATE image_safety_settings SET selected_json=? WHERE profile=?',
                       (json.dumps(['upload_security', 'prompt_screening']), 'local'))
            db.commit()
        service = SafetyService(self.database, 'local')
        self.assertEqual(service.settings()['selected'], list(MODULE_IDS))
        self.assertEqual(service.settings()['revision'], 2)
        self.assertTrue(service.save(['upload_security'], 2))
        second_service = SafetyService(self.database, 'local')
        self.assertEqual(second_service.settings()['selected'], ['upload_security'])

    def test_corrupt_configuration_fails_closed(self):
        service=self.app.extensions['image_safety']
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE image_safety_settings SET selected_json='invalid' WHERE profile='local'");db.commit()
        self.assertEqual(service.evaluate(upload=picture()).status,'ERROR')


if __name__=='__main__':
    unittest.main()
