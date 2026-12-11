"""cPanel/Passenger WSGI entry point; local development still uses main.py."""
import os
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_ROOT))
os.environ.setdefault("COOKIE_SECURE", "1")
os.environ.setdefault("BOMIA_BOT_ENV", "website")
os.environ.setdefault("BOMIA_EXTERNAL_WORKER", "1")
# Match the image worker's resource limits when web requests validate photos.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

from main import app
from web_paths import BlogPathMiddleware

application = BlogPathMiddleware(app)
