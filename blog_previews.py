"""Separate landscape artwork for article cards, installed once."""
PREVIEWS = {
    'better-image-prompts': ('prompt.webp','پرتره مرد کنار پنجره کافه با نور آبی و کهربایی'),
    'ai-product-image-composition': ('product.webp','شیشه عطر آبی کامل روی پایه با پس‌زمینه لیمویی'),
    'choose-a-portrait-photo': ('portrait.webp','پرتره کامل سر و شانه مرد عینکی با پیراهن قهوه‌ای'),
    'birthday-photo-ideas': ('birthday.webp','مرد خندان کنار کیک تولد در فضای گرم کافه'),
}


def seed_previews(db):
    db.execute('BEGIN IMMEDIATE')
    fresh=db.execute("INSERT OR IGNORE INTO blog_migrations VALUES ('landscape_card_previews_v1')").rowcount
    if fresh:
        for slug,(filename,alt) in PREVIEWS.items():
            row=db.execute('SELECT post_id FROM blog_slugs WHERE slug=?',(slug,)).fetchone()
            if row:
                db.execute("UPDATE blog_posts SET default_preview=?,preview_alt=? WHERE id=? AND preview_file='' AND default_preview=''",
                           ('images/blog/previews/'+filename,alt,row[0]))
    db.commit()
