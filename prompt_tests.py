"""Private, short-lived Codex tests owned by the admin who started them."""

import io
import secrets
import sqlite3
import time
from contextlib import closing

from werkzeug.datastructures import FileStorage

from bot_common import BotError


TEST_TTL = 24 * 60 * 60
ACTIVE_STATES = ('queued', 'generating')


class PromptTests:
    def __init__(self, images):
        self.images = images
        self.db = images.bot._db
        self.next_prune = 0
        with closing(self.db()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS admin_prompt_tests (
                admin_id INTEGER PRIMARY KEY, id TEXT NOT NULL, category_id INTEGER,
                prompt TEXT NOT NULL, previous_prompt TEXT NOT NULL,
                source_image BLOB NOT NULL, result_image BLOB,
                state TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL
            )''')

    @property
    def available(self):
        return bool(self.images.generator.executable())

    def latest(self, admin_id):
        with closing(self.db()) as db:
            row = db.execute('''SELECT id,category_id,prompt,previous_prompt,state,error
                FROM admin_prompt_tests WHERE admin_id=? AND updated_at>=?''',
                (admin_id, time.time() - TEST_TTL)).fetchone()
        return dict(row) if row else None

    def image(self, admin_id, test_id, kind):
        column = {'input': 'source_image', 'output': 'result_image'}.get(kind)
        if not column:
            return None
        with closing(self.db()) as db:
            row = db.execute(f'''SELECT {column} FROM admin_prompt_tests
                WHERE admin_id=? AND id=? AND updated_at>=?''',
                (admin_id, test_id, time.time() - TEST_TTL)).fetchone()
        return row[0] if row else None

    def enqueue(self, admin_id, category_id, prompt, previous, upload, source_id):
        if not self.available:
            raise BotError('سرویس ساخت تصویر در این محیط در دسترس نیست.', 503)
        reused = not (upload and upload.filename)
        if reused:
            source = self.image(admin_id, source_id, 'input')
            if not source:
                raise BotError('یک عکس برای آزمایش انتخاب کنید.', 422)
            # The retained image was already cleaned. Recheck the current safety choices.
            self.images.validate_source(FileStorage(stream=io.BytesIO(source), filename='reference.webp'), isolated=True)
        else:
            source = self.images.validate_source(upload, isolated=True)
        with closing(self.db()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('''SELECT id,state FROM admin_prompt_tests
                WHERE admin_id=? AND updated_at>=?''', (admin_id, time.time() - TEST_TTL)).fetchone()
            if current and current['state'] in ACTIVE_STATES:
                raise BotError('یک آزمایش در جریان است. منتظر نتیجه بمانید.', 409)
            if reused and (not current or current['id'] != source_id):
                raise BotError('عکس آزمایش تغییر کرده است. صفحه را تازه کنید و دوباره امتحان کنید.', 409)
            db.execute('''INSERT INTO admin_prompt_tests
                (admin_id,id,category_id,prompt,previous_prompt,source_image,state,updated_at)
                VALUES (?,?,?,?,?,?,'queued',?) ON CONFLICT(admin_id) DO UPDATE SET
                id=excluded.id,category_id=excluded.category_id,prompt=excluded.prompt,
                previous_prompt=excluded.previous_prompt,source_image=excluded.source_image,state='queued',
                result_image=NULL,error='',updated_at=excluded.updated_at''',
                (admin_id, secrets.token_hex(16), category_id, prompt, previous, source, time.time()))

    def kick(self):
        if not self.images.bot.background_allowed:
            return
        with closing(self.db()) as db, db:
            if time.monotonic() >= self.next_prune:
                db.execute('DELETE FROM admin_prompt_tests WHERE updated_at<?', (time.time() - TEST_TTL,))
                self.next_prune = time.monotonic() + 60
            pending = db.execute("SELECT 1 FROM admin_prompt_tests WHERE state IN ('queued','generating') LIMIT 1").fetchone()
        if pending:
            self.images.start_worker(self.images.generation_lock, self._work, 'bomia-prompt-test')

    def _work(self, lock):
        with lock:
            with closing(self.db()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                db.execute("""UPDATE admin_prompt_tests SET state='failed',error=?
                    WHERE state='generating'""", ('آزمایش قبلی متوقف شد. دوباره امتحان کنید.',))
                row = db.execute("""SELECT admin_id,id,prompt,source_image FROM admin_prompt_tests
                    WHERE state='queued' AND updated_at>=? ORDER BY updated_at LIMIT 1""",
                    (time.time() - TEST_TTL,)).fetchone()
                if row is None:
                    return
                key = (row['admin_id'], row['id'])
                db.execute("UPDATE admin_prompt_tests SET state='generating' WHERE admin_id=? AND id=?", key)
            try:
                if not self.available:
                    raise BotError('سرویس ساخت تصویر در این محیط در دسترس نیست.')
                result = self.images.generate_result(row['source_image'], row['prompt'], isolated=True)
                state, error = 'ready', ''
            except (BotError, OSError, sqlite3.Error, ValueError) as exc:
                result, state = None, 'failed'
                error = str(exc) if isinstance(exc, BotError) else 'آزمایش کامل نشد. دوباره امتحان کنید.'
            with closing(self.db()) as db, db:
                db.execute('''UPDATE admin_prompt_tests SET state=?,error=?,result_image=?,updated_at=?
                    WHERE admin_id=? AND id=? AND state='generating' ''', (state, error, result, time.time(), *key))
                pending = db.execute("SELECT 1 FROM admin_prompt_tests WHERE state='queued' LIMIT 1").fetchone()
        if pending:
            self.kick()
