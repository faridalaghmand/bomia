"""Signed-in community feed and opt-in sharing controls."""

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for

from community import COMMENT_LENGTH, Community
from customer_routes import active_customer
from web_studio import JOB_ID


community = Blueprint("community", __name__, url_prefix="/community")
FEED_SIZE = 12
COMMENTS_SIZE = 24


@community.before_request
def require_member():
    if not active_customer():
        if request.endpoint == "community.image":
            abort(404)
        return redirect(url_for("customers.sign_in"), code=303)


def page_offset(size, values):
    page = max(1, values.get("page", 1, type=int))
    offset = (page - 1) * size
    if offset >= 2**63:
        abort(404)
    return page, offset


def post_identity(post_id):
    if not JOB_ID.fullmatch(post_id):
        abort(404)
    return current_app.extensions["community"], active_customer()["id"]


@community.get("")
def index():
    page, offset = page_offset(FEED_SIZE, request.args)
    posts = current_app.extensions["community"].feed(active_customer()["id"], FEED_SIZE + 1, offset)
    if page > 1 and not posts:
        abort(404)
    return render_template("website/community_feed.html", posts=posts[:FEED_SIZE], page=page, previous=page - 1,
                           next_page=page + 1 if len(posts) > FEED_SIZE else None)


@community.get("/<post_id>")
def detail(post_id):
    service, viewer = post_identity(post_id)
    page, offset = page_offset(COMMENTS_SIZE, request.args)
    post, comments = service.detail(viewer, post_id, COMMENTS_SIZE + 1, offset)
    if not post or (page > 1 and not comments):
        abort(404)
    return render_template("website/community_post.html", post=post, comments=comments[:COMMENTS_SIZE],
                           previous=page - 1, next_page=page + 1 if len(comments) > COMMENTS_SIZE else None,
                           comment_length=COMMENT_LENGTH)


@community.get("/<post_id>/image")
def image(post_id):
    service, _ = post_identity(post_id)
    result = service.image(post_id)
    if result is None:
        abort(404)
    return Response(result, mimetype="image/webp")


@community.post("/share/<job_id>")
def share(job_id):
    service, owner = post_identity(job_id)
    action = request.form.get("action")
    if action not in {"share", "unshare"}:
        abort(400)
    if not service.share(owner, job_id, visible=action == "share"):
        abort(404)
    flash("تصویر در گالری اعضا منتشر شد." if action == "share" else "تصویر از گالری اعضا برداشته شد.", "sharing")
    return redirect(url_for("studio.job", job_id=job_id, _anchor="share-image"), code=303)


@community.post("/<post_id>/like")
def like(post_id):
    service, actor = post_identity(post_id)
    value = request.form.get("liked")
    if value not in {"0", "1"}:
        abort(400)
    if not service.like(post_id, actor, value == "1"):
        abort(404)
    if request.form.get("from_feed") == "1":
        page, _ = page_offset(FEED_SIZE, request.form)
        return redirect(url_for(".index", page=page if page > 1 else None, _anchor=f"post-{post_id}"), code=303)
    return redirect(url_for(".detail", post_id=post_id), code=303)


@community.post("/<post_id>/comments")
def comment(post_id):
    service, actor = post_identity(post_id)
    body = request.form.get("comment", "").strip()
    if not body or len(body) > COMMENT_LENGTH or "\x00" in body:
        flash("نظر باید بین ۱ تا ۵۰۰ نویسه باشد.", "community")
    elif not service.comment(post_id, actor, body):
        abort(404)
    return redirect(url_for(".detail", post_id=post_id, _anchor="comments"), code=303)


@community.post("/<post_id>/comments/<int:comment_id>/remove")
def remove_comment(post_id, comment_id):
    service, actor = post_identity(post_id)
    if not 0 < comment_id < 2**63 or not service.remove_comment(post_id, actor, comment_id):
        abort(404)
    return redirect(url_for(".detail", post_id=post_id, _anchor="comments"), code=303)


def register_community(app):
    studio = app.extensions.get("web_images")
    if studio is not None:
        app.extensions["community"] = Community(studio.db)
        app.register_blueprint(community)
