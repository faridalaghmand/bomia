"""Shared errors, chat actions and cross-process locks for Telegram workers."""
import os
import threading
from contextlib import contextmanager


CHAT_ACTION_INTERVAL = 4  # Telegram clears a chat action within five seconds.


class BotError(Exception):
    def __init__(self, message, code=0, retry_after=0):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class PhotoStyleRequired(BotError):
    """A photo arrived before the user picked an available style."""


@contextmanager
def telegram_chat_action(client, chat_id, action, *, start_timeout=None):
    """Refresh a chat action while work runs, with an optional reply wait budget."""
    stopped = threading.Event()
    first_action_done = threading.Event()

    def refresh():
        try:
            while not stopped.is_set():
                client.call('sendChatAction', chat_id=chat_id, action=action)
                first_action_done.set()
                stopped.wait(CHAT_ACTION_INTERVAL)
        except BotError:
            pass
        finally:
            first_action_done.set()

    worker = threading.Thread(target=refresh, name='bomia-telegram-chat-action', daemon=True)
    worker.start()
    try:
        first_action_done.wait(start_timeout)
        yield
    finally:
        stopped.set()
        if start_timeout is None:
            worker.join(timeout=2)


class WorkerLock:
    def __init__(self, path, busy_message=None):
        self.file = open(path, "a+b")
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b"0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise BotError(busy_message or "ربات در حال اجرا یا تغییر است. ابتدا آن را متوقف کنید و دوباره تلاش کنید.") from None

    def close(self):
        if self.file.closed:
            return
        try:
            self.file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        finally:
            self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
