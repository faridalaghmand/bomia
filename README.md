# Bomia | بومیا

Bomia is a Persian-language AI photo studio. Choose a visual style, upload a photo, and generate a new image. The public gallery shows the original photo alongside the result, so you can see what a style changes before you try it.

[Visit Bomia](https://bomia.ir/) · [Screenshots](#screenshots) · [Run locally](#run-locally)

![Bomia homepage with the Persian navigation and AI photo studio hero](docs/screenshots/homepage.webp)

## What you can do

- **Make an image from your photo.** Explore portraits, birthdays, cinematic scenes, illustrations, photo restoration, and product photography.
- **Compare styles before uploading.** Browse before-and-after examples, open a full-size result, or go straight to the matching style in Studio.
- **Find cinematic inspiration.** The homepage showcase lets you switch between epic landscapes, noir, two sci-fi scenes, and a custom movie poster.
- **Keep track of your work.** The account area keeps generated images, downloads, and credit balances together. The Telegram bot offers a second way to browse styles and request images.
- **Read the magazine.** The Persian editorial section covers photo composition, portraits, and ideas for working with AI images.

## Screenshots

### Cinematic showcase

![Desktop cinematic showcase with selectable styles and a wide mountain portrait](docs/screenshots/cinematic.webp)

### Before and after

![Bomia homepage grid with six photo transformations and before-and-after labels](docs/screenshots/before-after.webp)

![Side-by-side comparison of a source portrait and its editorial result](docs/screenshots/portrait-example.webp)

### Birthday and product galleries

![Birthday gallery with portrait and celebration examples](docs/screenshots/birthday-gallery.webp)

![Product gallery featuring perfume and ceramic mug examples](docs/screenshots/product-gallery.webp)

### Magazine and mobile layout

| Persian magazine | Cinematic showcase on mobile |
| --- | --- |
| <img src="docs/screenshots/magazine.webp" alt="Bomia magazine with Persian article previews" width="670"> | <img src="docs/screenshots/cinematic-mobile.webp" alt="Cinematic style picker and mountain portrait stacked on mobile" width="230"> |

## Run locally

The app uses Python, Flask, Jinja templates, and SQLite. The homepage, gallery, and magazine run locally with the bundled sample images. Live image generation, SMS sign-in, Telegram, and payments use separate service configuration.

```bash
python -m venv .venv
# Activate the virtual environment before installing dependencies.
python -m pip install -r requirements.txt
python main.py
```

Open `http://127.0.0.1:5050`. On a fresh database, set the `BOMIA_ADMIN_PASSWORD` environment variable before the first launch that needs an admin account. The app creates the owner account if the database has no admins. The password can be removed from the environment after setup. Admin sign-in is at `/admin/login`.

Run the Python tests with `python -m unittest discover -s tests`.

## Project layout

| Path | Purpose |
| --- | --- |
| `main.py` | Flask application and admin entry points |
| `public_site.py` | Homepage, gallery, and public Studio routes |
| `web_studio.py` | Authenticated Studio and image jobs |
| `telegram_bot.py` | Telegram bot integration |
| `templates/`, `static/` | RTL interface, styles, scripts, and visual assets |
| `content/` | Style catalog, previews, and editorial content |
| `tests/` | Application tests |
