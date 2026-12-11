"""The optional Yalda greeting card treatment."""

import io
from html import escape
from pathlib import Path
from unicodedata import bidirectional, category, normalize

from PIL import Image
from resvg_py import svg_to_bytes

from bot_common import BotError


YALDA_TITLE = "جشن شب یلدا"
YALDA_OVERLAY = Path(__file__).with_name("static") / "images" / "cards" / "yalda.png"
YALDA_BLANK_OVERLAY = YALDA_OVERLAY.with_name("yalda-blank.png")
CARD_FONT = Path(__file__).with_name("static") / "fonts" / "peyda-card.ttf"
CARD_TEXT_LIMIT = 60
CARD_TEXT_PROMPT = f"✏️ متن دلخواه کارت رو در یک پیام بفرست (تا {CARD_TEXT_LIMIT} نویسه)."
CARD_FORMATS = {"portrait", "card", "custom"}
YALDA_CARD_DIRECTION = (
    "For the greeting card edition, use a slightly wider portrait and position the intended "
    "subject or group in the center-right, while keeping their faces clearly visible. "
    "Reserve a quiet, dark background area in the upper left, from about 7 to 48 percent of "
    "the canvas width and 6 to 24 percent of the height. Keep faces, hands, bright lamps, "
    "and foreground props out of this area. This layout takes priority over any other subject "
    "placement in the style. The image should contain no lettering or graphic borders."
)


def clean_card_text(text):
    cleaned = " ".join(normalize("NFC", text).split())
    if not any(category(char)[0] in "LNPS" for char in cleaned):
        raise BotError("لطفاً برای کارت یک متن بفرست.")
    if len(cleaned) > CARD_TEXT_LIMIT:
        raise BotError(f"متن کارت رو کوتاه‌تر کن تا حداکثر {CARD_TEXT_LIMIT} نویسه باشه.")
    if any(category(char) in {"Cc", "Cs"} or char in "\ufffe\uffff" for char in cleaned):
        raise BotError("متن کارت نویسهٔ ناخوانا داره. لطفاً دوباره بفرست.")
    return cleaned


def _render_line(text, *, rtl):
    if rtl:
        text = "\u202b" + text + "\u202c"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="4096" height="132">'
        '<text x="2048" y="92" text-anchor="middle" font-size="64" fill="#fff0d6" '
        'font-family="Peyda Card">'
        f"{escape(text)}</text></svg>"
    )
    png = svg_to_bytes(svg_string=svg, font_files=[str(CARD_FONT)], font_family="Peyda Card")
    with Image.open(io.BytesIO(png)) as image:
        bounds = image.getbbox()
        if bounds is None:
            raise BotError("این متن با فونت کارت قابل نمایش نیست.")
        return image.crop(bounds)


def _draw_card_text(card, text):
    direction = next((direction for char in text if (direction := bidirectional(char)) in {"L", "R", "AL"}), "L")
    rtl = direction != "L"
    line = _render_line(text, rtl=rtl)
    lines = [line]
    spaces = [i for i, char in enumerate(text) if char == " "]
    if line.width > 366 and spaces:
        split = min(spaces, key=lambda i: abs(2 * i - len(text)))
        lines = [_render_line(text[:split], rtl=rtl), _render_line(text[split + 1:], rtl=rtl)]

    scale = min(1, 366 / max(line.width for line in lines),
                99 / sum(line.height for line in lines))
    if scale < 1:
        lines = [line.resize((max(1, round(line.width * scale)), max(1, round(line.height * scale))),
                             Image.Resampling.LANCZOS) for line in lines]
    gap = 10
    top = 227 - (sum(line.height for line in lines) + gap * (len(lines) - 1)) // 2
    for line in lines:
        card.alpha_composite(line, ((552 - line.width) // 2, top))
        top += line.height + gap


def add_yalda_overlay(portrait, text=""):
    overlay_path = YALDA_BLANK_OVERLAY if text else YALDA_OVERLAY
    with Image.open(io.BytesIO(portrait)) as photo, Image.open(overlay_path) as overlay:
        card = Image.alpha_composite(photo.convert("RGBA"), overlay)
        if text:
            _draw_card_text(card, text)
        with io.BytesIO() as result:
            card.convert("RGB").save(result, format="WEBP", quality=94)
            return result.getvalue()


def format_keyboard(markup, token, *, mode="portrait"):
    options = [
        {"text": ("✓ " if mode == "portrait" else "") + "عکس معمولی",
         "callback_data": f"format:{token}:portrait"},
        {"text": ("✓ " if mode == "card" else "") + ("💌 کارت تبریک" if mode == "portrait" else "💌 متن پیش‌فرض"),
         "callback_data": f"format:{token}:card"},
    ]
    keyboard = [options]
    if mode != "portrait":
        keyboard.append([
            {"text": ("✓ " if mode == "custom" else "") + "✏️ متن دلخواه",
             "callback_data": f"format:{token}:custom"},
        ])
    return {"inline_keyboard": keyboard + markup["inline_keyboard"]}
