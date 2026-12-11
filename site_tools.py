"""Public analytics settings and search-engine discovery helpers."""
import os
import re
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

from flask import Response, redirect, request, url_for

from gallery_examples import BY_URL_SLUG, EXAMPLES
from public_site import GALLERY_CATEGORIES, OCCASIONS, find_occasion

GA_ID = re.compile(r"G-[A-Z0-9]{4,20}\Z")


def analytics_settings(connection, config):
    stored = dict(connection.execute("SELECT name, value FROM site_settings"))
    measurement_id = stored.get("ga4_id", config.get("GA4_MEASUREMENT_ID", "")).strip().upper()
    return {
        "ga4_id": measurement_id if GA_ID.fullmatch(measurement_id) else "",
        "enabled": stored.get("ga4_enabled", "1" if measurement_id else "0") == "1",
        "verification": stored.get("google_verification", ""),
    }


def register_site_tools(app, db):
    app.config.setdefault("GA4_MEASUREMENT_ID", os.getenv("GA4_MEASUREMENT_ID", ""))
    origin = os.getenv("PUBLIC_SITE_URL", "https://bomia.ir").rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or parsed.path:
        raise ValueError("PUBLIC_SITE_URL must be an origin, such as https://bomia.ir")
    app.config.setdefault("PUBLIC_SITE_URL", origin)
    canonical = urlsplit(app.config["PUBLIC_SITE_URL"])
    with app.app_context():
        db().execute("CREATE TABLE IF NOT EXISTS site_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db().commit()

    @app.before_request
    def canonical_public_host():
        endpoint = request.endpoint or ""
        public = endpoint in {"index", "robots", "sitemap"} or endpoint.startswith(("website.", "blog."))
        if (public and not request.path.startswith("/admin/") and request.method in {"GET", "HEAD"}
                and request.host.lower() == f"www.{canonical.netloc.lower()}"
                and not canonical.hostname.startswith("www.")):
            path = request.full_path if request.query_string else request.path
            return redirect(app.config["PUBLIC_SITE_URL"] + path, 301)

    @app.context_processor
    def site_metadata():
        if request.endpoint not in {"index", "blog.preview"} and not ((request.endpoint or "").startswith(("website.", "blog.")) and not request.path.startswith('/admin')):
            return {}
        settings = analytics_settings(db(), app.config)
        if request.endpoint == "blog.preview":
            settings = {"enabled": False, "ga4_id": "", "verification": ""}
        origin = app.config["PUBLIC_SITE_URL"]
        endpoint = request.endpoint or ''
        route_args = request.view_args or {}
        path = url_for(endpoint, **route_args) if endpoint.startswith('website.') else request.path
        occasion = find_occasion(route_args.get('slug')) if endpoint == 'website.occasion' else None
        example = BY_URL_SLUG.get(route_args.get('slug')) if endpoint == 'website.gallery_example' else None
        image = example.result_image if example else "images/website/" + (occasion["image"] if occasion else "hero-warm.jpg")
        return {"tracking": settings, "canonical_url": origin + path,
                "share_image": origin + url_for("static", filename=image),
                "page_noindex": endpoint == "website.start" or bool(request.args.get("q") or request.args.get("group"))}

    @app.get("/robots.txt")
    def robots():
        return Response("User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /mini-app\n\nSitemap: " +
                        app.config["PUBLIC_SITE_URL"] + "/sitemap.xml\n", mimetype="text/plain")

    @app.get("/sitemap.xml")
    def sitemap():
        root = Element("urlset", {
            "xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9",
            "xmlns:image": "http://www.google.com/schemas/sitemap-image/1.1",
        })
        origin = app.config["PUBLIC_SITE_URL"]

        def append_images(node, paths):
            for path in dict.fromkeys(paths):
                image = SubElement(node, "image:image")
                SubElement(image, "image:loc").text = origin + path

        paths = [url_for('index'), url_for('blog.index')]
        if "web_images" in app.extensions:
            paths.append(url_for('website.start'))
        paths += [url_for('website.' + endpoint) for endpoint in ('gallery', 'how_it_works', 'about', 'faq', 'contact', 'privacy')]
        paths += [url_for('website.gallery', category=slug) for slug in GALLERY_CATEGORIES]
        for example in EXAMPLES:
            node = SubElement(root, "url")
            SubElement(node, "loc").text = origin + url_for('website.gallery_example', slug=example.url_slug)
            append_images(node, (
                url_for("static", filename=example.source_image),
                url_for("static", filename=example.result_image),
            ))
        paths += [url_for('website.occasion', slug=item['url_slug']) for item in OCCASIONS]
        from weblog import cover_url, post_path, section_image_url
        posts = db().execute("""SELECT id,slug,updated_at,default_image,cover_file
                              FROM blog_posts WHERE status='published'""").fetchall()
        sections = {}
        for image in db().execute("""SELECT s.post_id,s.image_file,s.asset FROM blog_section_images s
                                    JOIN blog_posts p ON p.id=s.post_id WHERE p.status='published'"""):
            sections.setdefault(image["post_id"], []).append(section_image_url(image))
        for post in posts:
            node = SubElement(root, "url")
            SubElement(node, "loc").text = origin + post_path(post["slug"])
            SubElement(node, "lastmod").text = post["updated_at"]
            append_images(node, [cover_url(post), *sections.get(post["id"], ())])
        for category in db().execute("SELECT c.slug FROM blog_categories c WHERE EXISTS (SELECT 1 FROM blog_posts p WHERE p.category_id=c.id AND p.status='published')"):
            paths.append(url_for('blog.category', slug=category['slug']))
        for path in paths:
            SubElement(SubElement(root, "url"), "loc").text = origin + path
        return Response(tostring(root, encoding="utf-8", xml_declaration=True), mimetype="application/xml")

    @app.after_request
    def private_pages_noindex(response):
        if request.path.startswith(("/admin", "/mini-app")) or response.status_code >= 400:
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response
