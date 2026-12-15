"""Link preview pictures (1200 x 630) for Volt254 landing pages: stores, categories, products and the store list.

Facebook, WhatsApp, X and LinkedIn show this picture when someone shares a page. It uses the shop's
own look: black ground, volt yellow, the bolt mark, Space Grotesk headings and Inter text, the same
as the WhatsApp Status cards in services/social/card.py. Pictures are drawn on request; the router caches them.
"""
from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from services.social import card
from services.social.card import GROUND, MUTED, VOLT, WHITE, _body, _bolt_points, _clean_name, _heading, _lines, _on_white

WIDTH = 1200
HEIGHT = 630
MARGIN = 64
PANEL = (676, 48, WIDTH - 48, HEIGHT - 48)  # where the photos go
GAP = 14
TEXT_WIDTH = PANEL[0] - MARGIN - 44
PHOTO_LIMIT = 3


def render(kicker: str, title: str, detail: str = "", address: str = "volt254.co.ke",
           photos: list[bytes] | None = None, logo: bytes | None = None, price: str = "") -> bytes:
    image = Image.new("RGB", (WIDTH, HEIGHT), GROUND)
    pictures = [opened for opened in (_open(photo) for photo in (photos or [])) if opened][:PHOTO_LIMIT]
    _watermark(image, bool(pictures))
    draw = ImageDraw.Draw(image)
    right = PANEL[0] - 44 if pictures else WIDTH - MARGIN
    width = right - MARGIN

    _lockup(draw, MARGIN, 92)

    y = 176
    mark = _open(logo) if logo else None
    if mark is not None:
        _logo(image, mark, (MARGIN, y, MARGIN + 84, y + 84))
        y += 108
    if kicker.strip():
        card._tracked(draw, (MARGIN, y), kicker.strip().upper(), _body(22, 600), VOLT, spacing=3, width=width)
        y += 44

    y = _title(draw, title, y, width, room=(470 - y) - (64 if price or detail else 0))

    if price:
        y = _price(draw, price, y + 16)
    elif detail.strip():
        detail_lines = _lines(draw, detail.strip(), _body(28, 500), width)[:2]
        y += 14
        for line in detail_lines:
            draw.text((MARGIN, y), line, font=_body(28, 500), fill=MUTED)
            y += 38

    draw.rectangle((MARGIN, 532, MARGIN + 96, 538), fill=VOLT)
    _fit_text(draw, (MARGIN, 572), address, _body(26, 600), WHITE, width)

    if pictures:
        _gallery(image, pictures)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def fetch_all(urls: list[str], fetch, limit: int = PHOTO_LIMIT) -> list[bytes]:
    """Download up to `limit` pictures side by side, so one slow picture does not add up."""
    urls = [url for url in urls if url][:limit]
    if not urls:
        return []
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        found = list(pool.map(fetch, urls))
    return [data for data in found if data]


def _open(data: bytes | None) -> Image.Image | None:
    if not data:
        return None
    try:
        opened = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGBA")
    except Exception:
        return None
    flat = Image.new("RGB", opened.size, WHITE)
    flat.paste(opened, (0, 0), opened)
    return flat


def _watermark(canvas: Image.Image, photos: bool) -> None:
    """A large, faint bolt behind the words."""
    layer = Image.new("L", canvas.size, 0)
    left, top, size = (300, 150, 640) if photos else (700, 40, 720)
    ImageDraw.Draw(layer).polygon(_bolt_points(left, top, size), fill=14)
    canvas.paste(VOLT, (0, 0), layer)


def _lockup(draw, x: int, middle: int) -> None:
    """The bolt tile and VOLT254, the digits in volt."""
    size = 60
    top = middle - size // 2
    draw.rounded_rectangle((x, top, x + size, top + size), radius=14, fill=VOLT)
    draw.polygon(_bolt_points(x + 1, top + 1, size - 2), fill=GROUND)
    font = _heading(40)
    x += size + 18
    draw.text((x, middle), "VOLT", font=font, fill=WHITE, anchor="lm")
    draw.text((x + draw.textlength("VOLT", font=font), middle), "254", font=font, fill=VOLT, anchor="lm")


