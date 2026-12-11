"""Authenticated browser entry points for submitting and downloading website images."""
import io
import re
import secrets

from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from PIL import Image

from bot_common import BotError
from bot_credits import IMAGE_CREDIT_COST
from codex_images import output_size_for_prompt
from customer_routes import active_customer
from gallery_examples import BY_SLUG, EXAMPLES, category_for_payload
from image_requests import request_preview
from studio_thumbnails import studio_comparison, thumbnail_for_style
from web_images import JOB_LABELS, STUDIO_UPLOAD_LIMIT_MB, WebImages

studio = Blueprint("studio", __name__, url_prefix="/studio")
JOB_ID = re.compile(r"[a-f0-9]{32}")
CATEGORY_ID = re.compile(r"[1-9][0-9]{0,14}")
STYLE_PREVIEWS = {example.style: example for example in reversed(EXAMPLES)}
FEATURED_STYLE_TITLES = ("تولد پرنسسی", "مینیمال و آتلیه‌ای", "پرتره حرفه‌ای", "عکاسی محصول", "آواتار فانتزی")
JOB_FEATURE = BY_SLUG["birthday-lilac"]
JOB_IDEAS = tuple(BY_SLUG[slug] for slug in ("yalda-lamplight", "portrait-editorial", "product-perfume-spraying"))


def job_tokens():
    return URLSafeTimedSerializer(current_app.secret_key, salt="bomia-studio-form")


def start_context(comparison=None):
    service = current_app.extensions.get("web_images")
    account = active_customer()
    context = {"studio_available": service is not None, "studio_account": account, "image_cost": IMAGE_CREDIT_COST}
    if not service or not account:
        return context
    menu = service.pipeline.bot.menu
    example_style = category_for_payload(comparison.payload, menu) if comparison else None
    category = menu.generation_option(example_style["id"]) if example_style else None
    styles = {str(style["id"]): style for style in service.styles()}
    chosen = styles.get(request.args.get("style")) or styles.get(str(category["id"]) if category else "")
    groups = {}
    for style in styles.values():
        if comparison and comparison.style == style["title"]:
            example = studio_comparison(comparison)
        else:
            example = studio_comparison(title=style["title"]) or studio_comparison(STYLE_PREVIEWS.get(style["title"]))
        style["example"] = example
        style["thumbnail"] = thumbnail_for_style(style["title"]) or (example.after if example else None)
        groups.setdefault(style["group_id"], {"label": style["group"], "styles": []})["styles"].append(style)
    illustrated = {style["title"]: style for style in styles.values() if style["example"]}
    featured = [illustrated[title] for title in FEATURED_STYLE_TITLES if title in illustrated]
    if not featured:
        featured = list(illustrated.values())[:5]
    return dict(context, style_groups=groups, featured_styles=featured, selected_style=chosen,
                upload_limit_mb=STUDIO_UPLOAD_LIMIT_MB,
                balance=service.balance(account["id"]), job_token=job_tokens().dumps([account["id"], secrets.token_hex(16)]),
                recent=service.recent(account["id"]), labels=JOB_LABELS)


@studio.post("/jobs")
def submit():
    service = current_app.extensions.get("web_images")
    if not service:
        abort(404)
    account = active_customer()
    if not account:
        return redirect(url_for("customers.sign_in", studio=1), code=303)
    style = request.form.get("style", "")
    try:
        owner, job_id = job_tokens().loads(request.form.get("job_token", ""), max_age=3600)
    except BadData:
        owner, job_id = None, ""
    if owner != account["id"] or not CATEGORY_ID.fullmatch(style):
        flash("صفحه را تازه کن، یک سبک انتخاب کن و دوباره تلاش کن.", "studio_error")
        return redirect(url_for("website.start"), code=303)
    try:
        service.submit(account["id"], job_id, int(style), request.files.get("photo"))
    except BotError as error:
        flash(str(error), "studio_error")
        return redirect(url_for("website.start", style=style), code=303)
    if not current_app.config["EXTERNAL_BOT_WORKER"]:
        service.kick()
    return redirect(url_for(".job", job_id=job_id), code=303)


@studio.get("/jobs/<job_id>")
def job(job_id):
    service = current_app.extensions.get("web_images")
    account = active_customer()
    if not service or not JOB_ID.fullmatch(job_id) or not account:
        abort(404)
    job = service.job(account["id"], job_id)
    if not job:
        abort(404)
    pending = job["state"] in {"queued", "generating"}
    if pending and not current_app.config["EXTERNAL_BOT_WORKER"]:
        service.kick()
    community = current_app.extensions["community"]
    shared = community.shares([job_id]).get(job_id) if job["state"] == "ready" else None
    result_size = output_size_for_prompt(job["prompt"])
    if result_size is None and job["state"] == "ready":
        result = service.result(account["id"], job_id)
        if result:
            with Image.open(io.BytesIO(result)) as generated:
                result_size = generated.size
    context = dict(job=job, label=JOB_LABELS[job["state"]], pending=pending, shared=shared,
                   result_size=result_size)
    if request.args.get("fragment") == "status":
        return render_template("website/studio_job_status.html", **context)
    return render_template("website/studio_job.html", featured=JOB_FEATURE, ideas=JOB_IDEAS,
                           member_posts=community.feed(account["id"], 3, 0),
                           previous_results=service.previous_results(account["id"], job_id), **context)


@studio.get("/jobs/<job_id>/image")
def image(job_id):
    service = current_app.extensions.get("web_images")
    account = active_customer()
    if not service or not JOB_ID.fullmatch(job_id) or not account:
        abort(404)
    result = service.result(account["id"], job_id)
    if result is None:
        abort(404)
    download = request.args.get("download") == "1"
    if not download and request.args.get("thumbnail") == "1":
        result = request_preview(result, size=(360, 360))
        if result is None:
            abort(404)
    # Serve in-memory results without invoking LiteSpeed's descriptor-based file wrapper.
    response = Response(result, mimetype="image/webp")
    disposition = "attachment" if download else "inline"
    response.headers.set("Content-Disposition", disposition, filename="bomia.webp")
    return response.make_conditional(request, accept_ranges=True, complete_length=len(result))


def register_web_studio(app, bot):
    app.register_blueprint(studio)
    if app.config["WEBSITE_IMAGE_GENERATION"] and bot.customer_accounts and bot.image_requests:
        app.extensions["web_images"] = WebImages(bot.image_requests)
