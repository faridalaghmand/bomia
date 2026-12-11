"""Bomia's local admin foundation. Start with: python main.py"""

import os
import atexit
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask, abort, flash, g, jsonify, redirect, render_template, request, send_file, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from telegram_bot import BotError, TelegramClient
from audience import local_date
from admin_user_directory import directory as admin_user_directory
from blog_locale import fa_digits
from bot_credits import CreditStore, IMAGE_CREDIT_COST, MAX_GRANT
from bot_menu import CREATE_IMAGE_BUTTON, default_welcome
from public_site import register_public_site
from site_tools import analytics_settings, register_site_tools
from bot_profiles import PROFILE_LABELS, create_bot_profiles
from weblog import register_weblog
from safety_admin import register_safety
from generation_admin import register_generation
from image_requests import website_generation_flag
from sep_payments import GATEWAY_ORIGIN, SepPayments, SepSettings
from sep_routes import register_sep_routes
from customer_auth import CustomerAccounts, Melipayamak, SmsSettings
from customer_credits import WEBSITE_WALLET, account_wallet, admin_grant_customer_credit
from customer_routes import register_customer_routes
from login_alerts import LoginAlerts
from community_routes import register_community
from user_image_history import register_user_image_history, website_account
from web_images import STUDIO_MAX_UPLOAD_BYTES, STUDIO_UPLOAD_LIMIT_MB
from web_studio import register_web_studio
from zarinpal_payments import ZarinpalPayments, ZarinpalSettings
from zarinpal_routes import zarinpal

BASE_DIR = Path(__file__).resolve().parent
ADMIN_ACCOUNT = "bomia-owner"