def _logo(canvas: Image.Image, mark: Image.Image, box) -> None:
    """The store's own logo on a white tile, so dark and light logos both show."""
    width, height = box[2] - box[0], box[3] - box[1]
    tile = Image.new("RGB", (width, height), WHITE)
    fitted = ImageOps.contain(mark, (width - 16, height - 16), method=Image.Resampling.LANCZOS)
    tile.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
    canvas.paste(tile, (box[0], box[1]), _rounded(width, height, 18))


def _title(draw, title: str, y: int, width: int, room: int) -> int:
    """The biggest size whose lines fit the room; three lines at most, then an ellipsis."""
    text = _clean_name(title) or "Volt254"
    for size in (76, 68, 60, 52, 46, 40):
        font = _heading(size)
        lines = _lines(draw, text, font, width)
        step = int(size * 1.12)
        if len(lines) <= 3 and len(lines) * step <= max(room, step):
            break
    if len(lines) > 3:
        lines = lines[:3]
        while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > width:
            lines[-1] = lines[-1][:-1].rstrip()
        lines[-1] += "…"
    for line in lines:
        draw.text((MARGIN, y), line, font=font, fill=WHITE)
        y += step
    return y


def _price(draw, price: str, y: int) -> int:
    font = _heading(40)
    width = int(draw.textlength(price, font=font)) + 48
    draw.rounded_rectangle((MARGIN, y, MARGIN + width, y + 64), radius=32, fill=VOLT)
    draw.text((MARGIN + width // 2, y + 32), price, font=font, fill=GROUND, anchor="mm")
    return y + 64


def _fit_text(draw, at, text: str, font, fill, width: int) -> None:
    if draw.textlength(text, font=font) > width:
        while text and draw.textlength(text + "…", font=font) > width:
            text = text[:-1]
        text = text.rstrip() + "…"
    draw.text(at, text, font=font, fill=fill, anchor="lm")


def _gallery(canvas: Image.Image, pictures: list[Image.Image]) -> None:
    left, top, right, bottom = PANEL
    width, height = right - left, bottom - top
    if len(pictures) == 1:
        boxes = [(left, top, right, bottom)]
    else:
        big = (width - GAP) * 3 // 5 if len(pictures) == 3 else (width - GAP) // 2
        if len(pictures) == 2:
            boxes = [(left, top, left + big, bottom), (left + big + GAP, top, right, bottom)]
        else:
            middle = top + (height - GAP) // 2
            boxes = [
                (left, top, left + big, bottom),
                (left + big + GAP, top, right, middle),
                (left + big + GAP, middle + GAP, right, bottom),
            ]
    for picture, box in zip(pictures, boxes):
        _photo(canvas, picture, box)


def _photo(canvas: Image.Image, picture: Image.Image, box) -> None:
    """The whole product stays in view: studio shots sit on white, other shots on a blur of themselves."""
    width, height = box[2] - box[0], box[3] - box[1]
    if _on_white(picture):
        panel = Image.new("RGB", (width, height), WHITE)
        fitted = ImageOps.contain(picture, (width - 32, height - 32), method=Image.Resampling.LANCZOS)
    else:
        panel = ImageOps.fit(picture, (width, height), method=Image.Resampling.LANCZOS)
        panel = panel.filter(ImageFilter.GaussianBlur(28)).point(lambda value: int(value * 0.55))
        fitted = ImageOps.contain(picture, (width, height), method=Image.Resampling.LANCZOS)
    panel.paste(fitted, ((width - fitted.width) // 2, (height - fitted.height) // 2))
    canvas.paste(panel, (box[0], box[1]), _rounded(width, height, 28))


def _rounded(width: int, height: int, radius: int) -> Image.Image:
    """A rounded-corner mask, drawn large and scaled down so the curve is smooth."""
    mask = Image.new("L", (width * 3, height * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width * 3 - 1, height * 3 - 1), radius=radius * 3, fill=255)
    return mask.resize((width, height), Image.Resampling.LANCZOS)
