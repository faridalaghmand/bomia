"""Retain finished images for the admin gallery independently of the job queues."""

from contextlib import closing


TELEGRAM_RESULT = "COALESCE(j.result_preview, CASE WHEN j.state IN ('ready','delivering') THEN j.image END)"
TELEGRAM_RESULTS = f"""
    SELECT 'telegram', j.id, j.bot_id, j.chat_id, j.title, j.created_at, {TELEGRAM_RESULT}
    FROM bot_image_requests j JOIN bot_users u ON u.bot_id=j.bot_id AND u.chat_id=j.chat_id
    WHERE j.state IN ('ready','delivering','delivered','delivery_unknown') AND {TELEGRAM_RESULT} IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM bot_user_deletions d
          WHERE d.bot_id=u.bot_id AND d.chat_id=u.chat_id AND d.deleted_at>=j.created_at)
"""
WEB_RESULTS = """
    SELECT 'web', j.id, a.bot_id, a.chat_id, j.style, j.finished_at, j.image
    FROM web_image_jobs j JOIN customer_accounts a ON a.id=j.account_id
    JOIN bot_users u ON u.bot_id=a.bot_id AND u.chat_id=a.chat_id
    WHERE j.state='ready' AND j.finished_at IS NOT NULL AND j.image IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM bot_user_deletions d
          WHERE d.bot_id=u.bot_id AND d.chat_id=u.chat_id AND d.deleted_at>=j.created_at)
"""
INSERT_RESULT = """INSERT OR IGNORE INTO admin_image_results
    (source, job_id, bot_id, chat_id, style, created_at, image)"""


def install_image_archive(connect, *, telegram, web):
    """Backfill results still in storage and archive future completions, including those written by the worker."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS admin_image_results (
            source TEXT NOT NULL, job_id TEXT NOT NULL, bot_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
            style TEXT NOT NULL, created_at REAL NOT NULL, image BLOB NOT NULL, PRIMARY KEY (source, job_id)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS admin_image_results_user
            ON admin_image_results(bot_id, chat_id, created_at DESC)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS remove_admin_images_for_bot_user AFTER DELETE ON bot_users
            BEGIN
                DELETE FROM admin_image_results WHERE bot_id=OLD.bot_id AND chat_id=OLD.chat_id;
            END""")
        if telegram:
            archive_result(db, "archive_telegram_image", TELEGRAM_RESULTS, "bot_image_requests")
        if web:
            archive_result(db, "archive_web_image", WEB_RESULTS, "web_image_jobs")
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS archive_images_when_telegram_linked
                AFTER UPDATE OF bot_id, chat_id ON customer_accounts
                WHEN NEW.bot_id IS NOT NULL AND NEW.chat_id IS NOT NULL
                BEGIN
                    {INSERT_RESULT} {WEB_RESULTS} AND j.account_id=NEW.id;
                END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS remove_admin_images_for_customer AFTER DELETE ON customer_accounts
                BEGIN
                    DELETE FROM admin_image_results WHERE source='web' AND bot_id=OLD.bot_id AND chat_id=OLD.chat_id;
                END""")


def archive_result(db, trigger, selection, table):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name=?", (trigger,)).fetchone():
        db.execute(f"{INSERT_RESULT} {selection}")
        for event in ("INSERT", "UPDATE"):
            name = trigger if event == "INSERT" else f"{trigger}_update"
            db.execute(f"""CREATE TRIGGER {name} AFTER {event} ON {table}
                BEGIN
                    {INSERT_RESULT} {selection} AND j.id=NEW.id;
                END""")