def create_app(test_config=None):
    app = Flask(__name__, instance_path=str(BASE_DIR / "instance"))
    app.config.from_mapping(
        DATABASE=str(BASE_DIR / "instance" / "bomia.sqlite3"),
        ADMIN_BOOTSTRAP_PASSWORD=os.getenv("BOMIA_ADMIN_PASSWORD"),
        BOT_ENVIRONMENT=os.getenv("BOMIA_BOT_ENV", "local"),
        EXTERNAL_BOT_WORKER=os.getenv("BOMIA_EXTERNAL_WORKER", "0") == "1",
        SESSION_COOKIE_NAME="bomia_admin_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)
    app.config.setdefault("WEBSITE_IMAGE_GENERATION", website_generation_flag(app.config["DATABASE"]).is_file())

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    if not app.config.get("SECRET_KEY"):
        secret_path = Path(app.instance_path) / "secret.key"
        if not secret_path.exists():
            try:
                with secret_path.open("x", encoding="utf-8") as file:
                    file.write(secrets.token_hex(32))
            except FileExistsError:
                pass
        app.config["SECRET_KEY"] = os.getenv("SECRET_KEY") or secret_path.read_text(encoding="utf-8").strip()

    def db():
        if "db" not in g:
            g.db = sqlite3.connect(app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
        return g.db

    @app.teardown_appcontext
    def close_db(error=None):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    with app.app_context():
        db().executescript("""
            CREATE TABLE IF NOT EXISTS admins (
                id INTEGER PRIMARY KEY,
                phone TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_attempts (
                client TEXT NOT NULL,
                attempted_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS attempts_client_time
                ON login_attempts(client, attempted_at);
        """)
        password = app.config.pop("ADMIN_BOOTSTRAP_PASSWORD", None)
        if password:
            db().execute("BEGIN IMMEDIATE")
            if not db().execute("SELECT 1 FROM admins LIMIT 1").fetchone():
                db().execute(
                    "INSERT INTO admins (phone, password_hash) VALUES (?, ?)",
                    (ADMIN_ACCOUNT, generate_password_hash(password)),
                )
            db().commit()

    profiles = create_bot_profiles(app.config["DATABASE"], app.config.get("TELEGRAM_CLIENT_FACTORY", TelegramClient),
                                   app.config["BOT_ENVIRONMENT"], background_allowed=not app.config["EXTERNAL_BOT_WORKER"])
    bot = profiles[app.config["BOT_ENVIRONMENT"]]
    app.extensions["bot_profiles"] = profiles
    app.extensions["telegram_bot"] = bot
    register_public_site(app, bot)
    sep_settings = app.config.get("SEP_SETTINGS")
    if "SEP_SETTINGS" not in app.config and app.config["BOT_ENVIRONMENT"] == "website":
        sep_settings = SepSettings.from_file(bot.database)
    if sep_settings:
        bot.sep_payments = SepPayments(bot, sep_settings, app.config.get("SEP_GATEWAY"))
    register_sep_routes(app, bot.sep_payments)
    app.jinja_env.globals["sep_checkout_enabled"] = bot.sep_payments is not None
    sms = app.config.get("CUSTOMER_SMS_GATEWAY")
    if sms is None and app.config["BOT_ENVIRONMENT"] == "website":
        sms_settings = SmsSettings.from_file(bot.database)
        if sms_settings:
            sms = Melipayamak(sms_settings)
    if sms is not None:
        bot.customer_accounts = CustomerAccounts(bot, app.secret_key, sms)
    register_customer_routes(app, bot.customer_accounts)
    zarinpal_settings = app.config.get("ZARINPAL_SETTINGS")
    if "ZARINPAL_SETTINGS" not in app.config and app.config["BOT_ENVIRONMENT"] == "website":
        zarinpal_settings = ZarinpalSettings.from_file(bot.database)
    if zarinpal_settings and bot.customer_accounts:
        bot.zarinpal_payments = ZarinpalPayments(bot, zarinpal_settings, app.config.get("ZARINPAL_GATEWAY"))
        app.extensions["zarinpal_payments"] = bot.zarinpal_payments
    app.register_blueprint(zarinpal)
    if app.config["BOT_ENVIRONMENT"] == "website":
        alerts = LoginAlerts.from_file(bot.database, bot.client_factory)
        if alerts:
            bot.activity_alerts = alerts
            app.extensions["customer_login_alerts"] = alerts
            if not app.config["EXTERNAL_BOT_WORKER"] and not app.config.get("TESTING"):
                alerts.start()
                atexit.register(alerts.shutdown)
    app.jinja_env.globals["telegram_activity_alerts_enabled"] = bot.activity_alerts is not None
    if not app.config.get("TESTING"):
        atexit.register(bot.shutdown)

    def csrf_token():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(32)
        return session["csrf_token"]

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.filters["local_date"] = local_date

    @app.context_processor
    def environment_context():
        active = app.config["BOT_ENVIRONMENT"]
        inactive = "website" if active == "local" else "local"
        return {"active_bot_profile": active, "active_bot_label": PROFILE_LABELS[active],
                "inactive_profile": inactive, "inactive_label": PROFILE_LABELS[inactive]}

    @app.context_processor
    def menu_preview_context():
        if request.endpoint in {"bot_settings", "save_bot_messages", "welcome_message", "save_welcome_message"}:
            return {"category_rows":bot.menu.rows(), "category_intro":bot.menu.intro(),
                    "welcome_button":CREATE_IMAGE_BUTTON, "welcome_example":default_welcome()}
        return {}

    @app.before_request
    def validate_post():
        if request.endpoint == "studio.submit":
            request.max_content_length = STUDIO_MAX_UPLOAD_BYTES + 64 * 1024
        elif (request.endpoint or "").startswith(("payments.", "customers.", "community.", "zarinpal.")):
            request.max_content_length = 8 * 1024
        elif request.endpoint in {"blog.new", "blog.edit"}:
            request.max_content_length = 12 * 1024 * 1024
        elif request.endpoint in {"safety.panel", "generation.prompt_test"}:
            request.max_content_length = 6 * 1024 * 1024
        elif request.endpoint == "blog.render_preview":
            request.max_content_length = 512 * 1024
        elif request.endpoint not in {"save_category", "save_category_prompt", "save_category_menu_image",
                                     "blog.edit", "blog.new", "blog.section_image"}:
            request.max_content_length = 64 * 1024
        if request.endpoint in {"save_category", "save_category_prompt", "generation.prompt_test"}:
            request.max_form_memory_size = request.max_content_length
        if not app.config.get("TESTING"):
            bot.resume_enabled()
            bot.messenger.start()
        if request.method == "POST" and request.endpoint != "payments.sep_callback":
            expected = session.get("csrf_token", "")
            supplied = request.form.get("csrf_token", "")
            if not expected or not supplied.isascii() or not secrets.compare_digest(expected, supplied):
                abort(400, description="فرم منقضی شده است. صفحه را تازه‌سازی کنید و دوباره تلاش کنید.")

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        sensitive_page = (request.endpoint or "").startswith(
            ("payments.", "customers.", "studio.", "user_images.", "community.", "zarinpal."))
        response.headers.setdefault("Referrer-Policy", "no-referrer" if sensitive_page else "strict-origin-when-cross-origin")
        if sensitive_page:
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        # Telegram must be able to embed the Mini App; it contains no admin data.
        ancestors = "https://web.telegram.org https://*.telegram.org" if request.endpoint == "mini_app" else "'none'"
        public_page = request.endpoint == "index" or (request.endpoint or "").startswith(("website.", "blog.")) and not request.path.startswith('/admin')
        tracking = analytics_settings(db(), app.config) if public_page else {}
        analytics_active = tracking.get("enabled") and tracking.get("ga4_id")
        analytics_scripts = " https://www.googletagmanager.com" if analytics_active else ""
        analytics_connections = (" https://*.google-analytics.com https://analytics.google.com "
                                 "https://*.analytics.google.com https://www.googletagmanager.com") if analytics_active else ""
        trustseal_images = " https://trustseal.enamad.ir" if public_page else ""
        structured_nonce = f" 'nonce-{g.blog_nonce}'" if getattr(g, "blog_nonce", None) else ""
        form_targets = f"'self' {GATEWAY_ORIGIN}" if getattr(g, "sep_handoff", False) else "'self'"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self'{analytics_scripts}{structured_nonce}; style-src 'self'; "
            f"connect-src 'self'{analytics_connections}; "
            f"font-src 'self'; img-src 'self' data:{analytics_connections}{trustseal_images}; base-uri 'self'; "
            f"form-action {form_targets}; frame-ancestors {ancestors}"
        )
        if request.endpoint != "mini_app":
            response.headers["X-Frame-Options"] = "DENY"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            admin = db().execute("SELECT id FROM admins WHERE id = ?", (session.get("admin_id"),)).fetchone()
            if admin is None:
                if request.endpoint == "save_category_menu_image" and request.accept_mimetypes.best == "application/json":
                    return jsonify(ok=False, message="نشست شما پایان یافته است؛ دوباره وارد پنل شوید."), 401
                return redirect(url_for("login"))
            g.admin = admin
            return view(*args, **kwargs)
        return wrapped

    register_weblog(app, db, login_required)
    register_site_tools(app, db)
    register_safety(app, login_required)
    register_generation(app, login_required)
    register_web_studio(app, bot)
    register_community(app)
    register_user_image_history(app, login_required)

    @app.get("/")
    def index():
        return render_template("website/home.html")

    @app.route("/admin/login", methods=["GET", "POST"])
    def login():
        if session.get("admin_id"):
            return redirect(url_for("dashboard"))
        error, status = None, 200
        if request.method == "POST":
            now = time.time()
            client = request.remote_addr or "local"
            db().execute("DELETE FROM login_attempts WHERE attempted_at < ?", (now - 300,))
            count = db().execute("SELECT COUNT(*) FROM login_attempts WHERE client = ?", (client,)).fetchone()[0]
            if count >= 5:
                error, status = "تعداد تلاش‌ها زیاد است. لطفاً ۵ دقیقه دیگر دوباره تلاش کنید.", 429
            else:
                admin = db().execute("SELECT id, password_hash FROM admins ORDER BY id LIMIT 1").fetchone()
                if admin and check_password_hash(admin["password_hash"], request.form.get("password", "")):
                    db().execute("DELETE FROM login_attempts WHERE client = ?", (client,))
                    db().commit()
                    session.clear()
                    session["admin_id"] = admin["id"]
                    session.permanent = request.form.get("remember") == "on"
                    return redirect(url_for("dashboard"))
                db().execute("INSERT INTO login_attempts VALUES (?, ?)", (client, now))
                error, status = "رمز عبور درست نیست.", 401
            db().commit()
        return render_template("login.html", error=error), status

    @app.get("/admin")
    @app.get("/admin/")
    @login_required
    def dashboard():
        status = bot.status()
        bot_id = status["bot_id"]
        demo_counts = getattr(bot.audience, "demo_counts", None)
        return render_template("dashboard.html", admin=g.admin, bot=status, audience_stats=bot.audience.stats(bot_id),
                               demo_counts=tuple(map(fa_digits, demo_counts(bot_id))) if demo_counts else None)

    def users_context(form=None):
        status = bot.status()
        query = request.args.get("q", "").strip()[:100]
        today = request.args.get("today") == "1"
        requested = request.args.get("requested") == "1"
        page = max(1, request.args.get("page", 1, type=int) or 1)
        recipient = request.args.get("recipient", type=int)
        selected = bot.audience.user(status["bot_id"], recipient) if recipient else None
        stats, directory = admin_user_directory(bot.audience, status["bot_id"], query, today, page, requested=requested)
        for user in directory["rows"]:
            chat_id = user["chat_id"]
            user["joined_display"] = local_date(user["first_seen"])
            user["seen_display"] = local_date(user["last_seen"])
            user["message_url"] = url_for("users", recipient=chat_id, _anchor="send-message") if chat_id else None
            user["delete_url"] = url_for("confirm_delete_user", chat_id=chat_id) if chat_id else None
            user["credits_url"] = (url_for("user_credits", chat_id=chat_id) if chat_id else
                                   url_for("website_user_credits", account_id=user["account_id"]))
            user["images_url"] = (url_for("user_images.index", chat_id=chat_id) if chat_id else
                                  url_for("user_images.customer_index", account_id=user["account_id"]))
        return dict(admin=g.admin, bot=status, stats=stats, directory=directory,
                    query=query, today=today, requested=requested, selected=selected, jobs=bot.audience.jobs(status["bot_id"]),
                    form=form or {"audience": "single" if selected else "all", "chat_id": str(recipient or ""),
                                  "text": "", "request_key": secrets.token_hex(16)})

    @app.get("/admin/users")
    @login_required
    def users():
        return render_template("users.html", **users_context())

    @app.get("/admin/users/snapshot")
    @login_required
    def users_snapshot():
        context=users_context()
        directory=context["directory"]
        args=dict(q=context["query"],today=int(context["today"]),requested=int(context["requested"]))
        directory["previous_url"]=url_for("users",page=directory["page"]-1,**args) if directory["page"]>1 else None
        directory["next_url"]=url_for("users",page=directory["page"]+1,**args) if directory["page"]<directory["pages"] else None
        return jsonify(stats=context["stats"],directory=directory,bot=context["bot"])

    def credit_page(user, wallet, grant, action, *, website=False):
        error, status_code = None, 200
        if request.method == "POST":
            try:
                if request.form.get("bot_id") != str(wallet[0]):
                    raise BotError("ربات تغییر کرده است. صفحه را تازه کنید.", 400)
                if website and request.form.get("wallet_chat_id") != str(wallet[1]):
                    raise BotError("اتصال حساب تغییر کرده است. صفحه را تازه کنید.", 409)
                raw = request.form.get("amount", "").strip()
                if not (1 <= len(raw) <= 6 and raw.isdecimal()):
                    raise BotError("مقدار اعتبار باید یک عدد صحیح مثبت باشد.", 400)
                balance, applied = grant(int(raw), request.form.get("reference", ""),
                                         g.admin["id"], request.form.get("note", ""))
            except BotError as exc:
                error = str(exc)
                status_code = exc.code
            else:
                if applied:
                    flash(f"اعتبار اضافه شد. موجودی فعلی: {fa_digits(balance)} اعتبار.", "success")
                else:
                    flash("این افزایش اعتبار قبلاً ثبت شده است.", "success")
                return redirect(action)
        return render_template("user_credits.html", user=user, bot_id=wallet[0], wallet_chat_id=wallet[1],
                               action=action, website=website, reference=secrets.token_hex(16),
                               max_grant=MAX_GRANT, image_cost=IMAGE_CREDIT_COST,
                               entries=bot.audience.credits.history(*wallet), error=error), status_code

    @app.route("/admin/users/<int:chat_id>/credits", methods=["GET", "POST"])
    @login_required
    def user_credits(chat_id):
        if chat_id > 2**63 - 1:
            abort(404)
        bot_id = bot.status()["bot_id"]
        user = bot.audience.user(bot_id, chat_id)
        if user is None:
            abort(404)

        def grant(amount, reference, admin_id, note):
            return bot.audience.credits.grant(bot_id, chat_id, amount, reference, admin_id, note)

        return credit_page(user, (bot_id, chat_id), grant, url_for("user_credits", chat_id=chat_id))

    @app.route("/admin/users/website/<int:account_id>/credits", methods=["GET", "POST"])
    @login_required
    def website_user_credits(account_id):
        with closing(bot._db()) as conn, conn:
            conn.execute("BEGIN")
            user = dict(website_account(conn, account_id))
            wallet = account_wallet(conn, account_id)
            user["credit_balance"] = CreditStore.balance(conn, *wallet)
            if wallet[0] == WEBSITE_WALLET:
                user["credit_balance"] += CreditStore.welcome_credit_due(conn, *wallet)

        def grant(amount, reference, admin_id, note):
            return admin_grant_customer_credit(bot._db, account_id, wallet, amount, reference, admin_id, note)

        return credit_page(user, wallet, grant, url_for("website_user_credits", account_id=account_id), website=True)

    def deletion_context(chat_id=None):
        status=bot.status()
        plan=bot.audience.deletion_preview(status["bot_id"],chat_id)
        return dict(admin=g.admin,bot=status,plan=plan,delete_all=chat_id is None,chat_id=chat_id)

    @app.get("/admin/users/<int:chat_id>/delete")
    @login_required
    def confirm_delete_user(chat_id):
        context=deletion_context(chat_id)
        if context["plan"]["user"] is None:
            abort(404)
        return render_template("delete_users.html",**context)

    @app.get("/admin/users/delete-all")
    @login_required
    def confirm_delete_all():
        return render_template("delete_users.html",**deletion_context())

    def perform_user_deletion(chat_id=None):
        context=deletion_context(chat_id)
        try:
            if request.form.get("bot_id")!=str(context["bot"]["bot_id"] or ""):
                raise BotError("ربات تغییر کرده است. صفحه کاربران را تازه کنید.")
            if chat_id is None and request.form.get("confirm_all")!="yes":
                raise BotError("برای حذف همه کاربران، گزینه تأیید را انتخاب کنید.")
            count=bot.audience.delete_users(context["bot"]["bot_id"],request.form.get("fingerprint",""),chat_id)
        except BotError as error:
            flash(str(error),"error")
            return render_template("delete_users.html",**context),400
        flash(f"{count} کاربر از فهرست حذف شد. تاریخچه ارسال‌ها حفظ شد.","success")
        return redirect(url_for("users"))

    @app.post("/admin/users/<int:chat_id>/delete")
    @login_required
    def delete_user(chat_id):
        return perform_user_deletion(chat_id)

    @app.post("/admin/users/delete-all")
    @login_required
    def delete_all_users():
        return perform_user_deletion()

    def categories_context(editing=None, parent_id=None):
        current_parent = bot.menu.category(parent_id) if parent_id else None
        breadcrumbs = bot.menu.path(parent_id) if parent_id else []
        if parent_id and (not current_parent or len(breadcrumbs)>=3):
            abort(404)
        all_categories = bot.menu.all_categories()
        catalog = [{key: value for key, value in item.items() if key != "generation_prompt"}
                   for item in all_categories]
        saved_prompts = {item["id"]: item["generation_prompt"] for item in all_categories
                         if item["generation_prompt"]}
        choices = []
        editing_id = str(editing.get("id")) if editing else ""
        def subtree_height(node_id):
            return 1 + max((subtree_height(item["id"]) for item in catalog
                            if str(item["parent_id"]) == str(node_id)), default=0)
        moving_height = subtree_height(editing_id) if editing_id else 1
        for item in catalog:
            path = bot.menu.path(item["id"])
            if len(path) + moving_height <= 3 and not any(str(part["id"])==editing_id for part in path):
                choices.append(dict(item, path_label=" / ".join(part["title"] for part in path)))
        selected_parent = editing.get("parent_id") if editing else parent_id
        selected_choice = next((item for item in choices if str(item["id"]) == str(selected_parent)), None)
        parent_groups = [dict(item, children=[child for child in choices if child["parent_id"] == item["id"]])
                         for item in choices if item["parent_id"] is None]
        counts = {item["id"]:sum(child["parent_id"]==item["id"] for child in catalog) for item in catalog}
        return dict(admin=g.admin, categories=bot.menu.categories(parent_id=parent_id), category_rows=bot.menu.rows(parent_id),
                    category_catalog=catalog, saved_prompts=saved_prompts,
                    current_parent=current_parent, breadcrumbs=breadcrumbs,
                    parent_groups=parent_groups, selected_choice=selected_choice,
                    child_counts=counts, category_depth=len(breadcrumbs)+1,
                    selected_parent=selected_parent,
                    root_intro=bot.menu.intro(), welcome_preview=bot.messages()["welcome_message"],
                    category_intro=bot.menu.response(current_parent) if current_parent else bot.menu.intro(),
                    editing=editing, category_response=bot.menu.response)

    @app.get("/admin/categories")
    @login_required
    def categories():
        category_id = request.args.get("edit", type=int)
        editing = bot.menu.category(category_id) if category_id else None
        if category_id and editing is None:
            abort(404)
        parent_id = editing["parent_id"] if editing else request.args.get("parent", type=int)
        return render_template("categories.html", **categories_context(editing,parent_id))

    @app.post("/admin/categories/save")
    @login_required
    def save_category():
        form = {key:request.form.get(key, "") for key in ("title","emoji","response_text","sort_order","parent_id","image_url")}
        form["generation_prompt"] = request.form.get("generation_prompt")
        form.update(full_width=request.form.get("full_width")=="on", enabled=request.form.get("enabled")=="on")
        raw_id = request.form.get("id", "")
        new_image = None
        previous_image = ""
        try:
            category_id = int(raw_id) if raw_id else None
            existing = bot.menu.category(category_id) if category_id else None
            if category_id and not existing:
                raise BotError("دسته موردنظر پیدا نشد.")
            previous_image = existing["image_file"] if existing else ""
            form["image_file"] = previous_image
            if "parent_level_1" in request.form:
                root_id = request.form.get("parent_level_1", "")
                child_id = request.form.get("parent_level_2", "")
                form["parent_id"] = root_id
                if root_id:
                    root = bot.menu.category(int(root_id))
                    if not root or root["parent_id"] is not None:
                        raise BotError("دسته اصلی انتخاب‌شده معتبر نیست.")
                    if child_id:
                        child = bot.menu.category(int(child_id))
                        if not child or child["parent_id"] != root["id"]:
                            raise BotError("زیردسته باید زیرمجموعه دسته اصلی انتخاب‌شده باشد.")
                        form["parent_id"] = child_id
            upload = request.files.get("image")
            if upload and upload.filename:
                new_image = bot.images.save(upload)
                form.update(image_file=new_image, image_url="")
            elif request.form.get("remove_image") == "on":
                form.update(image_file="", image_url="")
            elif form["image_url"].strip():
                form["image_file"] = ""
            bot.menu.save(category_id=category_id, **form)
        except (BotError, ValueError) as error:
            if new_image:
                bot.images.discard_uncommitted(new_image)
            flash(str(error) if isinstance(error,BotError) else "شناسه دسته معتبر نیست.", "error")
            form.update(id=raw_id, image_file=previous_image)
            return render_template("categories.html", **categories_context(form,request.form.get("return_parent",type=int))), 400
        flash("دسته ذخیره شد؛ منوی ربات برای درخواست‌های بعدی به‌روز است.", "success")
        return redirect(url_for("categories",parent=form["parent_id"] or None))

    @app.post("/admin/categories/<int:category_id>/prompt")
    @login_required
    def save_category_prompt(category_id):
        if "generation_prompt" not in request.form or "previous" not in request.form:
            return jsonify(ok=False, message="فرم پرامپت معتبر نیست."), 400
        try:
            prompt = bot.menu.save_generation_prompt(category_id, request.form["generation_prompt"],
                                                     request.form["previous"])
        except BotError as error:
            return jsonify(ok=False, message=str(error)), error.code
        return jsonify(ok=True, prompt=prompt)

    @app.post("/admin/categories/menu-image")
    @login_required
    def save_category_menu_image():
        new_image = None
        wants_json = request.accept_mimetypes.best == "application/json"
        try:
            category_id = request.form.get("category_id", type=int)
            item = bot.menu.category(category_id) if category_id else None
            if not item:
                raise BotError("ابتدا منوی موردنظر را انتخاب کنید.")
            action = request.form.get("action", "save")
            if action == "save":
                upload = request.files.get("image")
                if not upload or not upload.filename:
                    raise BotError("یک تصویر یا کلاژ برای این منو انتخاب کنید.")
                new_image = bot.images.save(upload)
            elif action != "remove":
                raise BotError("درخواست تصویر معتبر نیست.")
            bot.menu.save_image(category_id, new_image or "")
        except BotError as error:
            if new_image:
                bot.images.discard_uncommitted(new_image)
            if wants_json:
                return jsonify(ok=False, message=str(error)), 400
            flash(str(error), "error")
            return redirect(url_for("categories"))
        if wants_json:
            return jsonify(ok=True, category={"id":category_id, "image_file":new_image or "", "image_url":""})
        flash("تصویر منو ذخیره شد؛ همراه دکمه‌های این منو در ربات نمایش داده می‌شود.", "success")
        return redirect(url_for("categories", **({"parent":category_id} if len(bot.menu.path(category_id))<3 else {"edit":category_id})))

    @app.get("/admin/categories/images/<filename>")
    @login_required
    def category_image(filename):
        try:
            path = bot.images.path(filename)
        except BotError:
            abort(404)
        if not path.is_file():
            abort(404)
        return send_file(path, mimetype="image/jpeg", conditional=True)

    @app.errorhandler(413)
    def upload_too_large(error):
        if request.endpoint == "studio.submit":
            flash(f"عکس باید حداکثر {fa_digits(STUDIO_UPLOAD_LIMIT_MB)} مگابایت باشد.", "studio_error")
            return redirect(url_for("website.start"), code=303)
        if request.endpoint == "save_category_menu_image" and request.accept_mimetypes.best == "application/json":
            return jsonify(ok=False, message="تصویر باید حداکثر ۵ مگابایت باشد."), 413
        return "حجم درخواست زیاد است. تصویر را با حجم حداکثر ۵ مگابایت انتخاب کنید و دوباره تلاش کنید.", 413

    @app.post("/admin/categories/<int:category_id>/delete")
    @login_required
    def delete_category(category_id):
        item=bot.menu.category(category_id)
        if not item:
            abort(404)
        try:
            bot.menu.delete(category_id)
        except BotError as error:
            flash(str(error),"error")
        else:
            flash("دسته حذف شد.", "success")
        return redirect(url_for("categories",parent=item["parent_id"]))

    @app.post("/admin/categories/intro")
    @login_required
    def save_menu_intro():
        try:
            bot.menu.save_intro(request.form.get("intro", ""))
        except BotError as error:
            flash(str(error),"error")
        else:
            flash("متن بالای منو ذخیره شد.","success")
        return redirect(url_for("categories"))

    @app.post("/admin/users/send")
    @login_required
    def send_user_message():
        form = {key: request.form.get(key, "") for key in ("audience", "chat_id", "text", "request_key")}
        try:
            status = bot.status()
            if request.form.get("bot_id") != str(status["bot_id"]):
                raise BotError("ربات تغییر کرده است. صفحه را تازه کنید.")
            if form["audience"] == "all" and request.form.get("confirm_all") != "yes":
                raise BotError("برای ارسال همگانی، گزینه تأیید مخاطبان را انتخاب کنید.")
            chat_id = int(form["chat_id"]) if form["audience"] == "single" else None
            job_id = bot.messenger.enqueue(status["bot_id"], form["audience"], chat_id, form["text"], form["request_key"])
        except (BotError, ValueError) as error:
            flash(str(error) if isinstance(error, BotError) else "شناسه کاربر معتبر نیست.", "error")
            return render_template("users.html", **users_context(form)), 400
        return redirect(url_for("message_job", job_id=job_id))

    @app.get("/admin/messages/<job_id>")
    @login_required
    def message_job(job_id):
        status = bot.status()
        job = bot.audience.job(job_id, status["bot_id"])
        if job is None:
            abort(404)
        return render_template("message_job.html", admin=g.admin, job=job, deliveries=bot.audience.deliveries(job_id),
                               coverage=bot.audience.job_coverage(job_id,status["bot_id"]))

    @app.get("/admin/messages/<job_id>/status")
    @login_required
    def message_job_status(job_id):
        job = bot.audience.job(job_id, bot.status()["bot_id"])
        if job is None:
            abort(404)
        return jsonify({key: job[key] for key in ("total", "pending", "sending", "sent", "failed", "unknown", "cancelled", "done")})

    @app.get("/admin/bot")
    @login_required
    def bot_settings():
        return render_bot_settings()

    def render_bot_settings(messages=None, status_code=200):
        inactive = "website" if app.config["BOT_ENVIRONMENT"] == "local" else "local"
        return render_template("bot_settings.html", admin=g.admin, bot=bot.status(),
                               inactive_bot=profiles[inactive].status(), messages=messages or bot.messages()), status_code

    @app.get("/admin/bot/welcome")
    @login_required
    def welcome_message():
        return render_template("welcome_message.html", admin=g.admin, bot=bot.status(), messages=bot.messages(), welcome_only=True)

    @app.post("/admin/bot/welcome")
    @login_required
    def save_welcome_message():
        text = request.form.get("welcome_message", "")
        try:
            bot.save_welcome(text)
        except BotError as error:
            flash(str(error), "error")
            messages = dict(bot.messages(), welcome_message=text)
            return render_template("welcome_message.html", admin=g.admin, bot=bot.status(), messages=messages, welcome_only=True), 400
        flash("پیام خوش‌آمدگویی ذخیره شد و در شروع‌های بعدی ربات نمایش داده می‌شود.", "success")
        return redirect(url_for("welcome_message"))

    @app.post("/admin/bot/messages")
    @login_required
    def save_bot_messages():
        messages = {"description": request.form.get("description", ""),
                    "welcome_message": request.form.get("welcome_message", "")}
        try:
            applied = bot.save_messages(**messages)
        except BotError as error:
            flash(str(error), "error")
            # Keep the editor's text when validation or Telegram fails.
            return render_bot_settings(messages, 400)
        flash("متن معرفی در تلگرام و پیام خوش‌آمدگویی ذخیره شدند." if applied else
              "متن‌ها ذخیره شدند. پس از ذخیره توکن ربات، متن معرفی به تلگرام ارسال می‌شود.", "success")
        return redirect(url_for("bot_settings", _anchor="welcome-messages"))

    @app.post("/admin/bot/settings")
    @login_required
    def save_bot_settings():
        profile = request.form.get("profile", app.config["BOT_ENVIRONMENT"])
        if profile not in profiles:
            abort(400, description="پروفایل ربات معتبر نیست.")
        try:
            profiles[profile].save(request.form.get("token", ""), request.form.get("name", ""))
        except BotError as error:
            flash(str(error), "error")
        else:
            flash(f"تنظیمات ربات {PROFILE_LABELS[profile]} ذخیره شد و نام آن در تلگرام به‌روزرسانی شد.", "success")
        return redirect(url_for("bot_settings"))

    @app.post("/admin/bot/start")
    @login_required
    def start_bot():
        if request.form.get("profile", app.config["BOT_ENVIRONMENT"]) != app.config["BOT_ENVIRONMENT"]:
            abort(400, description="فقط ربات محیط فعلی از این نسخه اجرا می‌شود.")
        try:
            bot.start()
        except BotError as error:
            flash(str(error), "error")
        else:
            flash("راه‌اندازی ربات شروع شد. وضعیت اتصال را در همین صفحه ببینید.", "success")
        return redirect(url_for("users") if request.form.get("return_to")=="users" else url_for("bot_settings"))

    @app.post("/admin/bot/stop")
    @login_required
    def stop_bot():
        if request.form.get("profile", app.config["BOT_ENVIRONMENT"]) != app.config["BOT_ENVIRONMENT"]:
            abort(400, description="کنترل ربات محیط دیگر از این نسخه مجاز نیست.")
        bot.stop()
        flash("درخواست توقف ثبت شد. پایان اتصال جاری ممکن است تا ۱۵ ثانیه طول بکشد.", "success")
        return redirect(url_for("bot_settings"))

    @app.get("/admin/bot/status")
    @login_required
    def bot_status():
        return jsonify(bot.status())

    @app.post("/admin/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/mini-app")
    def mini_app():
        return render_template("mini_app.html")

    @app.errorhandler(400)
    def bad_request(error):
        if request.endpoint == "save_category_menu_image" and request.accept_mimetypes.best == "application/json":
            return jsonify(ok=False, message=error.description), 400
        return render_template("error.html", message=error.description), 400

    @app.errorhandler(404)
    def not_found(error):
        return render_template("error.html", message="صفحه‌ای که دنبال آن هستید پیدا نشد."), 404

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.getenv("PORT", "5050"))
    print(f"Bomia admin: http://127.0.0.1:{port}")
    try:
        app.extensions["telegram_bot"].resume_enabled()
        app.run(host="127.0.0.1", port=port, debug=False)
    finally:
        app.extensions["telegram_bot"].shutdown()
