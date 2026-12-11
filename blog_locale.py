"""Persian weblog presentation and a one-time URL migration."""
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import jdatetime

DIGITS = str.maketrans('0123456789٠١٢٣٤٥٦٧٨٩', '۰۱۲۳۴۵۶۷۸۹۰۱۲۳۴۵۶۷۸۹')


def fa_digits(value):
    return str(value).translate(DIGITS)


def title_text(value):
    return fa_digits(value).replace('؛', '،')


def jalali_date(value):
    if not value:
        return ''
    local = datetime.fromisoformat(value).astimezone(ZoneInfo('Asia/Tehran'))
    date = jdatetime.date.fromgregorian(date=local.date(), locale=jdatetime.FA_LOCALE)
    return fa_digits(date.strftime('%d %B %Y'))


def persian_slug(value, fallback='نوشته'):
    from weblog import slugify
    slug = slugify(title_text(value))
    slug = re.sub(r'[^\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff-]', '', slug)
    slug = re.sub('-+', '-', slug).strip('-')
    return slug or fallback


def migrate_persian_blog(db):
    db.execute('CREATE TABLE IF NOT EXISTS blog_category_slugs(slug TEXT PRIMARY KEY,category_id INTEGER NOT NULL)')
    db.execute('INSERT OR IGNORE INTO blog_category_slugs SELECT slug,id FROM blog_categories')
    db.commit()
    db.execute('BEGIN IMMEDIATE')
    fresh = db.execute("INSERT OR IGNORE INTO blog_migrations VALUES ('persian_editorial_v1')").rowcount
    if fresh:
        for post in db.execute('SELECT * FROM blog_posts').fetchall():
            title = title_text(post['title'])
            base = persian_slug(title, 'نوشته-' + fa_digits(post['id']))
            slug, suffix = base, 1
            while db.execute('SELECT 1 FROM blog_slugs WHERE slug=? AND post_id!=?', (slug,post['id'])).fetchone():
                suffix += 1
                slug = base[:110] + '-' + fa_digits(suffix)
            db.execute('INSERT OR IGNORE INTO blog_slugs VALUES (?,?)', (post['slug'],post['id']))
            db.execute('INSERT OR IGNORE INTO blog_slugs VALUES (?,?)', (slug,post['id']))
            db.execute('UPDATE blog_posts SET title=?,seo_title=?,slug=?,updated_at=?,version=version+1 WHERE id=?',
                       (title,title_text(post['seo_title']),slug,datetime.now(timezone.utc).isoformat(timespec='seconds'),post['id']))
        for category in db.execute('SELECT * FROM blog_categories').fetchall():
            base = persian_slug(category['title'], 'موضوع-' + fa_digits(category['id']))
            slug, suffix = base, 1
            while db.execute('SELECT 1 FROM blog_category_slugs WHERE slug=? AND category_id!=?',(slug,category['id'])).fetchone():
                suffix += 1
                slug = base[:110] + '-' + fa_digits(suffix)
            db.execute('INSERT OR IGNORE INTO blog_category_slugs VALUES (?,?)',(slug,category['id']))
            db.execute('UPDATE blog_categories SET title=?,slug=? WHERE id=?',(title_text(category['title']),slug,category['id']))
    db.commit()
