"""Editorial CMS and server-rendered Persian weblog. No bot data is modified."""
import io
import math
import re
import secrets
import sqlite3
import unicodedata
import warnings
from datetime import datetime, timezone
from pathlib import Path
from functools import lru_cache
from urllib.parse import quote, urlencode
from xml.etree.ElementTree import Element, SubElement, tostring

from flask import Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for
from markdown_it import MarkdownIt
from markupsafe import Markup
from PIL import Image, ImageOps, UnidentifiedImageError
from blog_locale import fa_digits, title_text, jalali_date, migrate_persian_blog

blog = Blueprint('blog', __name__)
STATUSES = {'draft': 'پیش‌نویس', 'published': 'منتشرشده', 'archived': 'بایگانی'}
DEFAULT_IMAGE = 'hero-warm.jpg'
WIDE_ARTWORK = frozenset({'cinema-modern','product-modern','portrait-warm','birthday-warm',
    'coastal-car','business-warm','portrait','portrait-modern','eighties-warm','birthday-modern',
    'birthday','couples-modern','nowruz','child-studio'})


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def slugify(value):
    value = unicodedata.normalize('NFKC', value).lower().translate(str.maketrans({'ي': 'ی', 'ك': 'ک', '\u200c': '-'}))
    return re.sub(r'-+', '-', ''.join(c if c.isalnum() else '-' for c in value)).strip('-')[:120].rstrip('-')


def post_path(slug):
    return '/blog/' + quote(slug, safe='-')


def render_body(body, section_images=()):
    parser = MarkdownIt('commonmark', {'html': False, 'breaks': False}).enable('table').disable('image')
    tokens = parser.parse(body)
    def localize(token):
        if token.type in {'text','code_inline','code_block','fence'}:
            token.content = fa_digits(token.content)
        for child in token.children or []:
            localize(child)
    for token in tokens:
        localize(token)
    toc = []
    for index, token in enumerate(tokens):
        if token.type == 'heading_open':
            # The article title is the only H1. Stable prefixed anchors avoid DOM clobbering.
            if token.tag == 'h1':
                token.tag = 'h2'
                tokens[index + 2].tag = 'h2'
            anchor = 'section-' + str(len(toc) + 1)
            token.attrSet('id', anchor)
            toc.append({'id': anchor, 'title': title_text(tokens[index + 1].content), 'level': token.tag})
    if section_images:
        from markdown_it.token import Token
        images = {title_text(image['heading']): image for image in section_images}
        expanded = []
        for index, token in enumerate(tokens):
            expanded.append(token)
            if token.type == 'heading_close':
                heading = title_text(tokens[index-1].content)
                image = images.get(heading)
                if image:
                    figure = Token('html_block','',0)
                    width, height = section_image_size(image)
                    figure.content = current_app.jinja_env.get_template('blog/section_figure.html').render(
                        image=image, source=section_image_url(image),
                        width=width, height=height,
                    ) + '\n'
                    expanded.append(figure)
        tokens = expanded
    return Markup(parser.renderer.render(tokens, parser.options, {})), toc


def reading_time(body):
    return max(1, math.ceil(len(body.split()) / 180))


