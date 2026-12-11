"""Opt-in sharing and conversations for finished website images."""

import secrets
import time
from contextlib import closing


COMMENT_LENGTH = 500
VISIBLE_POSTS = """
    FROM community_posts p JOIN web_image_jobs j ON j.id=p.job_id
    JOIN customer_accounts a ON a.id=j.account_id
    WHERE p.shared_at IS NOT NULL AND j.state='ready' AND j.image IS NOT NULL
"""
POST_FIELDS = """p.id, j.style, j.account_id=? AS mine,
    EXISTS(SELECT 1 FROM community_likes l WHERE l.post_id=p.id AND l.account_id=?) AS liked,
    (SELECT COUNT(*) FROM community_likes l WHERE l.post_id=p.id) AS likes,
    (SELECT COUNT(*) FROM community_comments c WHERE c.post_id=p.id) AS comments"""


class Community:
    def __init__(self, connect):
        self.db = connect
        with closing(self.db()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS community_posts (
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE, shared_at REAL
                );
                CREATE INDEX IF NOT EXISTS community_feed_order ON community_posts(shared_at DESC, id DESC)
                    WHERE shared_at IS NOT NULL;
                CREATE TABLE IF NOT EXISTS community_likes (
                    post_id TEXT NOT NULL, account_id INTEGER NOT NULL, PRIMARY KEY (post_id, account_id)
                );
                CREATE INDEX IF NOT EXISTS community_likes_account ON community_likes(account_id);
                CREATE TABLE IF NOT EXISTS community_comments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, post_id TEXT NOT NULL,
                    account_id INTEGER NOT NULL, body TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS community_comments_post ON community_comments(post_id, id DESC);
                CREATE INDEX IF NOT EXISTS community_comments_account ON community_comments(account_id);
                CREATE TRIGGER IF NOT EXISTS community_clean_job AFTER DELETE ON web_image_jobs BEGIN
                    DELETE FROM community_likes WHERE post_id IN (SELECT id FROM community_posts WHERE job_id=OLD.id);
                    DELETE FROM community_comments WHERE post_id IN (SELECT id FROM community_posts WHERE job_id=OLD.id);
                    DELETE FROM community_posts WHERE job_id=OLD.id;
                END;
                CREATE TRIGGER IF NOT EXISTS community_clean_customer AFTER DELETE ON customer_accounts BEGIN
                    DELETE FROM community_likes WHERE account_id=OLD.id;
                    DELETE FROM community_comments WHERE account_id=OLD.id;
                END;
            """)

    def shares(self, job_ids):
        if not job_ids:
            return {}
        placeholders = ",".join("?" for _ in job_ids)
        with closing(self.db()) as db:
            rows = db.execute(f"""SELECT p.job_id, p.id {VISIBLE_POSTS} AND p.job_id IN ({placeholders})""", job_ids)
            return {row["job_id"]: row["id"] for row in rows}

    def share(self, account_id, job_id, visible):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            ready = db.execute("""SELECT 1 FROM web_image_jobs j JOIN customer_accounts a ON a.id=j.account_id
                WHERE j.id=? AND a.id=? AND j.state='ready' AND j.image IS NOT NULL""", (job_id, account_id)).fetchone()
            if not ready:
                return False
            if visible:
                db.execute("""INSERT INTO community_posts(id, job_id, shared_at) VALUES (?, ?, ?)
                    ON CONFLICT(job_id) DO UPDATE SET shared_at=COALESCE(community_posts.shared_at, excluded.shared_at)""",
                           (secrets.token_hex(16), job_id, time.time()))
            else:
                db.execute("UPDATE community_posts SET shared_at=NULL WHERE job_id=?", (job_id,))
            return True

    def feed(self, viewer, limit, offset):
        with closing(self.db()) as db:
            return db.execute(f"""SELECT {POST_FIELDS} {VISIBLE_POSTS}
                ORDER BY p.shared_at DESC, p.id DESC LIMIT ? OFFSET ?""", (viewer, viewer, limit, offset)).fetchall()

    def detail(self, viewer, post_id, limit, offset):
        with closing(self.db()) as db:
            db.execute("BEGIN")
            post = db.execute(f"SELECT {POST_FIELDS}, j.account_id, j.id AS job_id {VISIBLE_POSTS} AND p.id=?",
                              (viewer, viewer, post_id)).fetchone()
            if not post:
                return None, []
            comments = db.execute("""SELECT id, body, account_id=? AS mine, account_id=? AS by_owner
                FROM community_comments WHERE post_id=? ORDER BY id DESC LIMIT ? OFFSET ?""",
                                  (viewer, post["account_id"], post_id, limit, offset)).fetchall()
            return post, comments

    def image(self, post_id):
        with closing(self.db()) as db:
            row = db.execute(f"SELECT j.image {VISIBLE_POSTS} AND p.id=?", (post_id,)).fetchone()
            return row["image"] if row else None

    def _acting_post(self, db, post_id, actor):
        db.execute("BEGIN IMMEDIATE")
        return db.execute(f"""SELECT j.account_id {VISIBLE_POSTS} AND p.id=?
            AND EXISTS(SELECT 1 FROM customer_accounts WHERE id=?)""", (post_id, actor)).fetchone()

    def like(self, post_id, actor, liked):
        with closing(self.db()) as db, db:
            if not self._acting_post(db, post_id, actor):
                return False
            if liked:
                db.execute("INSERT OR IGNORE INTO community_likes(post_id, account_id) VALUES (?, ?)", (post_id, actor))
            else:
                db.execute("DELETE FROM community_likes WHERE post_id=? AND account_id=?", (post_id, actor))
            return True

    def comment(self, post_id, actor, body):
        with closing(self.db()) as db, db:
            if not self._acting_post(db, post_id, actor):
                return False
            db.execute("INSERT INTO community_comments(post_id, account_id, body) VALUES (?, ?, ?)",
                       (post_id, actor, body))
            return True

    def remove_comment(self, post_id, actor, comment_id):
        with closing(self.db()) as db, db:
            post = self._acting_post(db, post_id, actor)
            if not post:
                return False
            removed = db.execute("""DELETE FROM community_comments WHERE id=? AND post_id=?
                AND (account_id=? OR ?=?)""", (comment_id, post_id, actor, post["account_id"], actor))
            return bool(removed.rowcount)
