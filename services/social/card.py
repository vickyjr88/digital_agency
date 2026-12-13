"""A 1080x1920 JPEG for a WhatsApp Status. Drawn on request and not stored.

Text uses a real font file when the machine has one. Pillow raises if a named
font is missing, so there is no silent fallback to a different face mid-word.
"""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

WIDTH = 1080
HEIGHT = 1920
INK = (245, 242, 235)
GOLD = (228, 195, 106)
GROUND = (11, 13, 18)
MUTED = (176, 174, 166)

_FONT_FILES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
)


def render(wordmark: str, name: str, price: str, phone: str, photo: bytes | None = None) -> bytes:
    image = Image.new("RGB", (WIDTH, HEIGHT), GROUND)
    draw = ImageDraw.Draw(image)
    title_font = _font(64)
    draw.text((WIDTH / 2, 78), (wordmark or "Volt254").upper(), font=title_font, fill=INK, anchor="mm")
    photo_box = (48, 150, WIDTH - 48, 150 + 1080)
    _paste_photo(image, photo, photo_box)
    y = 1280
    y = _wrapped(draw, name or "Volt254", 56, y, 64, INK, max_lines=2)
    y += 18
    price_font = _font(42)
    draw.text((64, y), price or "Price on request", font=price_font, fill=GOLD)
    y += 78
    body = _font(32)
    draw.text((64, y), "Reply to this status to order", font=body, fill=INK)
    y += 64
    small = _font(28)
    draw.text((64, y), "volt254.co.ke", font=small, fill=MUTED)
    draw.text((64, y + 44), phone or "", font=small, fill=MUTED)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85, optimize=True)
    return buffer.getvalue()


def _paste_photo(canvas: Image.Image, photo: bytes | None, box: tuple[int, int, int, int]) -> None:
    width = box[2] - box[0]
    height = box[3] - box[1]
    if not photo:
        return
    try:
        opened = Image.open(io.BytesIO(photo))
        opened = ImageOps.exif_transpose(opened).convert("RGB")
    except Exception:
        return
    # The whole product stays in view: fit it inside a white plate instead of cropping it.
    fitted = ImageOps.contain(opened, (width, height), method=Image.Resampling.LANCZOS)
    canvas.paste((255, 255, 255), box)
    canvas.paste(fitted, (box[0] + (width - fitted.width) // 2, box[1] + (height - fitted.height) // 2))


def _wrapped(draw, text: str, start: int, y: int, margin: int, fill, max_lines: int) -> int:
    size = start
    while size >= 32:
        font = _font(size)
        lines = _lines(draw, text, font, WIDTH - margin * 2)
        if len(lines) <= max_lines:
            break
        size -= 4
    else:
        font = _font(32)
        lines = _lines(draw, text, font, WIDTH - margin * 2)[:max_lines]
        if lines:
            lines[-1] = lines[-1][:40].rstrip() + "…"
    for line in lines[:max_lines]:
        draw.text((margin, y), line, font=font, fill=fill)
        y += size + 8
    return y


def _lines(draw, text: str, font, width: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines = []
    current = words[0]
    for word in words[1:]:
        trial = current + " " + word
        if draw.textlength(trial, font=font) <= width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _font(size: int):
    for path in _FONT_FILES:
        if Path(path).is_file():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()
