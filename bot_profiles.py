"""Independent local and website bots; only the current environment can run."""
import sqlite3
from contextlib import closing
from pathlib import Path

from telegram_bot import BotError, BotService

PROFILE_LABELS = {"local": "آزمایش محلی", "website": "وب‌سایت"}


def create_bot_profiles(database, client_factory, environment, *, background_allowed=True):
    if environment not in PROFILE_LABELS:
        raise ValueError("BOMIA_BOT_ENV must be local or website")
    website_path = Path(database).resolve()
    local_path = website_path.with_name(website_path.stem + ".local-bot" + website_path.suffix)
    profiles = {
        "website": BotService(website_path, client_factory, run_allowed=environment == "website", background_allowed=background_allowed),
        "local": BotService(local_path, client_factory, run_allowed=environment == "local", background_allowed=background_allowed),
    }
    # Keep the old database/key as the website profile. Copy only editable
    # menu/message content into the new test profile, never credentials or users.
    with closing(sqlite3.connect(local_path, timeout=10)) as local, local:
        local.execute("CREATE TABLE IF NOT EXISTS bot_profile_migrations (name TEXT PRIMARY KEY)")
        local.execute("BEGIN IMMEDIATE")
        fresh = local.execute("INSERT OR IGNORE INTO bot_profile_migrations VALUES ('initial_content')").rowcount
        if fresh and not profiles["local"]._settings()["token_ciphertext"]:
            with closing(sqlite3.connect(website_path, timeout=10)) as website:
                categories = website.execute("SELECT id,title,emoji,response_text,sort_order,full_width,enabled,parent_id,image_url,image_file,generation_prompt FROM bot_categories").fetchall()
                local.execute("DELETE FROM bot_categories")
                local.executemany("INSERT INTO bot_categories(id,title,emoji,response_text,sort_order,full_width,enabled,parent_id,image_url,image_file,generation_prompt) VALUES (?,?,?,?,?,?,?,?,?,?,?)", categories)
                intro = website.execute("SELECT intro FROM bot_menu_settings WHERE id=1").fetchone()[0]
                local.execute("UPDATE bot_menu_settings SET intro=? WHERE id=1", (intro,))
                messages = website.execute("SELECT description,welcome_message,messages_configured FROM bot_settings WHERE id=1").fetchone()
                local.execute("UPDATE bot_settings SET description=?,welcome_message=?,messages_configured=? WHERE id=1", messages)

    def guard(profile, bot_id):
        for other_profile, other in profiles.items():
            settings = other._settings()
            if other_profile != profile and settings["token_ciphertext"] and settings["bot_id"] == bot_id:
                raise BotError("برای آزمایش محلی و وب‌سایت باید دو ربات متفاوت در BotFather بسازید. این ربات در پروفایل دیگر ذخیره شده است.")

    for profile, service in profiles.items():
        service.identity_guard = lambda bot_id, profile=profile: guard(profile, bot_id)
    return profiles
