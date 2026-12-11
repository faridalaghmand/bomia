"""Public checkout pages and the SEP browser return endpoint."""
import secrets
import time

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from blog_locale import fa_digits
from customer_routes import CHECKOUT_COOKIE, active_customer, customer_checkout_identity
from sep_payments import CALLBACK_PATH, CONNECT_PATH, GATEWAY_URL, ORDER_ID, SESSION_LIFETIME

payments = Blueprint("payments", __name__)


def page(title, **context):
    return render_template("website/payment.html", title=title, digits=fa_digits, **context)


def checkout_identity():
    return g.sep_payments.identity(request.cookies.get(CHECKOUT_COOKIE, "")) or customer_checkout_identity()


@payments.get(CONNECT_PATH)
def connect():
    service = g.sep_payments
    return page("اتصال حساب تلگرام", connect=True, bot_link=service.bot_link())


@payments.post(CONNECT_PATH)
def redeem():
    service = g.sep_payments
    session = service.redeem(request.form.get("link", ""))
    if not session:
        return page("پیوند اتصال معتبر نیست", message="از ربات بومیا یک پیوند تازه بگیرید.",
                    bot_link=service.bot_link()), 400
    response = redirect(url_for(".credits"), code=303)
    # A separate cookie gives access only to credit checkout.
    response.set_cookie(CHECKOUT_COOKIE, session, secure=True, httponly=True, samesite="Lax",
                        max_age=SESSION_LIFETIME, path="/payments")
    return response


@payments.get("/payments/credits")
def credits():
    service = g.sep_payments
    identity = checkout_identity()
    if identity is None:
        if "customer_accounts" in current_app.extensions:
            account = active_customer()
            if account and account["chat_id"] is not None:
                return page("خرید اعتبار بومیا", message="برای فعال شدن دوباره حساب، در ربات بومیا /start را بفرستید.",
                            bot_link=service.bot_link(connect=False), open_bot=True)
            return redirect(url_for("customers.index" if account else "customers.sign_in", checkout=1), code=303)
        return page("خرید اعتبار بومیا", message="حساب تلگرام خود را متصل کنید تا اعتبار به همان حساب اضافه شود.",
                    bot_link=service.bot_link())
    account = dict(identity)
    account = "@" + account["username"] if account.get("username") else account.get("first_name")
    return page("خرید اعتبار بومیا", packages=service.settings.packages, order_id=secrets.token_hex(16), account=account)


@payments.post("/payments/credits")
def checkout():
    service = g.sep_payments
    identity = checkout_identity()
    if identity is None:
        return redirect(url_for(".credits"), code=303)
    order_id = request.form.get("order", "")
    package_id = request.form.get("package")
    package = next((item for item in service.settings.packages if item.id == package_id), None)
    if not package or not ORDER_ID.fullmatch(order_id):
        abort(400)
    order = service.create_order(order_id, (identity["bot_id"], identity["chat_id"]), package)
    if order is None:
        abort(400)
    if order["state"] != "ready" or order["token_expires_at"] <= time.time():
        return redirect(url_for(".status", order_id=order["id"]), code=303)
    g.sep_handoff = True
    return page("انتقال به درگاه سپ", gateway_url=GATEWAY_URL, gateway_token=order["gateway_token"])


@payments.post(CALLBACK_PATH)
def sep_callback():
    service = g.sep_payments
    if request.mimetype != "application/x-www-form-urlencoded":
        abort(400)
    if any(len(values) != 1 for _, values in request.form.lists()):
        abort(400)
    order_id = service.record_callback(request.form)
    if order_id is None:
        return page("نتیجه پرداخت مشخص نیست",
                    message="برای بررسی نتیجه پرداخت با پشتیبانی بومیا تماس بگیرید.",
                    support_link=True), 400
    service.verify_due(order_id)
    return redirect(url_for(".status", order_id=order_id), code=303)


@payments.get("/payments/status/<order_id>")
def status(order_id):
    service = g.sep_payments
    if not ORDER_ID.fullmatch(order_id):
        abort(404)
    order = service.order(order_id)
    if not order:
        abort(404)
    state = order["state"]
    if state == "paid":
        return page("پرداخت تأیید شد",
                    message=f"{fa_digits(order['credits'])} اعتبار به حساب بومیا اضافه شد.",
                    receipt=order_id, studio_link=bool(current_app.extensions.get("web_images")),
                    bot_link=service.bot_link(connect=False) if order["bot_id"] else "", open_bot=True)
    if state in {"failed", "canceled"} or (state == "creating" and time.time() - order["created_at"] > 60):
        return page("پرداخت کامل نشد", message="می‌توانید دوباره به صفحه خرید برگردید.",
                    receipt=order_id, checkout_link=True)
    if state == "review":
        return page("پرداخت نیاز به بررسی دارد", message="برای پیگیری، کد سفارش را به پشتیبانی بومیا بدهید.",
                    receipt=order_id, support_link=True)
    return page("در انتظار تأیید پرداخت",
                message="اگر پرداخت را انجام داده‌اید، برای بررسی دوباره وضعیت این صفحه را تازه کنید.",
                receipt=order_id, refresh_link=request.path, support_link=True)


def register_sep_routes(app, service):
    app.register_blueprint(payments)

    @app.before_request
    def load_payments():
        if (request.endpoint or "").startswith("payments."):
            if service is None:
                abort(404)
            g.sep_payments = service
