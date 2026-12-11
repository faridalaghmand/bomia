"""List Bomia customers alongside the active bot's audience."""
from contextlib import closing

from audience import USER_CREDIT_FIELDS
from bot_credits import STARTING_CREDITS
from customer_auth import DIGITS
from customer_credits import WEBSITE_WALLET


PAGE_SIZE = 25

TELEGRAM_ROWS = """
    SELECT u.bot_id, u.chat_id, u.first_name, u.last_name, u.username, u.blocked,
           u.first_seen, u.last_seen, NULL AS account_id, NULL AS phone, 'telegram' AS source,
           u.bot_id AS wallet_bot_id, u.chat_id AS wallet_chat_id
    FROM bot_users u WHERE u.bot_id=:bot_id
"""

CUSTOMER_ROWS = """
    SELECT u.bot_id, u.chat_id, u.first_name, u.last_name, u.username, u.blocked,
           CASE WHEN :first_login IS NULL THEN u.first_seen
                ELSE MIN(u.first_seen, :first_login) END AS first_seen,
           MAX(u.last_seen, COALESCE(:last_login, u.last_seen)) AS last_seen,
           a.id AS account_id, a.phone, CASE WHEN a.id IS NULL THEN 'telegram' ELSE 'linked' END AS source,
           u.bot_id AS wallet_bot_id, u.chat_id AS wallet_chat_id
    FROM bot_users u LEFT JOIN customer_accounts a ON a.bot_id=u.bot_id AND a.chat_id=u.chat_id
    WHERE u.bot_id=:bot_id
    UNION ALL
    SELECT NULL, NULL, '', '', '', NULL,
           (SELECT MIN(seen_at) FROM (
                SELECT :first_login AS seen_at UNION ALL
                SELECT MIN(c.created_at) FROM bot_credit_entries c
                WHERE c.bot_id=:website_wallet AND c.chat_id=a.id)),
           :last_login, a.id, a.phone, 'web',
           COALESCE(a.bot_id, :website_wallet), COALESCE(a.chat_id, a.id)
    FROM customer_accounts a
    WHERE NOT EXISTS (SELECT 1 FROM bot_users u
                      WHERE u.bot_id=:bot_id AND u.bot_id=a.bot_id AND u.chat_id=a.chat_id)
"""


def directory(audience, bot_id, query="", today=False, page=1, *, requested=False):
    start, end = audience.today_bounds()
    args = dict(bot_id=bot_id, website_wallet=WEBSITE_WALLET, starting_credits=STARTING_CREDITS, start=start, end=end)
    filters = []
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        args["query"] = f"%{escaped}%"
        args["number_query"] = args["query"].translate(DIGITS)
        filters.append(r"""(first_name LIKE :query ESCAPE '\' OR last_name LIKE :query ESCAPE '\'
            OR (first_name || ' ' || last_name) LIKE :query ESCAPE '\'
            OR username LIKE :query ESCAPE '\' OR CAST(chat_id AS TEXT) LIKE :number_query ESCAPE '\'
            OR phone LIKE :number_query ESCAPE '\')""")
    if today:
        filters.append("first_seen >= :start AND first_seen < :end")
    if requested:
        filters.append("chat_id IS NOT NULL AND credit_requested")
    where = " WHERE " + " AND ".join(filters) if filters else ""
    with closing(audience.db()) as db, db:
        db.execute("BEGIN")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(customer_accounts)")}
        source = TELEGRAM_ROWS
        if columns:
            source = CUSTOMER_ROWS.replace(":first_login", "a.first_login_at" if "first_login_at" in columns else "NULL")
            source = source.replace(":last_login", "a.last_login_at" if "last_login_at" in columns else "NULL")
        credit_fields = USER_CREDIT_FIELDS.replace("u.bot_id", "u.wallet_bot_id").replace("u.chat_id", "u.wallet_chat_id")
        users = f"""WITH identities AS ({source}), users AS (
            SELECT u.*, {credit_fields} FROM identities u) """
        stats = dict(db.execute(users + """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(first_seen >= :start AND first_seen < :end), 0) AS today,
                   COUNT(chat_id) AS telegram_total,
                   COALESCE(SUM(blocked=0), 0) AS reachable,
                   COALESCE(SUM(credit_requested AND chat_id IS NOT NULL), 0) AS credit_requests
            FROM users""", args).fetchone())
        total = db.execute(users + "SELECT COUNT(*) FROM users" + where, args).fetchone()[0] if where else stats["total"]
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(1, min(page, pages))
        rows = db.execute(users + """
            SELECT *, CASE WHEN wallet_bot_id=:website_wallet AND NOT EXISTS (
                SELECT 1 FROM bot_credit_entries c WHERE c.bot_id=:website_wallet
                AND c.chat_id=users.wallet_chat_id AND c.kind='grant' AND c.reference='starter:' || users.wallet_chat_id
            ) THEN :starting_credits ELSE 0 END AS pending_welcome
            FROM users""" + where + """
            ORDER BY first_seen DESC, chat_id, account_id LIMIT :limit OFFSET :offset""",
                          args | {"limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE}).fetchall()
    result = [dict(row) for row in rows]
    for row in result:
        row["credit_balance"] += row.pop("pending_welcome")
    return stats, {"rows": result, "total": total, "page": page, "pages": pages}
