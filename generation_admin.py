"""Authenticated image requests for the active Telegram profile."""

from flask import Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from bot_common import BotError
from image_requests import ImageRequests, STATE_LABELS
from image_safety import MODULES, REVIEWS

panel = Blueprint("generation", __name__)


def register_generation(app, login_required):
    if app.config["BOT_ENVIRONMENT"] != "local" and not app.config["WEBSITE_IMAGE_GENERATION"]:
        return
    bot = app.extensions["telegram_bot"]
    bot.image_requests = ImageRequests(bot, app.extensions["image_safety"], app.config.get("IMAGE_GENERATOR"))
    app.register_blueprint(panel)
    for name in ("index", "detail", "preview", "prompt_test", "prompt_test_status", "prompt_test_image"):
        endpoint = f"generation.{name}"
        app.view_functions[endpoint] = login_required(app.view_functions[endpoint])


def service_and_bot_id():
    bot = current_app.extensions["telegram_bot"]
    return bot.image_requests, bot._settings()["bot_id"]


def find_job(job_id):
    service, bot_id = service_and_bot_id()
    job = service.get(bot_id, job_id)
    if job is None:
        abort(404)
    return service, job


@panel.get("/admin/image-requests")
def index():
    service, bot_id = service_and_bot_id()
    return render_template("image_requests.html", jobs=service.list(bot_id),
                           available=bool(service.generator.executable()), states=STATE_LABELS)


@panel.route("/admin/image-requests/<job_id>", methods=["GET", "POST"])
def detail(job_id):
    service, job = find_job(job_id)
    active_reviews = [item for item in MODULES if item["id"] in REVIEWS
                      and item["id"] in service.safety.settings()["selected"]]
    answers = {}
    if request.method == "POST":
        if not service.bot.background_allowed:
            abort(409, description="پردازش درخواست‌ها در سرویس ربات انجام می‌شود.")
        action = request.form.get("action")
        if action not in {"approve", "reject"} or request.form.get("stage") != job["state"]:
            abort(409, description="مرحله درخواست تغییر کرده است. صفحه را تازه کنید.")
        answers = {item["id"]: request.form.get(f"review_{item['id']}", "") for item in active_reviews}
        try:
            service.review(job, answers, reject=action == "reject")
        except BotError as error:
            flash(str(error), "error")
            job = service.get(job["bot_id"], job["id"]) or job
        else:
            return redirect(url_for("generation.index"))
    return render_template("image_requests.html", job=job, states=STATE_LABELS,
                           checks=active_reviews, reviews=REVIEWS, answers=answers)


@panel.get("/admin/image-requests/<job_id>/preview", defaults={"kind": None})
@panel.get("/admin/image-requests/<job_id>/preview/<kind>")
def preview(job_id, kind):
    if kind is None:
        service, job = find_job(job_id)
        if job["state"] not in {"input", "output"}:
            abort(404)
        bot_id, kind = job["bot_id"], job["state"]
    else:
        service, bot_id = service_and_bot_id()
    data = service.get_preview(bot_id, job_id, kind)
    if not data:
        abort(404)
    return Response(data, mimetype='image/webp')


def final_styles(menu):
    catalog = {item['id']: item for item in menu.all_categories()}
    parents = {item['parent_id'] for item in catalog.values()}
    styles = {}
    for item in catalog.values():
        if item['parent_id'] is None or item['id'] in parents or item['shortcut_target_id']:
            continue
        parent = catalog.get(item['parent_id'])
        if parent is None:
            continue
        root = catalog.get(parent['parent_id'])
        path = (root, parent, item) if root else (parent, item)
        styles[item['id']] = {'label': ' / '.join(menu.label(part) for part in path),
                              'prompt': item['generation_prompt']}
    return styles


def test_view(test):
    if not test:
        return None
    return {
        'state': test['state'], 'error': test['error'],
        'input_url': url_for('generation.prompt_test_image', test_id=test['id'], kind='input'),
        'output_url': (url_for('generation.prompt_test_image', test_id=test['id'], kind='output')
                       if test['state'] == 'ready' else None),
        'status_url': url_for('generation.prompt_test_status', test_id=test['id']),
    }


def prompt_test_page(draft=None, *, error=None, status=200):
    bot = current_app.extensions['telegram_bot']
    service = bot.image_requests.prompt_tests
    styles = final_styles(bot.menu)
    test = service.latest(g.admin['id'])
    if draft is None:
        if 'style' in request.args:
            category_id = request.args.get('style', type=int)
            if category_id not in styles:
                abort(404)
            saved = styles[category_id]['prompt']
            draft = {'category_id': category_id, 'prompt': saved, 'previous_prompt': saved}
        else:
            draft = test or {'category_id': None, 'prompt': '', 'previous_prompt': ''}
    if test and test['state'] in ('queued', 'generating'):
        service.kick()
    return render_template('prompt_test.html', styles=styles, draft=draft, test=test, view=test_view(test),
                           available=service.available, error=error), status


@panel.route('/admin/prompt-test', methods=['GET', 'POST'])
def prompt_test():
    if request.method == 'GET':
        return prompt_test_page()
    bot = current_app.extensions['telegram_bot']
    service = bot.image_requests.prompt_tests
    action = request.form.get('action')
    if action not in ('generate', 'save'):
        abort(400)
    category_id = request.form.get('category_id', type=int)
    draft = {'category_id': category_id, 'prompt': request.form.get('prompt', ''),
             'previous_prompt': request.form.get('previous_prompt', '')}
    try:
        if request.form.get('category_id') and category_id not in final_styles(bot.menu):
            raise BotError('یک سبک نهایی معتبر انتخاب کنید.', 422)
        prompt = bot.menu._clean_prompt(draft['prompt'])
        if not prompt:
            raise BotError('پرامپت ساخت تصویر را بنویسید.', 422)
        previous = bot.menu._clean_prompt(draft['previous_prompt'])
        if action == 'save':
            if category_id is None:
                raise BotError('برای ذخیره، یک سبک انتخاب کنید.', 422)
            bot.menu.save_generation_prompt(category_id, prompt, previous)
            flash('پرامپت این سبک ذخیره شد.', 'success')
            return redirect(url_for('generation.prompt_test', style=category_id), code=303)
        service.enqueue(g.admin['id'], category_id, prompt, previous,
                        request.files.get('image'), request.form.get('source_id', ''))
    except BotError as exc:
        return prompt_test_page(draft, error=str(exc), status=exc.code or 422)
    service.kick()
    return redirect(url_for('generation.prompt_test'), code=303)


@panel.get('/admin/prompt-test/status/<test_id>')
def prompt_test_status(test_id):
    service = current_app.extensions['telegram_bot'].image_requests.prompt_tests
    test = service.latest(g.admin['id'])
    if not test or test['id'] != test_id:
        abort(404)
    if test['state'] in ('queued', 'generating'):
        service.kick()
    return jsonify(test_view(test))


@panel.get('/admin/prompt-test/image/<test_id>/<kind>')
def prompt_test_image(test_id, kind):
    service = current_app.extensions['telegram_bot'].image_requests.prompt_tests
    data = service.image(g.admin['id'], test_id, kind)
    if not data:
        abort(404)
    return Response(data, mimetype='image/webp')
