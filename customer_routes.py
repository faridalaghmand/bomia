"""Customer sign-in, account linking and the website account panel."""
import secrets
import sqlite3
import time

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, session, url_for

from blog_locale import fa_digits
from bot_credits import IMAGE_CREDIT_COST
from customer_auth import (BROWSER_TTL, OTP_TTL, REMEMBER_SESSION_TTL, SECRET, SESSION_TTL, SmsUnavailable,
                           normalize_mobile, pairing_code)
from customer_credits import WEBSITE_WALLET, customer_balance
from gallery_examples import BY_SLUG, FEATURED
from web_images import JOB_LABELS

customers = Blueprint("customers", __name__, url_prefix="/account")
ACCOUNT_COOKIE = "__Host-bomia_customer"
BROWSER_COOKIE = "__Host-bomia_customer_flow"
CHECKOUT_COOKIE = "bomia_checkout"
IMAGE_PAGE_SIZE = 12


def active_customer():
    if "customer_account" not in g:
        service = current_app.extensions.get("customer_accounts")
        g.customer_account = service.session(request.cookies.get(ACCOUNT_COOKIE, "")) if service else None
    return g.customer_account


def customer_checkout_identity():
    account = active_customer()
    if not account:
        return None
    if current_app.extensions.get("web_images"):
        if account["bot_id"] is not None:
            service = current_app.extensions["customer_accounts"]
            return service.checkout_identity(account) or {"bot_id": account["bot_id"], "chat_id": account["chat_id"]}
        return {"bot_id": WEBSITE_WALLET, "chat_id": account["id"]}
    return current_app.extensions["customer_accounts"].checkout_identity(account)


def payment_enabled():
    return current_app.extensions["telegram_bot"].sep_payments is not None


def checkout_next():
    return request.args.get("checkout") == "1" and payment_enabled()


def browser_token():
    return request.cookies.get(BROWSER_COOKIE, "")


def owner_token():
    account = active_customer()
    return account["token_hash"] if account else None


def set_browser_cookie(response, browser):
    response.set_cookie(BROWSER_COOKIE, browser, secure=True, httponly=True, samesite="Lax",
                        max_age=BROWSER_TTL, path="/")
    return response


def browser_for_start():
    browser = browser_token()
    return browser if SECRET.fullmatch(browser) else secrets.token_urlsafe(32)


def clear_checkout(response):
    payments = current_app.extensions["telegram_bot"].sep_payments
    if payments:
        payments.revoke(request.cookies.get(CHECKOUT_COOKIE, ""))
    response.delete_cookie(CHECKOUT_COOKIE, secure=True, httponly=True, samesite="Lax", path="/payments")
    return response


def sign_in_response(token, checkout, *, max_age=SESSION_TTL, login_method=None):
    studio_entry = session.pop("customer_studio_entry", None)
    if checkout and payment_enabled():
        destination = url_for("payments.credits")
    elif studio_entry is not None and current_app.extensions.get("web_images"):
        destination = url_for("website.start", **studio_entry)
    else:
        destination = url_for("customers.index")
    response = redirect(destination, code=303)
    response.set_cookie(ACCOUNT_COOKIE, token, secure=True, httponly=True, samesite="Lax",
                        max_age=max_age, path="/")
    response = clear_checkout(response)
    alerts = current_app.extensions.get("customer_login_alerts")
    if alerts and login_method:
        try:
            signed_in_account = g.customer_accounts.session(token)
        except sqlite3.Error:
            signed_in_account = None
        alerts.enqueue(login_method, phone=signed_in_account["phone"] if signed_in_account else None)
    return response


def masked(phone):
    return phone[:4] + "••••" + phone[-3:]


def page(title, *, template="website/account.html", **context):
    checkout = checkout_next()
    studio_entry = session.get("customer_studio_entry")
    studio_return = (url_for("website.start", **studio_entry)
                     if studio_entry is not None and not checkout else None)
    return render_template(template, title=title, digits=fa_digits, checkout=checkout,
                           studio_return=studio_return, **context)


def studio_destination():
    if request.args.get("studio") != "1" or not current_app.extensions.get("web_images") or checkout_next():
        return None
    for key in ("example", "occasion"):
        value = request.args.get(key, "")
        if value and len(value) < 100:
            return {key: value}
    return {}


