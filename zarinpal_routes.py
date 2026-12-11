"""Account checkout and Zarinpal's browser return."""
import secrets
import time

from flask import Blueprint, abort, current_app, redirect, request, session, url_for

from blog_locale import fa_digits
from bot_common import BotError
from customer_routes import active_customer
from sep_payments import ORDER_ID, SESSION_LIFETIME
from sep_routes import page
from zarinpal_payments import AUTHORITY, CALLBACK_PATH, CONNECT_PATH, GATEWAY_ORIGIN

zarinpal = Blueprint("zarinpal", __name__)
CHECKOUT_COOKIE = "bomia_zarinpal_checkout"
CHECKOUT_PATH = "/payments/zarinpal"
RETURN_SESSION_KEY = "zarinpal_telegram_return"


def payment_service():
    service = current_app.extensions.get("zarinpal_payments")
    if not service:
        abort(404)
    return service


def telegram_return_link(service):
    link = service.checkout.bot_link(connect=False)
    return f"{link}?start=balance" if link else ""


def telegram_identity(service):
    return service.checkout.identity(request.cookies.get(CHECKOUT_COOKIE, ""))


def telegram_link_required(service, *, status=200):
    return page("خرید اعتبار از تلگرام", message="از ربات بومیا یک پیوند تازه برای افزودن اعتبار بگیرید.",
                bot_link=telegram_return_link(service), open_bot=True), status


@zarinpal.get(CONNECT_PATH)
def connect():
    service = payment_service()
    return page("افزودن اعتبار تلگرام", connect=True, connect_action=url_for(".redeem"),
                bot_link=telegram_return_link(service), open_bot=True)


@zarinpal.post(CONNECT_PATH)
def redeem():
    service = payment_service()
    token = service.checkout.redeem(request.form.get("link", ""))
    if not token:
        return telegram_link_required(service, status=400)
    service.checkout.revoke(request.cookies.get(CHECKOUT_COOKIE, ""))
    response = redirect(url_for(".telegram_packages"), code=303)
    response.set_cookie(CHECKOUT_COOKIE, token, secure=True, httponly=True, samesite="Lax",
                        max_age=SESSION_LIFETIME, path=CHECKOUT_PATH)
    return response


@zarinpal.get("/payments/zarinpal/telegram")
def telegram_packages():
    service = payment_service()
    identity = telegram_identity(service)
    if not identity:
        return telegram_link_required(service)
    account = f"@{identity['username']}" if identity["username"] else identity["first_name"]
    return page("خرید اعتبار تلگرام", packages=service.settings.packages, order_id=secrets.token_hex(16),
                account=account, package_checkout=url_for(".telegram_top_up"), amount_in_tomans=True,
                bot_link=telegram_return_link(service), open_bot=True)


@zarinpal.post("/payments/zarinpal/top-up")
def top_up():
    service = payment_service()
    account = active_customer()
    if not account:
        return redirect(url_for("customers.sign_in"), code=303)
    return start_payment(service, account_id=account["id"])


@zarinpal.post("/payments/zarinpal/telegram")
def telegram_top_up():
    service = payment_service()
    identity = telegram_identity(service)
    if not identity:
        return redirect(url_for(".telegram_packages"), code=303)
    return start_payment(service, telegram=(identity["bot_id"], identity["chat_id"]))


def start_payment(service, *, account_id=None, telegram=None):
    order_id = request.form.get("order", "")
    package_id = request.form.get("package")
    package = next((p for p in service.settings.packages if p.id == package_id), None)
    if not package or not ORDER_ID.fullmatch(order_id):
        abort(400)
    try:
        order = service.create_order(order_id, account_id, package, telegram=telegram)
    except BotError as error:
        if error.code == 404:
            return redirect(url_for(".telegram_packages" if telegram else "customers.sign_in"), code=303)
        raise
    if not order:
        abort(400)
    if order["state"] == "awaiting":
        return redirect(url_for(".status", order_id=order_id, handoff=1), code=303)
    return redirect(url_for(".status", order_id=order_id), code=303)