def register_weblog(app, db, login_required):
    with app.app_context():
        db().executescript('''
            CREATE TABLE IF NOT EXISTS blog_categories (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS blog_posts (
                id INTEGER PRIMARY KEY, title TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
                excerpt TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
                category_id INTEGER REFERENCES blog_categories(id), author TEXT NOT NULL DEFAULT 'تحریریه بومیا',
                status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','published','archived')),
                seo_title TEXT NOT NULL DEFAULT '', seo_description TEXT NOT NULL DEFAULT '',
                cover_file TEXT NOT NULL DEFAULT '', cover_alt TEXT NOT NULL DEFAULT '',
                default_image TEXT NOT NULL DEFAULT 'hero-warm.jpg', featured INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, published_at TEXT,
                version INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS blog_slugs (slug TEXT PRIMARY KEY, post_id INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS blog_public ON blog_posts(status, published_at DESC);
            CREATE INDEX IF NOT EXISTS blog_topic ON blog_posts(category_id, status);
            CREATE TABLE IF NOT EXISTS blog_section_images (
                id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES blog_posts(id),
                heading TEXT NOT NULL, image_file TEXT NOT NULL DEFAULT '',asset TEXT NOT NULL DEFAULT '',
                alt TEXT NOT NULL,caption TEXT NOT NULL DEFAULT '',UNIQUE(post_id,heading)
            );
        ''')
        db().commit()
        db().execute('BEGIN IMMEDIATE')
        columns={row['name'] for row in db().execute('PRAGMA table_info(blog_posts)')}
        for name in ('preview_file','preview_alt','default_preview'):
            if name not in columns:
                db().execute(f"ALTER TABLE blog_posts ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
        db().commit()
        from blog_content import seed_articles
        seed_articles(db())
        migrate_persian_blog(db())
        from blog_section_content import seed_section_images
        seed_section_images(db())
        from blog_previews import seed_previews
        seed_previews(db())
    app.register_blueprint(blog)
    app.extensions['blog_db'] = db
    # Reuse the existing administrator authentication and CSRF validation.
    for endpoint in ('admin', 'new', 'edit', 'archive', 'categories', 'preview', 'render_preview', 'section_image'):
        app.view_functions['blog.' + endpoint] = login_required(app.view_functions['blog.' + endpoint])
    app.jinja_env.filters['blog_date'] = jalali_date
    app.jinja_env.filters['fa_digits'] = fa_digits
    app.jinja_env.filters['blog_title'] = title_text
    app.jinja_env.globals['blog_statuses'] = STATUSES
    app.jinja_env.globals['blog_cover'] = cover_url
    app.jinja_env.globals['blog_reading'] = reading_time
    app.jinja_env.globals['blog_section_url'] = section_image_url
    app.jinja_env.globals['blog_preview'] = preview_url
    app.jinja_env.globals['blog_preview_alt'] = preview_alt
    app.jinja_env.globals['blog_image_size'] = post_image_size

    @app.context_processor
    def journal_home_context():
        if request.endpoint != 'index':
            return {}
        return {'latest_articles': connection().execute('''SELECT p.*,c.title AS category_title FROM blog_posts p
            LEFT JOIN blog_categories c ON c.id=p.category_id WHERE p.status='published'
            ORDER BY p.published_at DESC,p.id DESC LIMIT 3''').fetchall()}


def connection():
    return current_app.extensions['blog_db']()


def topics():
    return connection().execute('''SELECT c.*,COUNT(p.id) AS total FROM blog_categories c
        LEFT JOIN blog_posts p ON p.category_id=c.id AND p.status='published' GROUP BY c.id ORDER BY c.title''').fetchall()


def cover_url(post):
    if post['cover_file']:
        return url_for('blog.cover', name=post['cover_file'])
    return url_for('static', filename=article_asset('images/website/' + post['default_image']))


def article_asset(asset):
    """Use a recomposed landscape version in articles; keep source art intact."""
    source=Path(asset)
    if source.parent.as_posix()=='images/website' and source.stem in WIDE_ARTWORK:
        wide='images/blog/wide/'+source.stem+'.webp'
        if (Path(current_app.static_folder)/wide).is_file():
            return wide
    return asset


def preview_url(post):
    if post['preview_file']:
        return url_for('blog.cover',name=post['preview_file'])
    if post['default_preview']:
        return url_for('static',filename=post['default_preview'])
    return cover_url(post)


def preview_alt(post):
    return post['preview_alt'] or post['cover_alt'] or post['title']


@lru_cache(maxsize=512)
def _image_size(path):
    with Image.open(path) as image:
        return image.size


def image_size(path):
    try:
        return _image_size(str(path))
    except (OSError,ValueError):
        return (1200,900)


def post_image_size(post,role='cover'):
    private=Path(current_app.config['DATABASE']).parent/'blog-images'
    static=Path(current_app.static_folder)
    if role=='preview':
        if post['preview_file']:
            return image_size(private/post['preview_file'])
        if post['default_preview']:
            return image_size(static/post['default_preview'])
    return image_size(private/post['cover_file'] if post['cover_file'] else static/article_asset('images/website/'+post['default_image']))


def section_image_size(image):
    path=Path(current_app.config['DATABASE']).parent/'blog-images'/image['image_file'] if image['image_file'] else Path(current_app.static_folder)/article_asset(image['asset'])
    return image_size(path)


def section_images_for(post_id):
    return connection().execute('SELECT * FROM blog_section_images WHERE post_id=? ORDER BY id',(post_id,)).fetchall()


def section_image_url(image):
    if image['image_file']:
        return url_for('blog.cover',name=image['image_file'])
    return url_for('static',filename=article_asset(image['asset']))


@blog.post('/admin/blog/<int:post_id>/section-image')
def section_image(post_id):
    post = get_post(post_id)
    if request.form.get('version') != str(post['version']):
        abort(409)
    _, headings = render_body(post['body'])
    heading = request.form.get('heading','').strip()
    removing = request.form.get('action') == 'remove'
    if heading not in {item['title'] for item in headings} and not (removing and connection().execute('SELECT 1 FROM blog_section_images WHERE post_id=? AND heading=?',(post_id,heading)).fetchone()):
        abort(400,description='بخش انتخاب‌شده در متن مقاله وجود ندارد.')
    image_file = None
    try:
        if request.form.get('action') == 'remove':
            connection().execute('DELETE FROM blog_section_images WHERE post_id=? AND heading=?',(post_id,heading))
        else:
            alt, caption = request.form.get('alt','').strip(),request.form.get('caption','').strip()
            if not alt or len(alt)>240 or len(caption)>500:
                raise ValueError('متن جایگزین تا ۲۴۰ نویسه و توضیح تصویر تا ۵۰۰ نویسه وارد کنید.')
            upload = request.files.get('section_image')
            old = connection().execute('SELECT * FROM blog_section_images WHERE post_id=? AND heading=?',(post_id,heading)).fetchone()
            if upload and upload.filename:
                image_file = save_cover(upload)
            elif not old:
                raise ValueError('برای این بخش یک تصویر انتخاب کنید.')
            connection().execute('''INSERT INTO blog_section_images(post_id,heading,image_file,asset,alt,caption) VALUES (?,?,?,?,?,?)
                ON CONFLICT(post_id,heading) DO UPDATE SET image_file=excluded.image_file,asset=excluded.asset,alt=excluded.alt,caption=excluded.caption''',
                (post_id,heading,image_file or (old['image_file'] if old else ''),'' if image_file else old['asset'],alt,caption))
        changed = connection().execute('UPDATE blog_posts SET version=version+1,updated_at=? WHERE id=? AND version=?',(now(),post_id,post['version']))
        if not changed.rowcount:
            raise ValueError('نسخه مقاله تغییر کرده است. صفحه را تازه کنید.')
        connection().commit()
        flash('تصویر بخش ذخیره شد.' if request.form.get('action')!='remove' else 'تصویر از این بخش برداشته شد.','success')
    except (ValueError,sqlite3.IntegrityError) as error:
        connection().rollback()
        if image_file:
            (Path(current_app.config['DATABASE']).parent/'blog-images'/image_file).unlink(missing_ok=True)
        flash(str(error) if isinstance(error,ValueError) else 'تصویر ذخیره نشد؛ دوباره تلاش کنید.','error')
    return redirect(url_for('blog.edit',post_id=post_id,_anchor='section-artwork'))


def public_meta(path, image=None, noindex=False):
    origin = current_app.config['PUBLIC_SITE_URL']
    g.blog_nonce = secrets.token_urlsafe(24)
    return dict(canonical_url=origin + path, share_image=origin + (image or url_for('static', filename='images/website/' + DEFAULT_IMAGE)),
                page_noindex=noindex, structured_nonce=g.blog_nonce)


def page_number():
    value = request.args.get('page', '1')
    if len(value) > 6 or not value.isascii() or not value.isdigit() or int(value) < 1:
        abort(404)
    return int(value)


@blog.get('/blog')
def index():
    return listing()


@blog.get('/blog/category/<slug>')
def category(slug):
    topic = connection().execute('SELECT c.* FROM blog_categories c JOIN blog_category_slugs s ON s.category_id=c.id WHERE s.slug=?', (slug,)).fetchone()
    if not topic:
        abort(404)
    if topic['slug'] != slug:
        return redirect(url_for('blog.category',slug=topic['slug']),code=301)
    return listing(topic)


def listing(topic=None):
    page, query = page_number(), request.args.get('q', '').strip()[:100]
    page_size = 9
    spotlight_size = 3 if topic is None and not query else 0
    spotlight_count = spotlight_size if page == 1 else 0
    where, values = ["p.status='published'"], []
    if topic:
        where.append('p.category_id=?')
        values.append(topic['id'])
    if query:
        where.append("(p.title LIKE ? ESCAPE '\\' OR p.excerpt LIKE ? ESCAPE '\\' OR p.body LIKE ? ESCAPE '\\')")
        pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        values += [pattern] * 3
    clause = ' AND '.join(where)
    count = connection().execute('SELECT COUNT(*) FROM blog_posts p WHERE ' + clause, values).fetchone()[0]
    pages = max(1, math.ceil((count - spotlight_size) / page_size))
    if page > pages:
        abort(404)
    page_numbers = (range(1, pages + 1) if pages <= 7 else
                    sorted({1, pages, *range(max(1, page - 2), min(pages, page + 2) + 1)}))
    offset = (page - 1) * page_size + spotlight_size - spotlight_count
    posts = connection().execute('''SELECT p.*,c.title AS category_title,c.slug AS category_slug
        FROM blog_posts p LEFT JOIN blog_categories c ON c.id=p.category_id WHERE ''' + clause +
        ' ORDER BY p.featured DESC,p.published_at DESC,p.id DESC LIMIT ? OFFSET ?',
        (*values, page_size + spotlight_count, offset)).fetchall()
    path = url_for('blog.category', slug=topic['slug']) if topic else url_for('blog.index')
    canonical = path + ('?page=' + str(page) if page > 1 else '')
    structured = {'@context': 'https://schema.org', '@type': 'CollectionPage', 'name': topic['title'] if topic else 'مجله بومیا',
                  'url': current_app.config['PUBLIC_SITE_URL'] + canonical, 'inLanguage': 'fa-IR'}
    return render_template('blog/index.html', spotlight=posts[:spotlight_count], catalog=posts[spotlight_count:],
                           topics=topics(), topic=topic, query=query, page=page,
                           pages=pages, page_numbers=page_numbers, count=count, structured=structured,
                           **public_meta(canonical, noindex=bool(query)))


def get_post(post_id):
    post = connection().execute('''SELECT p.*,c.title AS category_title,c.slug AS category_slug FROM blog_posts p
        LEFT JOIN blog_categories c ON c.id=p.category_id WHERE p.id=?''', (post_id,)).fetchone()
    if not post:
        abort(404)
    return dict(post)


@blog.get('/blog/<slug>')
def article(slug):
    row = connection().execute('SELECT post_id FROM blog_slugs WHERE slug=?', (slug,)).fetchone()
    if not row:
        abort(404)
    post = get_post(row['post_id'])
    if post['status'] != 'published':
        abort(404)
    if post['slug'] != slug or 'comments_page' in request.args:
        target = post_path(post['slug'])
        query = urlencode([(name, value) for name, value in request.args.items(multi=True) if name != 'comments_page'])
        return redirect(f'{target}?{query}' if query else target, code=301)
    return article_page(post)


@blog.get('/admin/blog/<int:post_id>/preview')
def preview(post_id):
    return article_page(get_post(post_id), preview=True)


def article_page(post, preview=False):
    body, toc = render_body(post['body'], section_images_for(post['id']))
    related = connection().execute('''SELECT p.*,c.title AS category_title,c.slug AS category_slug FROM blog_posts p
        LEFT JOIN blog_categories c ON c.id=p.category_id WHERE p.status='published' AND p.id!=?
        ORDER BY (p.category_id IS ?) DESC,p.published_at DESC LIMIT 3''', (post['id'], post['category_id'])).fetchall()
    metadata = public_meta(post_path(post['slug']), cover_url(post), preview)
    article_schema = {'@type': 'BlogPosting', 'headline': post['title'], 'description': post['seo_description'] or post['excerpt'],
        'image': [metadata['share_image']], 'inLanguage': 'fa-IR', 'mainEntityOfPage': metadata['canonical_url'],
        'author': {'@type': 'Organization' if post['author'] == 'تحریریه بومیا' else 'Person', 'name': post['author'],
                   'url': current_app.config['PUBLIC_SITE_URL'] + url_for('website.about')},
        'publisher': {'@type': 'Organization', 'name': 'بومیا', 'url': current_app.config['PUBLIC_SITE_URL']},
        'datePublished': post['published_at'] or post['created_at'], 'dateModified': post['updated_at']}
    if post['author'] != 'تحریریه بومیا':
        article_schema['author'].pop('url', None)
    crumbs = [{'@type': 'ListItem', 'position': 1, 'name': 'بومیا', 'item': current_app.config['PUBLIC_SITE_URL']},
              {'@type': 'ListItem', 'position': 2, 'name': 'مجله بومیا', 'item': current_app.config['PUBLIC_SITE_URL'] + '/blog'},
              {'@type': 'ListItem', 'position': 3, 'name': post['title'], 'item': metadata['canonical_url']}]
    structured = {'@context': 'https://schema.org', '@graph': [article_schema, {'@type': 'BreadcrumbList', 'itemListElement': crumbs}]}
    return render_template('blog/article.html', post=post, body=body, toc=toc, related=related, preview=preview,
                           structured=structured, **metadata)


@blog.get('/blog/media/<name>')
def cover(name):
    if not re.fullmatch(r'[a-f0-9]{32}\.webp', name):
        abort(404)
    row = connection().execute("SELECT status FROM blog_posts WHERE cover_file=? OR preview_file=? UNION SELECT p.status FROM blog_posts p JOIN blog_section_images s ON s.post_id=p.id WHERE s.image_file=?", (name,name,name)).fetchone()
    if not row or (row['status'] != 'published' and not connection().execute('SELECT id FROM admins WHERE id=?', (session.get('admin_id'),)).fetchone()):
        abort(404)
    return send_file(Path(current_app.config['DATABASE']).parent / 'blog-images' / name, mimetype='image/webp', conditional=True, max_age=86400)


def save_cover(upload):
    data = upload.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise ValueError('حجم تصویر باید کمتر از ۵ مگابایت باشد.')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.format not in {'JPEG', 'PNG', 'WEBP'} or original.width * original.height > 25_000_000:
                    raise ValueError('یک تصویر JPG، PNG یا WebP با ابعاد مناسب انتخاب کنید.')
                image = ImageOps.exif_transpose(original).convert('RGB')
                image.thumbnail((1600, 1600))
                output = io.BytesIO()
                image.save(output, 'WEBP', quality=85)
    except (OSError, UnidentifiedImageError, Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise ValueError('فایل انتخاب‌شده یک تصویر معتبر نیست.') from None
    directory = Path(current_app.config['DATABASE']).parent / 'blog-images'
    directory.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(16) + '.webp'
    (directory / name).write_bytes(output.getvalue())
    return name


@blog.get('/admin/blog')
def admin():
    status, query = request.args.get('status', ''), request.args.get('q', '').strip()[:100]
    where, values = ['1=1'], []
    if status in STATUSES:
        where.append('p.status=?'); values.append(status)
    if query:
        where.append('instr(p.title,?)>0'); values.append(query)
    page = page_number()
    count = connection().execute('SELECT COUNT(*) FROM blog_posts p WHERE ' + ' AND '.join(where), values).fetchone()[0]
    pages = max(1, math.ceil(count / 20))
    if page > pages:
        abort(404)
    posts = connection().execute('''SELECT p.*,c.title AS category_title FROM blog_posts p LEFT JOIN blog_categories c ON c.id=p.category_id
        WHERE ''' + ' AND '.join(where) + ' ORDER BY p.updated_at DESC,p.id DESC LIMIT 20 OFFSET ?', (*values, (page - 1) * 20)).fetchall()
    counts = dict(connection().execute('SELECT status,COUNT(*) FROM blog_posts GROUP BY status'))
    return render_template('blog/admin.html', posts=posts, counts=counts, status=status, query=query, page=page, pages=pages)


@blog.route('/admin/blog/new', methods=['GET', 'POST'])
def new():
    return editor()


@blog.route('/admin/blog/<int:post_id>/edit', methods=['GET', 'POST'])
def edit(post_id):
    return editor(get_post(post_id))


def editor(existing=None):
    post = dict(existing or dict(title='', slug='', excerpt='', body='', author='تحریریه بومیا', category_id=None, status='draft',
        seo_title='', seo_description='', cover_file='', cover_alt='', preview_file='',preview_alt='',default_preview='',default_image=DEFAULT_IMAGE, featured=0, version=0))
    errors, status_code = [], 200
    if request.method == 'POST':
        for name in ('title', 'slug', 'excerpt', 'body', 'author', 'seo_title', 'seo_description', 'cover_alt', 'status'):
            post[name] = request.form.get(name, '').strip()
        post['preview_alt']=request.form.get('preview_alt',post['preview_alt']).strip()
        post['title'], post['seo_title'] = title_text(post['title']), title_text(post['seo_title'])
        post['slug'] = slugify(fa_digits(post['slug'] or post['title']))
        if re.search(r'[A-Za-z]',post['slug']):
            errors.append('آدرس مقاله را با حروف فارسی بنویسید یا خالی بگذارید تا از عنوان ساخته شود.')
        post['featured'] = int(request.form.get('featured') == '1')
        if request.form.get('remove_cover') == '1':
            post['cover_file'] = ''
        if request.form.get('remove_preview') == '1':
            post['preview_file']=''
        category_id = request.form.get('category_id', '')
        post['category_id'] = int(category_id) if category_id.isascii() and category_id.isdigit() else None
        if category_id and not connection().execute('SELECT id FROM blog_categories WHERE id=?', (post['category_id'],)).fetchone():
            errors.append('دسته‌بندی انتخاب‌شده معتبر نیست.')
        limits = {'title': (1, 160), 'slug': (1, 120), 'excerpt': (0, 500), 'body': (0, 100000), 'author': (1, 100),
                  'seo_title': (0, 80), 'seo_description': (0, 200), 'cover_alt': (0, 240), 'preview_alt': (0,240)}
        for name, (minimum, maximum) in limits.items():
            if not minimum <= len(post[name]) <= maximum:
                errors.append('طول یکی از فیلدها معتبر نیست؛ عنوان، نام نویسنده و آدرس را بررسی کنید.')
        if post['status'] not in STATUSES:
            errors.append('وضعیت مقاله معتبر نیست.')
        if post['status'] == 'published' and (len(post['body']) < 100 or not post['excerpt']):
            errors.append('برای انتشار، خلاصه و متن کامل مقاله (حداقل ۱۰۰ نویسه) را بنویسید.')
        upload = request.files.get('cover')
        if (upload and upload.filename or post['cover_file']) and not post['cover_alt']:
            errors.append('برای تصویر جلد، متن جایگزین بنویسید.')
        preview_upload=request.files.get('preview')
        if (preview_upload and preview_upload.filename or post['preview_file']) and not post['preview_alt']:
            errors.append('برای تصویر پیش‌نمایش، متن جایگزین بنویسید.')
        if existing and request.form.get('version') != str(existing['version']):
            errors.append('این مقاله در پنجره دیگری تغییر کرده است. صفحه را تازه کنید تا نسخه جدید را ببینید.')
            status_code = 409
        collision = connection().execute('SELECT post_id FROM blog_slugs WHERE slug=?', (post['slug'],)).fetchone()
        if collision and (not existing or collision['post_id'] != existing['id']):
            errors.append('این آدرس قبلاً برای مقاله دیگری استفاده شده است؛ آدرس تازه‌ای بنویسید.')
        new_uploads = []
        if not errors:
            for incoming,field in ((upload,'cover_file'),(preview_upload,'preview_file')):
                if incoming and incoming.filename:
                    try:
                        post[field]=save_cover(incoming)
                        new_uploads.append((field,post[field]))
                    except ValueError as error:
                        errors.append(str(error))
                        break
        if errors:
            for field,filename in new_uploads:
                (Path(current_app.config['DATABASE']).parent/'blog-images'/filename).unlink(missing_ok=True)
                post[field]=(existing or {}).get(field,'')
        if not errors:
            stamp = now()
            published = (existing or {}).get('published_at') or (stamp if post['status'] == 'published' else None)
            fields = ['title','slug','excerpt','body','author','category_id','status','seo_title','seo_description','cover_file','cover_alt','preview_file','preview_alt','featured']
            try:
                connection().execute('BEGIN IMMEDIATE')
                if existing:
                    result = connection().execute('UPDATE blog_posts SET ' + ','.join(name + '=?' for name in fields) +
                        ',updated_at=?,published_at=?,version=version+1 WHERE id=? AND version=?',
                        (*[post[name] for name in fields], stamp, published, existing['id'], existing['version']))
                    if not result.rowcount:
                        raise ValueError('نسخه مقاله تغییر کرده است. صفحه را تازه کنید.')
                    post_id = existing['id']
                else:
                    result = connection().execute('INSERT INTO blog_posts (' + ','.join(fields) + ',created_at,updated_at,published_at) VALUES (' + ','.join('?' for _ in range(len(fields)+3)) + ')',
                        (*[post[name] for name in fields], stamp, stamp, published))
                    post_id = result.lastrowid
                connection().execute('INSERT OR IGNORE INTO blog_slugs(slug,post_id) VALUES (?,?)', (post['slug'], post_id))
                connection().commit()
            except (sqlite3.IntegrityError, ValueError):
                connection().rollback()
                for field,filename in new_uploads:
                    (Path(current_app.config['DATABASE']).parent/'blog-images'/filename).unlink(missing_ok=True)
                    post[field]=(existing or {}).get(field,'')
                errors.append('آدرس یا نسخه مقاله تغییر کرده است؛ صفحه را تازه کنید و دوباره ذخیره کنید.')
                status_code = 409
            else:
                flash('مقاله ذخیره شد.' if post['status'] != 'published' else 'مقاله منتشر شد و به نقشه سایت اضافه شد.', 'success')
                return redirect(url_for('blog.edit', post_id=post_id))
        if status_code == 200:
            status_code = 422
    section_images = section_images_for(post['id']) if existing else []
    body, headings = render_body(post['body'], section_images)
    return render_template('blog/editor.html', post=post, topics=topics(), errors=errors, preview_body=body,
                           section_images=section_images,headings=headings), status_code


@blog.post('/admin/blog/<int:post_id>/archive')
def archive(post_id):
    post = get_post(post_id)
    if request.form.get('version') != str(post['version']):
        abort(409)
    connection().execute("UPDATE blog_posts SET status='archived',version=version+1,updated_at=? WHERE id=? AND version=?", (now(), post_id, post['version']))
    connection().commit()
    flash('مقاله بایگانی شد؛ از بخش ویرایش می‌توانید دوباره آن را منتشر کنید.', 'success')
    return redirect(url_for('blog.admin'))


@blog.route('/admin/blog/categories', methods=['GET', 'POST'])
def categories():
    error = ''
    if request.method == 'POST':
        title, description = title_text(request.form.get('title', '').strip()), request.form.get('description', '').strip()
        slug = slugify(fa_digits(request.form.get('slug', '') or title))
        category_id = request.form.get('id', '')
        try:
            if not title or len(title) > 80 or not slug or len(description) > 600:
                raise ValueError('عنوان و آدرس معتبر وارد کنید؛ توضیحات حداکثر ۶۰۰ نویسه است.')
            if category_id:
                old = connection().execute('SELECT * FROM blog_categories WHERE id=?', (category_id,)).fetchone()
                if not old:
                    abort(404)
                # Category URLs stay stable; article URL edits have explicit redirects.
                connection().execute('UPDATE blog_categories SET title=?,description=? WHERE id=?', (title, description, category_id))
            else:
                if re.search(r'[A-Za-z]',slug):
                    raise ValueError('آدرس موضوع را فارسی وارد کنید یا خالی بگذارید.')
                connection().execute('INSERT INTO blog_categories(title,slug,description) VALUES (?,?,?)', (title, slug, description))
                connection().execute('INSERT INTO blog_category_slugs VALUES (?,?)',(slug,connection().execute('SELECT last_insert_rowid()').fetchone()[0]))
            connection().commit()
            flash('دسته‌بندی ذخیره شد.', 'success')
            return redirect(url_for('blog.categories'))
        except (ValueError, sqlite3.IntegrityError) as exception:
            connection().rollback()
            error = str(exception) if isinstance(exception, ValueError) else 'این آدرس قبلاً ثبت شده است.'
    return render_template('blog/categories.html', topics=topics(), error=error), 422 if error else 200


@blog.post('/admin/blog/render-preview')
def render_preview():
    body = request.form.get('body', '')
    if len(body) > 100000:
        abort(413)
    post_id = request.form.get('post_id', '')
    images = section_images_for(int(post_id)) if post_id.isascii() and post_id.isdigit() else []
    html, toc = render_body(body, images)
    return jsonify(html=str(html), minutes=reading_time(body), toc=toc)


@blog.get('/blog/feed.xml')
def feed():
    origin = current_app.config['PUBLIC_SITE_URL']
    root = Element('rss', {'version': '2.0'})
    channel = SubElement(root, 'channel')
    for key, value in [('title', 'مجله بومیا'), ('link', origin+'/blog'), ('description', 'ایده‌ها و راهنمای تصویرسازی با هوش مصنوعی'), ('language', 'fa-ir')]:
        SubElement(channel, key).text = value
    from email.utils import format_datetime
    for post in connection().execute("SELECT * FROM blog_posts WHERE status='published' ORDER BY published_at DESC,id DESC LIMIT 30"):
        item = SubElement(channel, 'item')
        for key, value in [('title', post['title']), ('link', origin+post_path(post['slug'])), ('guid', origin+'/blog#post-'+str(post['id'])),
                           ('description', post['excerpt']), ('pubDate', format_datetime(datetime.fromisoformat(post['published_at'])))]:
            SubElement(item, key).text = value
    return Response(tostring(root, encoding='utf-8', xml_declaration=True), mimetype='application/rss+xml')