def sign_in_page(*, message="", phone="", invalid_phone=False):
    return page("ورود به بومیا", template="website/account_sign_in.html", message=message,
                phone=phone, invalid_phone=invalid_phone,
                can_telegram=bool(g.customer_accounts.telegram_link("")))


def sms_request_error(title, message, status, *, account, phone):
    if account:
        return page(title, message=message, retry=True), status
    sign_in_message = message if status == 400 else f"{title}. {message}"
    return sign_in_page(message=sign_in_message, phone=phone, invalid_phone=status == 400), status


@customers.get("")
def index():
    account = active_customer()
    if not account:
        return redirect(url_for(".sign_in", checkout=int(checkout_next())), code=303)
    service = g.customer_accounts
    identity = service.checkout_identity(account)
    user = service.bot.audience.user(identity["bot_id"], identity["chat_id"]) if identity else None
    web_images = current_app.extensions.get("web_images")
    details = dict(account=account, user=user, can_checkout=payment_enabled(),
                   phone=masked(account["phone"]) if account["phone"] else None,
                   can_telegram=bool(service.telegram_link("")))
    zarinpal = current_app.extensions.get("zarinpal_payments")
    if zarinpal:
        details["top_up_offers"] = [(package, secrets.token_hex(16)) for package in zarinpal.settings.packages]
    if web_images:
        image_page = max(1, request.args.get("images_page", 1, type=int))
        offset = (image_page - 1) * IMAGE_PAGE_SIZE
        if offset >= 2**63:
            abort(404)
        images = web_images.recent(account["id"], limit=IMAGE_PAGE_SIZE + 1, offset=offset)
        if image_page > 1 and not images:
            abort(404)
        visible_images = images[:IMAGE_PAGE_SIZE]
        shares = current_app.extensions["community"].shares([item["id"] for item in visible_images])
        return render_template("website/account_dashboard.html", digits=fa_digits,
                               studio_balance=web_images.balance(account["id"]),
                               recent_images=visible_images, image_labels=JOB_LABELS, shared_images=shares,
                               previous_image_page=image_page - 1,
                               next_image_page=image_page + 1 if len(images) > IMAGE_PAGE_SIZE else None,
                               hero_example=BY_SLUG["portrait-editorial"], featured_styles=FEATURED,
                               image_cost=IMAGE_CREDIT_COST, **details)
    if zarinpal and not user:
        details["top_up_balance"] = customer_balance(service.db, account["id"])
    return page("حساب بومیا", **details)


@customers.get("/sign-in")
def sign_in():
    account = active_customer()
    studio_entry = studio_destination()
    if studio_entry is not None:
        if account:
            return redirect(url_for("website.start", **studio_entry), code=303)
        session["customer_studio_entry"] = studio_entry
    elif "studio" in request.args or checkout_next():
        session.pop("customer_studio_entry", None)
    if account:
        return redirect(url_for(".index", checkout=int(checkout_next())), code=303)
    return sign_in_page()


@customers.post("/sms")
def request_sms():
    account = active_customer()
    if account and (account["phone"] is not None or account["chat_id"] is None):
        return redirect(url_for(".index", checkout=int(checkout_next())), code=303)
    studio_entry = studio_destination()
    if studio_entry is not None:
        session["customer_studio_entry"] = studio_entry
    submitted_phone = request.form.get("phone", "")
    phone = normalize_mobile(submitted_phone)
    if not phone:
        return sms_request_error("شماره موبایل را بررسی کنید", "یک شماره موبایل ایران وارد کنید.", 400,
                                 account=account, phone=submitted_phone[:24])
    browser = browser_for_start()
    try:
        challenge = g.customer_accounts.start_sms(phone, browser, request.remote_addr or "", owner_token())
    except SmsUnavailable:
        return sms_request_error("ارسال پیامک در دسترس نیست", "کمی بعد دوباره تلاش کنید.", 503,
                                 account=account, phone=fa_digits(phone))
    if challenge is None:
        return sms_request_error("درخواست‌های پیامک زیاد است", "کمی صبر کنید و دوباره تلاش کنید.", 429,
                                 account=account, phone=fa_digits(phone))
    response = redirect(url_for(".verify_sms", challenge=challenge, checkout=int(checkout_next())), code=303)
    return set_browser_cookie(response, browser)


