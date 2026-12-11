import io
import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from xml.etree import ElementTree
from urllib.parse import unquote

from PIL import Image
from main import create_app
from weblog import render_body
from blog_locale import fa_digits, jalali_date
from web_paths import BlogPathMiddleware


class WeblogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = {'TESTING': True, 'ADMIN_BOOTSTRAP_PASSWORD': 'test-password',
                       'BOT_ENVIRONMENT': 'website', 'SECRET_KEY': 'blog-tests',
                       'DATABASE': str(Path(self.temp.name) / 'test.sqlite3')}
        self.app = create_app(self.config)
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.extensions['telegram_bot'].shutdown()
        self.temp.cleanup()

    def auth(self):
        with self.client.session_transaction() as session:
            session.update(admin_id=1, csrf_token='test-csrf')

    def fields(self, **changes):
        values = dict(csrf_token='test-csrf', title='راهنمای تازه', slug='راهنمای-تازه', excerpt='خلاصه کاربردی این راهنما',
                      body='## اولین بخش\n\n' + 'یک ایده روشن برای انتخاب نور و رنگ. ' * 12, author='تحریریه بومیا', status='draft',
                      category_id='', seo_title='', seo_description='', cover_alt='', version='0')
        values.update(changes)
        return values

    def row(self, slug):
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            db.row_factory = sqlite3.Row
            return dict(db.execute('SELECT * FROM blog_posts WHERE slug=?', (slug,)).fetchone())

    def create(self, **changes):
        self.auth()
        response = self.client.post('/admin/blog/new', data=self.fields(**changes))
        self.assertEqual(response.status_code, 302)
        return self.row(changes.get('slug', 'راهنمای-تازه'))

    def test_public_editorial_pages_metadata_structured_data(self):
        index = self.client.get('/blog').get_data(as_text=True)
        self.assertIn('مجله بومیا', index)
        self.assertIn('rel="canonical" href="https://bomia.ir/blog"', index)
        response = self.client.get('/blog/better-image-prompts', base_url='https://untrusted.example', follow_redirects=True)
        html = response.get_data(as_text=True)
        data = json.loads(re.search(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S).group(1))
        article = data['@graph'][0]
        self.assertEqual(article['@type'], 'BlogPosting')
        self.assertEqual(unquote(article['mainEntityOfPage']), 'https://bomia.ir/blog/از-یک-ایده-مبهم-تا-یک-پرامپت-تصویری-خوب')
        self.assertEqual(data['@graph'][1]['@type'], 'BreadcrumbList')
        nonce = re.search(r'nonce="([^"]+)"', html).group(1)
        self.assertIn("'nonce-" + nonce + "'", response.headers['Content-Security-Policy'])
        self.assertEqual(html.count('<h1'), 1)
        self.assertIn('href="#section-1"', html)
        self.assertIn('property="og:type" content="article"', html)

    def test_admin_requires_login_and_every_mutation_requires_csrf(self):
        for path in ['/admin/blog', '/admin/blog/new', '/admin/blog/1/edit', '/admin/blog/1/preview', '/admin/blog/categories']:
            self.assertEqual(self.client.get(path).status_code, 302)
        self.auth()
        for path in ['/admin/blog/new', '/admin/blog/1/edit', '/admin/blog/1/archive', '/admin/blog/categories', '/admin/blog/render-preview']:
            self.assertEqual(self.client.post(path, data={'title': 'x'}).status_code, 400)
        self.assertNotIn('js/analytics.js', self.client.get('/admin/blog').get_data(as_text=True))
        self.assertIn('noindex', self.client.get('/admin/blog').headers['X-Robots-Tag'])

    def test_draft_publish_archive_restore_discovery(self):
        post = self.create()
        self.assertEqual(self.client.get('/blog/راهنمای-تازه').status_code, 404)
        self.assertEqual(self.client.get(f"/admin/blog/{post['id']}/preview").status_code, 200)
        response = self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(version='1', status='published'))
        self.assertEqual(response.status_code, 302)
        for path in ['/blog', '/sitemap.xml', '/blog/feed.xml']:
            self.assertIn('راهنمای-تازه', unquote(self.client.get(path).get_data(as_text=True)))
        post = self.row('راهنمای-تازه')
        self.assertIsNotNone(post['published_at'])
        self.assertEqual(self.client.post(f"/admin/blog/{post['id']}/archive", data={'csrf_token': 'test-csrf', 'version': str(post['version'])}).status_code, 302)
        for path in ['/blog', '/sitemap.xml', '/blog/feed.xml']:
            self.assertNotIn('راهنمای-تازه', unquote(self.client.get(path).get_data(as_text=True)))
        self.assertEqual(self.client.get('/blog/راهنمای-تازه').status_code, 404)
        self.assertEqual(self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(version='3', status='published')).status_code, 302)
        self.assertEqual(self.client.get('/blog/راهنمای-تازه').status_code, 200)

    def test_slug_changes_redirect_and_reserve_old_addresses(self):
        post = self.create(status='published')
        self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(slug='نام-دوم', status='published', version='1'))
        self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(slug='نام-سوم', status='published', version='2'))
        for old in ['راهنمای-تازه', 'نام-دوم']:
            response = self.client.get('/blog/' + old)
            self.assertEqual(response.status_code, 301)
            self.assertTrue(unquote(response.location).endswith('/blog/نام-سوم'))
        self.assertEqual(self.client.post('/admin/blog/new', data=self.fields()).status_code, 422)
        sitemap = unquote(self.client.get('/sitemap.xml').get_data(as_text=True))
        self.assertIn('نام-سوم', sitemap)
        self.assertNotIn('راهنمای-تازه', sitemap)

    def test_stale_editor_cannot_overwrite_a_new_version(self):
        post = self.create()
        self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(title='نسخه جدید', version='1'))
        response = self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(title='نسخه قدیمی', version='1'))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.row('راهنمای-تازه')['title'], 'نسخه جدید')

    def test_published_content_requires_excerpt_and_body(self):
        self.auth()
        for changes in [dict(body='short'), dict(excerpt=''), dict(status='invalid'), dict(category_id='999999')]:
            self.assertEqual(self.client.post('/admin/blog/new', data=self.fields(status='published', **changes) if 'status' not in changes else self.fields(**changes)).status_code, 422)

    def test_upload_is_reencoded_and_private_until_published(self):
        source = io.BytesIO()
        Image.new('RGB', (2000, 1000), 'purple').save(source, 'PNG')
        source.seek(0)
        post = self.create(cover=(source, '../../unsafe.png'), cover_alt='جلد بنفش')
        self.assertRegex(post['cover_file'], r'^[a-f0-9]{32}\.webp$')
        path = Path(self.temp.name) / 'blog-images' / post['cover_file']
        with Image.open(path) as image:
            self.assertEqual(image.format, 'WEBP')
            self.assertLessEqual(image.width, 1600)
        media = '/blog/media/' + post['cover_file']
        with self.client.get(media) as response:
            self.assertEqual(response.status_code, 200)
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(media).status_code, 404)
        self.client.post(f"/admin/blog/{post['id']}/edit", data=self.fields(version='1', status='published', cover_alt='جلد بنفش'))
        with anonymous.get(media) as response:
            self.assertEqual(response.mimetype, 'image/webp')
        self.assertEqual(anonymous.get('/blog/media/../../secret.key').status_code, 404)

    def test_reject_fake_image_missing_alt_and_large_upload(self):
        self.auth()
        for upload, alt in [((io.BytesIO(b'not an image'), 'x.png'), 'توضیح'), ((io.BytesIO(b'x'), 'x.svg'), ''), ((io.BytesIO(b'x'*(5*1024*1024+1)), 'x.png'), 'توضیح')]:
            self.assertEqual(self.client.post('/admin/blog/new', data=self.fields(cover=upload, cover_alt=alt)).status_code, 422)
        self.assertFalse((Path(self.temp.name) / 'blog-images').exists())

    def test_markdown_disables_html_and_dangerous_links(self):
        rendered, toc = render_body('# Title\n\n<script>alert(1)</script>\n\n[x](javascript:alert(1))\n\n![x](https://evil.test/tracker.png)')
        self.assertNotIn('<script>', rendered)
        self.assertNotIn('href="javascript:', rendered)
        self.assertNotIn('<img', rendered)
        self.assertIn('<h2 id="section-1">', rendered)
        self.assertEqual(toc[0]['id'], 'section-1')
        self.auth()
        response = self.client.post('/admin/blog/render-preview', data={'csrf_token': 'test-csrf', 'body': '## Heading\n\n**Bold**'})
        self.assertIn('<strong>Bold</strong>', response.json['html'])

    def test_search_categories_and_noindex(self):
        response = self.client.get('/blog?q=پرامپت')
        self.assertEqual(response.status_code, 200)
        self.assertIn('content="noindex,follow"', response.get_data(as_text=True))
        self.assertEqual(self.client.get('/blog?q=%25').status_code, 200)
        self.assertEqual(self.client.get('/blog/category/prompts').status_code, 301)
        self.assertEqual(self.client.get('/blog/category/missing').status_code, 404)
        self.assertEqual(self.client.get('/blog?page=0').status_code, 404)
        self.assertEqual(self.client.get('/blog?page='+'9'*5000).status_code, 404)

    def test_pagination_has_distinct_canonical_and_real_links(self):
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            category_id, category_slug = db.execute('SELECT id, slug FROM blog_categories ORDER BY id LIMIT 1').fetchone()
        for number in range(10):
            self.create(slug='مقاله-'+fa_digits(number), status='published', category_id=str(category_id))
        first = self.client.get('/blog').get_data(as_text=True)
        self.assertEqual(first.count('<article class="journal-card">'), 9)
        self.assertEqual(first.count('<article class="magazine-lead">'), 1)
        self.assertEqual(first.count('<article class="magazine-pick">'), 2)
        self.assertIn('href="/blog?page=2" aria-label="صفحهٔ ۲">۲</a>', first)
        response = self.client.get('/blog?page=2')
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertEqual(html.count('<article class="journal-card">'), 2)
        links = r'class="journal-card-image" href="([^"]+)"'
        self.assertTrue(set(re.findall(links, first)).isdisjoint(re.findall(links, html)))
        self.assertIn('href="https://bomia.ir/blog?page=2"', html)
        self.assertIn('href="/blog" aria-label="صفحهٔ ۱">۱</a>', html)
        self.assertIn('aria-current="page" aria-label="صفحهٔ ۲">۲</span>', html)
        self.assertEqual(self.client.get('/blog?page=3').status_code, 404)
        filtered = self.client.get('/blog/category/' + category_slug, query_string={'q': 'خلاصه'}).get_data(as_text=True)
        self.assertIn(f'href="/blog/category/{category_slug}?page=2&amp;q=خلاصه" aria-label="صفحهٔ ۲"', unquote(filtered))

    def test_topic_crud_and_seed_is_one_time(self):
        self.auth()
        self.assertEqual(self.client.post('/admin/blog/categories', data={'csrf_token': 'test-csrf', 'title': 'ایده نو', 'slug': 'موضوع-تازه', 'description': 'توضیح موضوع'}).status_code, 302)
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            topic = db.execute("SELECT id FROM blog_categories WHERE slug='موضوع-تازه'").fetchone()[0]
            db.execute("UPDATE blog_posts SET title='عنوان ویرایش‌شده' WHERE id=1")
            db.commit()
        self.client.post('/admin/blog/categories', data={'csrf_token': 'test-csrf', 'id': str(topic), 'title': 'عنوان موضوع', 'slug': 'changed', 'description': 'توضیح تازه'})
        self.assertEqual(self.client.get('/blog/category/موضوع-تازه').status_code, 200)
        other = create_app(self.config)
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM blog_posts').fetchone()[0], 4)
            self.assertEqual(db.execute('SELECT title FROM blog_posts WHERE id=1').fetchone()[0], 'عنوان ویرایش‌شده')
        other.extensions['telegram_bot'].shutdown()

    def test_admin_templates_render_and_feed_is_valid_xml(self):
        self.auth()
        for path in ['/admin/blog','/admin/blog/new','/admin/blog/1/edit','/admin/blog/categories','/admin/blog/1/preview']:
            with self.subTest(path=path):
                response=self.client.get(path)
                self.assertEqual(response.status_code, 200)
        root = ElementTree.fromstring(self.client.get('/blog/feed.xml').data)
        self.assertEqual(len(root.findall('channel/item')), 4)
        sitemap = ElementTree.fromstring(self.client.get('/sitemap.xml').data)
        self.assertEqual(len(sitemap.findall('{*}url/{*}lastmod')), 4)

    def test_persian_dates_digits_and_title_punctuation(self):
        self.assertEqual(fa_digits('12 ٣٤'), '۱۲ ۳۴')
        self.assertEqual(jalali_date('2026-11-17T07:00:00+00:00'), '۲۶ آبان ۱۴۰۵')
        self.assertEqual(jalali_date('2026-11-16T21:00:00+00:00'), '۲۶ آبان ۱۴۰۵')
        self.assertEqual(jalali_date('2024-03-20T12:00:00+00:00'), '۰۱ فروردین ۱۴۰۳')
        post=self.create(title='آموزش 12؛ نور و رنگ',slug='آموزش-۱۲',status='published',excerpt='7 نکته کاربردی',body='## مرحله 1\n\n'+ '2 انتخاب برای نور و رنگ. '*12)
        self.assertEqual(post['title'],'آموزش ۱۲، نور و رنگ')
        html=self.client.get('/blog/آموزش-۱۲').get_data(as_text=True)
        self.assertIn('۷ نکته کاربردی',html)
        self.assertIn('مرحله ۱',html)
        self.assertIn('۲ انتخاب',html)
        self.assertRegex(self.client.get('/blog/ai-product-image-composition',follow_redirects=True).get_data(as_text=True),r'datetime="[0-9]{4}-[0-9]{2}-[0-9]{2}T')

    def test_existing_slugs_redirect_to_persian_and_images_cover_all_sections(self):
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM blog_section_images').fetchone()[0],22)
        for old,expected in [('better-image-prompts',5),('birthday-photo-ideas',7),('choose-a-portrait-photo',5),('ai-product-image-composition',5)]:
            response=self.client.get('/blog/'+old)
            self.assertEqual(response.status_code,301)
            self.assertRegex(unquote(response.location),r'/blog/[\u0600-\u06ff]')
            html=self.client.get(response.location).get_data(as_text=True)
            self.assertEqual(html.count('class="journal-section-figure"'),expected)
            self.assertIn('loading="lazy"',html)
        self.assertEqual(self.client.get('/blog/category/product-images').status_code,301)

    def test_section_image_upload_privacy_and_remove(self):
        post=self.create()
        source=io.BytesIO()
        Image.new('RGB',(320,200),'blue').save(source,'PNG');source.seek(0)
        response=self.client.post(f"/admin/blog/{post['id']}/section-image",data={'csrf_token':'test-csrf','version':'1',
            'heading':'اولین بخش','alt':'شیشه آبی','caption':'توضیح تصویر 2','section_image':(source,'section.png')})
        self.assertEqual(response.status_code,302)
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            filename=db.execute('SELECT image_file FROM blog_section_images WHERE post_id=?',(post['id'],)).fetchone()[0]
        anonymous=self.app.test_client()
        self.assertEqual(anonymous.get('/blog/media/'+filename).status_code,404)
        preview=self.client.get(f"/admin/blog/{post['id']}/preview").get_data(as_text=True)
        self.assertIn('توضیح تصویر ۲',preview)
        self.assertIn(f'href="/blog/media/{filename}" target="_blank" rel="noopener"', preview)
        self.assertIn('data-article-image-open', preview)
        self.assertIn('data-article-image-dialog', preview)
        self.assertEqual(self.client.post(f"/admin/blog/{post['id']}/section-image",data={'csrf_token':'test-csrf','version':'1','heading':'اولین بخش','action':'remove'}).status_code,409)
        response=self.client.post(f"/admin/blog/{post['id']}/section-image",data={'csrf_token':'test-csrf','version':'2','heading':'اولین بخش','action':'remove'})
        self.assertEqual(response.status_code,302)
        self.assertNotIn('class="journal-section-figure"',self.client.get(f"/admin/blog/{post['id']}/preview").get_data(as_text=True))

    def test_section_images_are_not_reinstalled_after_admin_removes_them(self):
        self.auth()
        post=self.row('از-یک-ایده-مبهم-تا-یک-پرامپت-تصویری-خوب')
        self.client.post('/admin/blog/1/section-image',data={'csrf_token':'test-csrf','version':str(post['version']),
            'heading':'از سوژه و هدف شروع کنید','action':'remove'})
        other=create_app(self.config)
        with closing(sqlite3.connect(self.config['DATABASE'])) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM blog_section_images WHERE post_id=1').fetchone()[0],4)
        other.extensions['telegram_bot'].shutdown()

    def test_new_urls_require_persian_and_section_upload_requires_csrf(self):
        self.auth()
        self.assertEqual(self.client.post('/admin/blog/new',data=self.fields(slug='english-slug')).status_code,422)
        self.assertEqual(self.client.post('/admin/blog/1/section-image',data={'version':'1'}).status_code,400)

    def test_hosting_raw_percent_encoded_paths_and_normal_wsgi_both_work(self):
        from urllib.parse import quote
        self.app.wsgi_app=BlogPathMiddleware(self.app.wsgi_app)
        path='/blog/تصویر-محصولی-که-دیده-می-شود-از-رنگ-تا-فضای-خالی'
        self.assertEqual(self.client.get(path).status_code,200)
        raw=quote(path,safe='/')
        self.assertEqual(self.client.get(raw,environ_overrides={'PATH_INFO':raw}).status_code,200)
        topic='/blog/category/تصویر-محصول'
        encoded=quote(topic,safe='/')
        self.assertEqual(self.client.get(encoded,environ_overrides={'PATH_INFO':encoded}).status_code,200)
        self.assertEqual(self.client.get('/blog/bad',environ_overrides={'PATH_INFO':'/blog/%FF'}).status_code,404)

    def test_separate_preview_upload_preserves_cover_and_private_access(self):
        image=io.BytesIO();Image.new('RGB',(1200,900),'green').save(image,'PNG');image.seek(0)
        post=self.create(preview=(image,'card.png'),preview_alt='پیش‌نمایش سبز')
        self.assertTrue(post['preview_file'])
        self.assertEqual(post['cover_file'],'')
        path='/blog/media/'+post['preview_file']
        self.assertEqual(self.app.test_client().get(path).status_code,404)
        with self.client.get(path) as response:
            self.assertEqual(response.mimetype,'image/webp')
        self.client.post(f"/admin/blog/{post['id']}/edit",data=self.fields(version='1',status='published',preview_alt='پیش‌نمایش سبز'))
        with self.app.test_client().get(path) as response:
            self.assertEqual(response.status_code,200)
        index=self.client.get('/blog').get_data(as_text=True)
        self.assertIn(path,index)
        article=self.client.get('/blog/راهنمای-تازه').get_data(as_text=True)
        self.assertIn('/static/images/website/hero-warm.jpg',article)
        self.assertNotIn('class="article-cover-image" src="'+path,article)

    def test_article_artwork_uses_landscape_variants_with_matching_dimensions(self):
        html=self.client.get('/blog/better-image-prompts',follow_redirects=True).get_data(as_text=True)
        self.assertIn('/static/images/blog/wide/cinema-modern.webp',html)
        from weblog import WIDE_ARTWORK
        for stem in WIDE_ARTWORK:
            with Image.open(Path(self.app.static_folder)/'images/blog/wide'/f'{stem}.webp') as image:
                width,height=image.size
                self.assertGreater(width/height,1.7,stem)
                self.assertLess(width/height,1.9,stem)
        with Image.open(Path(self.app.static_folder)/'images/blog/wide/cinema-modern.webp') as image:
            self.assertRegex(html,r'class="article-cover-image"[^>]+width="'+str(image.width)+'" height="'+str(image.height)+'"')
        self.assertNotIn('article-cover-frame-contained',html)
        portrait = io.BytesIO()
        Image.new('RGB', (200, 300), 'red').save(portrait, 'PNG')
        portrait.seek(0)
        post = self.create(status='published', cover=(portrait, 'portrait.png'), cover_alt='تصویر عمودی')
        narrow = self.client.get('/blog/راهنمای-تازه').get_data(as_text=True)
        path = '/blog/media/' + post['cover_file']
        self.assertIn('article-cover-frame-contained', narrow)
        self.assertIn(f'class="article-cover-backdrop" src="{path}" alt="" aria-hidden="true"', narrow)

    def test_preview_can_be_removed_and_failed_uploads_leave_no_staged_cover(self):
        image=io.BytesIO();Image.new('RGB',(320,240),'purple').save(image,'PNG');image.seek(0)
        post=self.create(preview=(image,'card.png'),preview_alt='تصویر بنفش')
        self.client.post(f"/admin/blog/{post['id']}/edit",data=self.fields(version='1',remove_preview='1'))
        self.assertEqual(self.row('راهنمای-تازه')['preview_file'],'')
        cover=io.BytesIO();Image.new('RGB',(200,300),'red').save(cover,'PNG');cover.seek(0)
        before=set((Path(self.temp.name)/'blog-images').glob('*'))
        response=self.client.post('/admin/blog/new',data=self.fields(slug='مقاله-دیگر',cover=(cover,'cover.png'),cover_alt='تصویر قرمز',
            preview=(io.BytesIO(b'invalid'),'bad.png'),preview_alt='خراب'))
        self.assertEqual(response.status_code,422)
        self.assertEqual(before,set((Path(self.temp.name)/'blog-images').glob('*')))

    def test_default_previews_are_landscape_and_do_not_replace_covers(self):
        row=self.row('تصویر-محصولی-که-دیده-می-شود-از-رنگ-تا-فضای-خالی')
        self.assertEqual(row['default_image'],'product-modern.jpg')
        self.assertEqual(row['default_preview'],'images/blog/previews/product.webp')
        self.auth()
        self.client.post('/admin/blog/4/edit',data=self.fields(slug=row['slug'],title=row['title'],version=str(row['version']),preview_alt='توضیح سفارشی'))
        other=create_app(self.config)
        self.assertEqual(self.row(row['slug'])['preview_alt'],'توضیح سفارشی')
        other.extensions['telegram_bot'].shutdown()

    def test_blog_posts_and_previews_omit_demo_comments(self):
        post = self.create(slug='ژست-طبیعی-پرتره', title='ژست طبیعی پرتره', status='published')
        for path in ('/blog/ژست-طبیعی-پرتره', f"/admin/blog/{post['id']}/preview"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn('class="journal-prose"', html)
                self.assertIn('class="site-container article-related"', html)
                self.assertIn('data-copy-article', html)
                self.assertNotIn('data-sample-comments', html)
                self.assertNotIn('پای این یادداشت', html)

    def test_retired_comment_urls_redirect_to_the_canonical_article(self):
        response = self.client.get('/blog/better-image-prompts?comments_page=2')
        self.assertEqual(response.status_code, 301)
        self.assertNotIn('comments_page', response.location)
        stale = self.client.get(response.location + '?comments_page=bad&utm_source=search&tag=a&tag=b')
        self.assertEqual(stale.status_code, 301)
        self.assertEqual(stale.location, response.location + '?utm_source=search&tag=a&tag=b')
        article = self.client.get(stale.location)
        self.assertEqual(article.status_code, 200)
        self.assertNotIn('article-comments', article.get_data(as_text=True))
        self.assertEqual(self.client.get('/blog/better-image-prompts/sample-comments?page=2').status_code, 404)
