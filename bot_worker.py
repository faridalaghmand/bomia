"""Persistent website receiver/outbox, supervised by the hosting cron job.

No Flask/WSGI import: this process keeps running when web requests finish.
Local development continues to run its own bot from python main.py.
"""
import signal
import threading
from pathlib import Path

from bot_common import BotError, WorkerLock
from bot_profiles import create_bot_profiles
from customer_auth import SMS_CONFIG, CustomerAccounts, SmsSettings
from image_requests import ImageRequests, website_generation_flag
from image_safety import SafetyService
from login_alerts import LOGIN_ALERTS_CONFIG, LoginAlerts
from sep_payments import SepPayments, SepSettings
from telegram_bot import TelegramClient
from web_images import WebImages
from zarinpal_payments import CONFIG as ZARINPAL_CONFIG, ZarinpalPayments, ZarinpalSettings


def tick(service, zarinpal=None):
    """Observe admin Start/Stop choices without retrying fatal errors forever."""
    runtime = service._runtime()
    alive = service._thread is not None and service._thread.is_alive()
    if not runtime["enabled"]:
        if not alive:
            service._resume_attempted = False
    elif not alive and runtime["state"] != "error":
        service._resume_attempted = False
        service.resume_enabled()
    service.messenger.start()
    if service.sep_payments:
        service.sep_payments.verify_due()
    if zarinpal:
        zarinpal.verify_due()


def run(root=None, stop=None):
    root = Path(root or Path(__file__).resolve().parent)
    stop = stop or threading.Event()
    database = root / "instance" / "bomia.sqlite3"
    try:
        supervisor = WorkerLock(database.with_suffix(".supervisor.lock"))
    except BotError:
        return  # Cron may invoke us again; exactly one supervisor survives.
    service = alerts = None
    try:
        profiles = create_bot_profiles(database, TelegramClient, "website")
        service = profiles["website"]
        sep_config = database.with_name("sep-payments.json")
        sep_version = sep_config.stat().st_mtime_ns if sep_config.is_file() else None
        sep_settings = SepSettings.from_file(database)
        if sep_settings:
            service.sep_payments = SepPayments(service, sep_settings)
        sms_config = database.with_name(SMS_CONFIG)
        sms_version = sms_config.stat().st_mtime_ns if sms_config.is_file() else None
        if SmsSettings.from_file(database):
            service.customer_accounts = CustomerAccounts(service)
        zarinpal_config = database.with_name(ZARINPAL_CONFIG)
        zarinpal_version = zarinpal_config.stat().st_mtime_ns if zarinpal_config.is_file() else None
        zarinpal_settings = ZarinpalSettings.from_file(database)
        zarinpal = ZarinpalPayments(service, zarinpal_settings) if zarinpal_settings and service.customer_accounts else None
        service.zarinpal_payments = zarinpal
        alert_config = database.with_name(LOGIN_ALERTS_CONFIG)
        alert_version = alert_config.stat().st_mtime_ns if alert_config.is_file() else None
        alerts = LoginAlerts.from_file(database, service.client_factory)
        service.activity_alerts = alerts
        if alerts:
            alerts.start()
        generation_flag = website_generation_flag(database)
        generation_enabled = generation_flag.is_file()
        if generation_enabled:
            service.image_requests = ImageRequests(service, SafetyService(database, "website"))
        web_images = WebImages(service.image_requests) if service.image_requests and service.customer_accounts else None
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: stop.set())
        watched = [root / name for name in (
            "bot_worker.py", "telegram_bot.py", "audience.py", "bot_menu.py", "bot_common.py", "bot_credits.py",
            "category_images.py", "bot_profiles.py", "image_requests.py", "image_safety.py", "safety_visual.py",
            "codex_images.py", "prompt_tests.py", "gallery_examples.py", "sep_payments.py", "customer_auth.py",
            "customer_credits.py", "web_images.py", "login_alerts.py", "zarinpal_payments.py",
        )]
        version = [file.stat().st_mtime_ns for file in watched]
        while not stop.is_set():
            tick(service, zarinpal)
            if service.image_requests:
                service.image_requests.prompt_tests.kick()
            if web_images:
                web_images.kick()
            if generation_flag.is_file() != generation_enabled or [file.stat().st_mtime_ns for file in watched] != version:
                break  # Deployments are loaded by the next cron invocation.
            if (sep_config.stat().st_mtime_ns if sep_config.is_file() else None) != sep_version:
                break
            if (zarinpal_config.stat().st_mtime_ns if zarinpal_config.is_file() else None) != zarinpal_version:
                break
            if (sms_config.stat().st_mtime_ns if sms_config.is_file() else None) != sms_version:
                break
            if (alert_config.stat().st_mtime_ns if alert_config.is_file() else None) != alert_version:
                break
            stop.wait(1)
    finally:
        if alerts:
            alerts.shutdown()
        if service is not None:
            service.shutdown()
        supervisor.close()


if __name__ == "__main__":
    run()