@zarinpal.get(CALLBACK_PATH)
def gateway_return():
    service = payment_service()
    args = request.args
    if any(len(args.getlist(field)) != 1 for field in ("order", "Authority", "Status")):
        abort(400)
    order_id, authority, result = args["order"], args["Authority"], args["Status"]
    if not ORDER_ID.fullmatch(order_id) or not AUTHORITY.fullmatch(authority) or result not in {"OK", "NOK"}:
        abort(400)
    if not service.record_return(order_id, authority, result):
        abort(404)
    if result == "OK":
        service.verify_due(order_id)
        if service.order(order_id)["telegram_checkout"]:
            # A gateway browser that lost the checkout cookie can return to the bot.
            # This marker does not grant access to the order or the wallet.
            session[RETURN_SESSION_KEY] = [order_id, time.time() + SESSION_LIFETIME]
    return redirect(url_for(".status", order_id=order_id), code=303)


@zarinpal.get("/payments/zarinpal/status/<order_id>")
def status(order_id):
    service = payment_service()
    account = active_customer()
    if not ORDER_ID.fullmatch(order_id):
        abort(404)
    order = service.order(order_id)
    if not order:
        abort(404)
    from_telegram = bool(order["telegram_checkout"])
    poll = (from_telegram and order["state"] == "verifying"
            and time.time() - order["verify_started_at"] < 60)
    account_matches = account and order["account_id"] == account["id"]
    if from_telegram:
        identity = telegram_identity(service)
        telegram_matches = identity and (identity["bot_id"], identity["chat_id"]) == (
            order["owner_bot_id"], order["owner_chat_id"],
        )
        if not (telegram_matches or account_matches):
            returned_order, return_expiry = session.get(RETURN_SESSION_KEY, (None, 0))
            gateway_browser = returned_order == order_id and return_expiry > time.time()
            confirmed = gateway_browser and order["state"] == "paid"
            bot_link = telegram_return_link(service)
            return page("پرداخت تأیید شد" if confirmed else "پیگیری پرداخت تلگرام",
                        message="برای دیدن موجودی به ربات بومیا برگردید.",
                        bot_link=bot_link, open_bot=True, auto_return_to_bot=confirmed and bool(bot_link),
                        auto_refresh_payment=gateway_browser and poll)
    elif not account:
        return page("پیگیری پرداخت", message="برای مشاهدهٔ نتیجه و موجودی، وارد حساب بومیا شوید.",
                    sign_in_link=True)
    elif not account_matches:
        abort(404)
    if order["state"] == "verifying":
        service.verify_due(order_id)
        order = service.order(order_id)
    bot_link = telegram_return_link(service) if from_telegram else ""
    context = dict(receipt=order_id, account_link=not from_telegram, bot_link=bot_link, open_bot=from_telegram)
    state = order["state"]
    if state == "paid":
        wallet = "تلگرام" if from_telegram else "بومیا"
        return page("پرداخت تأیید شد", message=f"{fa_digits(order['credits'])} اعتبار به حساب {wallet} اضافه شد.",
                    auto_return_to_bot=bool(bot_link),
                    payment_reference=order["ref_id"], **context)
    if state in {"canceled", "failed"} or (state == "creating" and time.time() - order["created_at"] > 60):
        return page("پرداخت کامل نشد", message="برای تلاش دوباره یک بستهٔ اعتبار انتخاب کنید.",
                    retry_payment=url_for(".telegram_packages") if from_telegram else None, **context)
    if state == "review":
        return page("سفارش نیاز به بررسی دارد", message="کد سفارش را برای پیگیری به پشتیبانی بومیا بدهید.",
                    support_link=True, **context)
    if state == "awaiting":
        response = current_app.make_response(page(
            "انتقال به زرین‌پال", message="برای پرداخت، به درگاه زرین‌پال بروید.", **context,
            continue_payment=f"{GATEWAY_ORIGIN}/pg/StartPay/{order['authority']}",
            auto_handoff=request.args.get("handoff") == "1",
        ))
        # Zarinpal matches the merchant domain against the browser's Referer.
        response.headers["Referrer-Policy"] = "strict-origin"
        return response
    return page("در انتظار تأیید پرداخت", message="برای دیدن وضعیت تازه، دوباره بررسی کنید.",
                refresh_link=request.path, auto_refresh_payment=poll, **context)
