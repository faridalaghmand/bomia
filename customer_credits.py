"""Resolve website accounts and linked Telegram users to the shared credit ledger."""
import time
from contextlib import closing

from bot_common import BotError
from bot_credits import CreditStore, MAX_BALANCE

WEBSITE_WALLET = 0


def account_wallet(db, account_id):
    account = db.execute("SELECT bot_id, chat_id FROM customer_accounts WHERE id=?", (account_id,)).fetchone()
    if not account:
        raise BotError("حساب بومیا پیدا نشد.", 404)
    if account["bot_id"] is None:
        return WEBSITE_WALLET, account_id
    return account["bot_id"], account["chat_id"]


def customer_balance(connect, account_id):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        wallet = account_wallet(db, account_id)
        if wallet[0] == WEBSITE_WALLET:
            CreditStore.grant_starting(db, *wallet)
        return CreditStore.balance(db, *wallet)


def admin_grant_customer_credit(connect, account_id, expected_wallet, amount, reference, admin_id, note):
    note = CreditStore.validate_grant(amount, reference, note)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        wallet = account_wallet(db, account_id)
        if wallet != expected_wallet:
            raise BotError("اتصال حساب تغییر کرده است. صفحه را تازه کنید.", 409)
        if wallet[0] == WEBSITE_WALLET:
            CreditStore.grant_starting(db, *wallet)
        return CreditStore._change(db, *wallet, "grant", reference, amount, admin_id, note)


def link_website_wallet(db, source_id, target_id, telegram_wallet):
    """Keep one welcome grant and carry over the website's unspent purchased credits."""
    source_wallet = WEBSITE_WALLET, source_id
    contributed = db.execute("""SELECT COALESCE(SUM(change), 0) FROM bot_credit_entries
        WHERE bot_id=? AND chat_id=? AND kind='grant' AND reference<>?""",
                             (*source_wallet, f"starter:{source_id}")).fetchone()[0]
    transfer = min(contributed, CreditStore.balance(db, *source_wallet))
    if transfer + CreditStore.balance(db, *telegram_wallet) > MAX_BALANCE:
        raise BotError("موجودی حساب‌ها از سقف مجاز بیشتر است.", 409)
    if transfer:
        db.execute("""INSERT INTO bot_credit_entries(bot_id, chat_id, kind, reference, change, note, created_at)
            VALUES (?, ?, 'grant', ?, ?, 'انتقال موجودی خریداری‌شده از حساب وب', ?)
            ON CONFLICT(bot_id, kind, reference) DO NOTHING""",
                   (*telegram_wallet, f"website:{source_id}", transfer, time.time()))
    tables = {row[0] for row in db.execute("""SELECT name FROM sqlite_master
        WHERE type='table' AND name IN ('web_image_jobs','sep_orders','zarinpal_orders','community_likes','community_comments')""")}
    if "zarinpal_orders" in tables and source_id != target_id:
        db.execute("UPDATE zarinpal_orders SET account_id=? WHERE account_id=?", (target_id, source_id))
    if "web_image_jobs" in tables and source_id != target_id:
        db.execute("UPDATE web_image_jobs SET account_id=? WHERE account_id=?", (target_id, source_id))
    if "community_likes" in tables and source_id != target_id:
        db.execute("""INSERT OR IGNORE INTO community_likes(post_id, account_id)
            SELECT post_id, ? FROM community_likes WHERE account_id=?""", (target_id, source_id))
        db.execute("DELETE FROM community_likes WHERE account_id=?", (source_id,))
    if "community_comments" in tables and source_id != target_id:
        db.execute("UPDATE community_comments SET account_id=? WHERE account_id=?", (target_id, source_id))
    if "sep_orders" in tables:
        db.execute("""UPDATE sep_orders SET bot_id=?, chat_id=? WHERE bot_id=? AND chat_id=?
            AND state IN ('creating','ready','verifying','review')""", (*telegram_wallet, *source_wallet))
