"""Add the Persian magazine collection to an initialized Bomia database."""

import argparse
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from blog_locale import persian_slug
from weblog import now, post_path, render_body


ROOT = Path(__file__).resolve().parent
COLLECTION = 'persian_magazine_v1'
TOPICS = {
    'sharing': ('آماده‌سازی و اشتراک', 'آماده‌سازی عکس برای نمایش، چاپ یا ارسال و بررسی نتیجهٔ ویرایش.'),
    'family': ('خانواده و خاطره', 'راهنمای عکس‌های خانوادگی، پرترهٔ کودک و نگه‌داری عکس‌های آلبوم.'),
    'products': ('تصویر محصول', 'نور، رنگ، بافت و معرفی دقیق محصول در عکس فروشگاه.'),
    'prompts': ('پرامپت و ایده', 'راهنمای ساخت و ویرایش تصویر با هوش مصنوعی، از کادر تا شباهت چهره.'),
    'occasions': ('مناسبت‌ها', 'ایدهٔ عکس و کارت برای تولد، یلدا، نوروز و سالگرد.'),
    'photo-guides': ('راهنمای عکس', 'نور، ژست و انتخاب عکس برای پرتره و پروفایل.'),
}
FEATURED = {'ایده-عکس-شب-یلدا', 'عکس-پروفایل-با-گوشی', 'پرامپت-حفظ-شباهت-چهره'}


def read_collection():
    articles = []
    static = ROOT / 'static'
    for name, (category, description) in TOPICS.items():
        source = ROOT / 'content' / 'magazine' / (name + '.md')
        entries = re.split(r'^@@\|', source.read_text(encoding='utf-8'), flags=re.M)
        if entries[0].strip() or len(entries) != 6:
            raise ValueError(f'Expected five articles in {source.name}')
        for entry in entries[1:]:
            header, body = entry.split('\n', maxsplit=1)
            slug, title, excerpt, cover, asset, alt, related = header.strip().split('|')
            if not slug or slug != persian_slug(slug) or not all((title, excerpt, alt, related)):
                raise ValueError(f'Invalid article metadata in {source.name}: {slug}')
            for path in (static / 'images' / 'website' / cover, static / asset):
                if not path.resolve().is_relative_to(static.resolve()) or not path.is_file():
                    raise ValueError(f'Missing magazine image: {path}')
            body = body.strip()
            _, headings = render_body(body)
            if not body or len(headings) < 2:
                raise ValueError(f'Missing article sections: {slug}')
            articles.append(dict(slug=slug, title=title, excerpt=excerpt, cover=cover, asset=asset,
                                 alt=alt, related=related, body=body, heading=headings[1]['title'],
                                 category=category, category_description=description))
    titles = {article['slug']: article['title'] for article in articles}
    if len(titles) != len(articles) or len(set(titles.values())) != len(articles):
        raise ValueError('Duplicate magazine slug or title')
    if len({article['excerpt'] for article in articles}) != len(articles):
        raise ValueError('Duplicate magazine summary')
    for article in articles:
        related = article['related']
        if related == article['slug'] or related not in titles:
            raise ValueError(f'Invalid related article: {related}')
        article['body'] += f'\n\nهمچنین بخوانید [«{titles[related]}»]({post_path(related)}).'
    return articles


def category_id_for(db, article):
    category = article['category']
    slug = persian_slug(category)
    existing = db.execute('SELECT id FROM blog_categories WHERE slug=?', (slug,)).fetchone()
    if existing:
        category_id = existing[0]
    else:
        category_id = db.execute('INSERT INTO blog_categories(title,slug,description) VALUES (?,?,?)',
                                 (category, slug, article['category_description'])).lastrowid
    db.execute('INSERT OR IGNORE INTO blog_category_slugs(slug,category_id) VALUES (?,?)', (slug, category_id))
    if db.execute('SELECT category_id FROM blog_category_slugs WHERE slug=?', (slug,)).fetchone()[0] != category_id:
        raise ValueError(f'Category slug is already reserved: {slug}')
    return category_id


def import_collection(database):
    articles = read_collection()
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=rw', uri=True, timeout=15)) as db:
        db.execute('PRAGMA foreign_keys=ON')
        with db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM blog_migrations WHERE name=?', (COLLECTION,)).fetchone():
                return 0
            stamp = now()
            for article in articles:
                slug = article['slug']
                if db.execute('SELECT 1 FROM blog_slugs WHERE slug=?', (slug,)).fetchone():
                    raise ValueError(f'Article slug is already reserved: {slug}')
                post_id = db.execute('''INSERT INTO blog_posts
                    (title,slug,excerpt,body,category_id,status,seo_title,seo_description,default_image,
                     cover_alt,featured,created_at,updated_at,published_at)
                    VALUES (?,?,?,?,?,'published',?,?,?,?,?,?,?,?)''',
                    (article['title'], slug, article['excerpt'], article['body'], category_id_for(db, article),
                     article['title'], article['excerpt'], article['cover'], 'تصویر نمونه برای ' + article['title'],
                     int(slug in FEATURED), stamp, stamp, stamp)).lastrowid
                db.execute('INSERT INTO blog_slugs(slug,post_id) VALUES (?,?)', (slug, post_id))
                db.execute('INSERT INTO blog_section_images(post_id,heading,asset,alt,caption) VALUES (?,?,?,?,?)',
                           (post_id, article['heading'], article['asset'], article['alt'],
                            article['alt'] + '، تصویر نمونهٔ بومیا'))
            db.execute('INSERT INTO blog_migrations(name) VALUES (?)', (COLLECTION,))
    return len(articles)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, type=Path)
    args = parser.parse_args()
    inserted = import_collection(args.database)
    print(f'Published {inserted} magazine articles.' if inserted else 'The magazine collection is already installed.')
