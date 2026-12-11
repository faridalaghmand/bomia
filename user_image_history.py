"""Admin browsing for generated results retained by Bomia."""

from contextlib import closing

from flask import Blueprint, Response, abort, current_app, render_template, request

from image_archive import install_image_archive
from web_studio import JOB_ID

history = Blueprint("user_images", __name__, url_prefix="/admin/users")
PAGE_SIZE = 24
SOURCES = {"telegram", "web"}


def gallery_user(chat_id):
    if not 0 < chat_id < 2**63:
        abort(404)
    bot = current_app.extensions["telegram_bot"]
    bot_id = bot.status()["bot_id"]
    user = bot.audience.user(bot_id, chat_id) if bot_id else None
    if user is None:
        abort(404)
    return bot, user, (bot_id, chat_id)


def image_page():
    page = max(1, request.args.get("page", 1, type=int))
    offset = (page - 1) * PAGE_SIZE
    if offset >= 2**63:
        abort(404)
    return page, offset


def render_history(user, images, page, image_endpoint, **route_args):
    if page > 1 and not images:
        abort(404)
    return render_template("user_image_history.html", user=user, images=images[:PAGE_SIZE],
                           image_endpoint=image_endpoint, route_args=route_args,
                           previous=page - 1, next_page=page + 1 if len(images) > PAGE_SIZE else None)


@history.get("/<int:chat_id>/images")
def index(chat_id):
    bot, user, identity = gallery_user(chat_id)
    page, offset = image_page()
    with closing(bot._db()) as db:
        images = db.execute("""SELECT job_id AS id, style, created_at, source FROM admin_image_results
            WHERE bot_id=? AND chat_id=? ORDER BY created_at DESC, source, job_id LIMIT ? OFFSET ?""",
                            (*identity, PAGE_SIZE + 1, offset)).fetchall()
    return render_history(user, images, page, "user_images.image", chat_id=chat_id)


@history.get("/<int:chat_id>/images/<source>/<job_id>")
def image(chat_id, source, job_id):
    if source not in SOURCES or not JOB_ID.fullmatch(job_id):
        abort(404)
    bot, _, identity = gallery_user(chat_id)
    with closing(bot._db()) as db:
        row = db.execute("""SELECT image FROM admin_image_results
            WHERE source=? AND job_id=? AND bot_id=? AND chat_id=?""", (source, job_id, *identity)).fetchone()
    if row is None:
        abort(404)
    return Response(row[0], mimetype="image/webp")


def website_account(db, account_id):
    if not 0 < account_id < 2**63 or not has_table(db, "customer_accounts"):
        abort(404)
    user = db.execute("SELECT id, phone FROM customer_accounts WHERE id=?", (account_id,)).fetchone()
    if user is None:
        abort(404)
    return user


def has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


@history.get("/website/<int:account_id>/images")
def customer_index(account_id):
    page, offset = image_page()
    bot = current_app.extensions["telegram_bot"]
    with closing(bot._db()) as db:
        user = website_account(db, account_id)
        images = db.execute("""SELECT id, style, COALESCE(finished_at, created_at) AS created_at, 'web' AS source
            FROM web_image_jobs WHERE account_id=? AND state='ready' AND image IS NOT NULL
            ORDER BY created_at DESC, id LIMIT ? OFFSET ?""",
                            (account_id, PAGE_SIZE + 1, offset)).fetchall() if has_table(db, "web_image_jobs") else []
    return render_history(dict(user), images, page, "user_images.customer_image", account_id=account_id)


@history.get("/website/<int:account_id>/images/<source>/<job_id>")
def customer_image(account_id, source, job_id):
    if source != "web" or not JOB_ID.fullmatch(job_id):
        abort(404)
    bot = current_app.extensions["telegram_bot"]
    with closing(bot._db()) as db:
        website_account(db, account_id)
        if not has_table(db, "web_image_jobs"):
            abort(404)
        row = db.execute("""SELECT image FROM web_image_jobs
            WHERE account_id=? AND id=? AND state='ready' AND image IS NOT NULL""", (account_id, job_id)).fetchone()
    if row is None:
        abort(404)
    return Response(row[0], mimetype="image/webp")


def register_user_image_history(app, login_required):
    bot = app.extensions["telegram_bot"]
    install_image_archive(bot._db, telegram=bot.image_requests is not None, web="web_images" in app.extensions)
    app.register_blueprint(history)
    for endpoint in ("user_images.index", "user_images.image", "user_images.customer_index", "user_images.customer_image"):
        app.view_functions[endpoint] = login_required(app.view_functions[endpoint])