@customers.route("/sms/<challenge>", methods=["GET", "POST"])
def verify_sms(challenge):
    service = g.customer_accounts
    browser, owner = browser_token(), owner_token()
    remember = not owner and request.form.get("remember") == "1"
    template = "website/account_sms.html"
    error = ""
    if request.method == "POST":
        result = service.verify_sms(browser, challenge, request.form.get("code", ""), owner, remember=remember)
        if result is True:
            return redirect(url_for(".confirm_phone", checkout=int(checkout_next())), code=303)
        if result:
            return sign_in_response(result, checkout_next(), max_age=REMEMBER_SESSION_TTL if remember else None,
                                    login_method="sms" if owner is None else None)
        error = "کد واردشده درست نیست."
    pending = service.sms_pending(browser, challenge, owner)
    if not pending:
        return page("کد پیامک قابل استفاده نیست", template=template, message="برای ادامه، کد تازه‌ای درخواست کنید."), 400
    return page("کد پیامک را وارد کنید", template=template, sms_challenge=challenge,
                phone=pending["phone"], message=error, linking=bool(owner), remember=remember,
                expiry_minutes=OTP_TTL // 60, remember_days=REMEMBER_SESSION_TTL // (24 * 60 * 60)), 400 if error else 200


@customers.get("/phone/confirm")
def confirm_phone():
    account = active_customer()
    if not account or not account["pending_phone"] or account["phone"] is not None or account["pending_until"] <= time.time():
        return redirect(url_for(".index", checkout=int(checkout_next())), code=303)
    return page("تأیید اتصال شماره موبایل", phone=masked(account["pending_phone"]), confirm_phone=True)


@customers.post("/telegram")
def start_telegram():
    service = g.customer_accounts
    browser = browser_for_start()
    if not service.telegram_link(""):
        return page("ربات بومیا در دسترس نیست", message="کمی بعد دوباره تلاش کنید.", retry=True), 503
    token = service.start_telegram(browser, active_customer(), checkout_next())
    if not token:
        return redirect(url_for(".index", checkout=int(checkout_next())), code=303)
    return set_browser_cookie(redirect(url_for(".telegram", token=token), code=303), browser)


@customers.route("/telegram/<token>", methods=["GET", "POST"])
def telegram(token):
    service = g.customer_accounts
    browser, owner = browser_token(), owner_token()
    if request.method == "POST":
        finished = service.finish_telegram(browser, token, owner)
        if finished is False:
            return page("اتصال حساب انجام نشد",
                        message="این شماره یا حساب تلگرام پیش‌تر به حساب دیگری در بومیا متصل شده است.", retry=True), 409
        if finished:
            return sign_in_response(*finished, login_method="telegram" if owner is None else None)
    pending = service.telegram_pending(browser, token, owner)
    if not pending:
        return page("درخواست تلگرام منقضی شده است", message="یک درخواست تازه ایجاد کنید.", retry=True), 400
    challenge, candidate = pending
    return page("تأیید در تلگرام", telegram_token=token, code=pairing_code(token),
                bot_link=service.telegram_link(token), candidate=candidate,
                phone=masked(challenge["phone"]) if challenge["phone"] else None)


@customers.post("/sign-out")
def sign_out():
    session.pop("customer_studio_entry", None)
    g.customer_accounts.logout(request.cookies.get(ACCOUNT_COOKIE, ""))
    response = clear_checkout(redirect(url_for(".sign_in"), code=303))
    response.delete_cookie(ACCOUNT_COOKIE, secure=True, httponly=True, samesite="Lax", path="/")
    response.delete_cookie(BROWSER_COOKIE, secure=True, httponly=True, samesite="Lax", path="/")
    return response


def register_customer_routes(app, service):
    app.register_blueprint(customers)
    if service:
        app.extensions["customer_accounts"] = service
    app.jinja_env.globals["customer_sign_in_enabled"] = service is not None

    @app.before_request
    def load_customer_auth():
        if (request.endpoint or "").startswith("customers."):
            if service is None:
                abort(404)
            g.customer_accounts = service
