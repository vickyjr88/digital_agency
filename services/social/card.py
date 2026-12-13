"""A 1080x1920 JPEG for a WhatsApp Status, in the Volt254 look. Drawn on request and not stored.

Black and volt yellow, the bolt mark, Space Grotesk for headings and Inter for text, the same
as the shop. The fonts sit beside this file so every machine draws the same card.
WhatsApp covers the top and bottom of a Status, so nothing important goes near either edge.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

WIDTH = 1080
HEIGHT = 1920
GROUND = (11, 13, 18)        # #0B0D12
VOLT = (230, 255, 43)        # #E6FF2B
WHITE = (255, 255, 255)
MUTED = (156, 163, 175)
MARGIN = 64
PANEL = (48, 268, WIDTH - 48, 1200)  # where the photo goes
# The bolt from web_dexter/public/volt254.svg, on its 64 x 64 canvas.
BOLT = ((36, 8), (14, 36), (29, 36), (26, 56), (49, 26), (34, 26))

FONTS = Path(__file__).with_name("fonts")
_FALLBACK = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
)


def render(wordmark: str, name: str, price: str, phone: str, photo: bytes | None = None, category: str = "") -> bytes:
    image = Image.new("RGB", (WIDTH, HEIGHT), GROUND)
    _watermark(image)
    draw = ImageDraw.Draw(image)

    _lockup(draw, wordmark or "Volt254", MARGIN, 134)
    _photo(image, photo, PANEL)
    _price_tag(draw, price or "Price on request")

    y = 1322
    if category.strip():
        _tracked(draw, (MARGIN, y), category.strip().upper(), _body(28, 600), VOLT, spacing=3, width=WIDTH - MARGIN * 2)
    y += 54
    _title(draw, name or "Volt254", y)

    # Call to order: the one solid button on the card.
    button = (MARGIN, 1602, WIDTH - MARGIN, 1710)
    draw.rounded_rectangle(button, radius=54, fill=WHITE)
    middle = (button[1] + button[3]) // 2
    draw.text((button[0] + 52, middle), "Reply to this status to order", font=_heading(42), fill=GROUND, anchor="lm")
    circle = (button[2] - 96, button[1] + 12, button[2] - 12, button[3] - 12)
    draw.ellipse(circle, fill=GROUND)
    _arrow(draw, (circle[0] + circle[2]) // 2, middle, VOLT)

    draw.rectangle((MARGIN, 1752, MARGIN + 96, 1758), fill=VOLT)
    draw.text((MARGIN, 1800), "volt254.co.ke", font=_body(34, 600), fill=WHITE, anchor="lm")
    draw.text((WIDTH - MARGIN, 1800), _spaced_phone(phone), font=_body(34, 500), fill=MUTED, anchor="rm")

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92, optimize=True, subsampling=0)
    return buffer.getvalue()


def _bolt_points(left: float, top: float, size: float) -> list[tuple[float, float]]:
    return [(left + x * size / 64, top + y * size / 64) for x, y in BOLT]


def _watermark(canvas: Image.Image) -> None:
    """A large, faint bolt behind the words."""
    layer = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(layer).polygon(_bolt_points(420, 1090, 900), fill=16)
    canvas.paste(VOLT, (0, 0), layer)


def _lockup(draw, wordmark: str, x: int, middle: int) -> None:
    """The bolt tile and the name, with the trailing digits in volt."""
    size = 104
    top = middle - size // 2
    draw.rounded_rectangle((x, top, x + size, top + size), radius=24, fill=VOLT)
    draw.polygon(_bolt_points(x + 2, top + 2, size - 4), fill=GROUND)
    match = re.match(r"^(.*?)(\d+)$", wordmark.strip().upper())
    lead, digits = match.groups() if match else (wordmark.strip().upper(), "")
    font = _heading(72)
    x += size + 28
    draw.text((x, middle), lead, font=font, fill=WHITE, anchor="lm")
    draw.text((x + draw.textlength(lead, font=font), middle), digits, font=font, fill=VOLT, anchor="lm")


def _photo(canvas: Image.Image, photo: bytes | None, box: tuple[int, int, int, int]) -> None:
    """The whole product stays in view. Studio shots sit on white; other shots sit on a blur of themselves."""
    width, height = box[2] - box[0], box[3] - box[1]
    opened = None
    if photo:
        try:
            opened = ImageOps.exif_transpose(Image.open(io.BytesIO(photo))).convert("RGBA")
        except Exception:
            opened = None
    if opened is None:
        panel = Image.new("RGB", (width, height), (23, 26, 34))
        ImageDraw.Draw(panel).polygon(_bolt_points(width / 2 - 200, height / 2 - 200, 400), fill=VOLT)
    else:
        flat = Image.new("RGB", opened.size, WHITE)
        flat.paste(opened, (0, 0), opened)
        if _on_white(flat):
            # Keep the bottom clear, so the price tag covers none of the product.
            panel = Image.new("RGB", (width, height), WHITE)
            room = height - 32 - 96
            fitted = ImageOps.contain(flat, (width - 64, room), method=Image.Resampling.LANCZOS)
            top = 32 + (room - fitted.height) // 2
        else:
            panel = ImageOps.fit(flat, (width, height), method=Image.Resampling.LANCZOS)
            panel = panel.filter(ImageFilter.GaussianBlur(36)).point(lambda value: int(value * 0.55))
            fitted = ImageOps.contain(flat, (width, height), method=Image.Resampling.LANCZOS)
            top = (height - fitted.height) // 2
        panel.paste(fitted, ((width - fitted.width) // 2, top))
    # Rounded corners, drawn large and scaled down so the curve is smooth.
    mask = Image.new("L", (width * 3, height * 3), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width * 3 - 1, height * 3 - 1), radius=44 * 3, fill=255)
    canvas.paste(panel, (box[0], box[1]), mask.resize((width, height), Image.Resampling.LANCZOS))


def _on_white(image: Image.Image) -> bool:
    """A studio shot: all four corners are white, even when the product touches the sides."""
    small = image.resize((40, 40), Image.Resampling.BILINEAR)
    return all(min(small.getpixel((x, y))) > 232 for x in (0, 1, 38, 39) for y in (0, 1, 38, 39))


def _price_tag(draw, price: str) -> None:
    """A volt tag that straddles the bottom of the photo."""
    size = 92
    while size > 48 and draw.textlength(price, font=_heading(size)) > WIDTH - MARGIN * 2 - 96:
        size -= 4
    font = _heading(size)
    width = int(draw.textlength(price, font=font)) + 96
    box = (MARGIN + 16, PANEL[3] - 68, MARGIN + 16 + width, PANEL[3] + 68)
    draw.rounded_rectangle((box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10), radius=44, fill=GROUND)
    draw.rounded_rectangle(box, radius=36, fill=VOLT)
    draw.text(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2), price, font=font, fill=GROUND, anchor="mm")


def _clean_name(name: str) -> str:
    text = re.sub(r"\s+", " ", (name or "").replace("*", " ")).strip()
    # Some imported names are slugs ("60W-Magsafe-L-Tip"): give them their spaces back.
    if " " not in text and text.count("-") >= 3:
        text = text.replace("-", " ")
    return text


def _title(draw, name: str, y: int) -> None:
    """Up to three lines that always fit: shrink first, then cut with an ellipsis."""
    text, width = _clean_name(name), WIDTH - MARGIN * 2
    for size in (68, 58, 48, 44):
        font = _heading(size)
        lines = _lines(draw, text, font, width)
        if len(lines) <= (2 if size >= 58 else 3):
            break
    if len(lines) > 3:
        lines = lines[:3]
        while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > width:
            lines[-1] = lines[-1][:-1].rstrip()
        lines[-1] += "…"
    for line in lines:
        draw.text((MARGIN, y), line, font=font, fill=WHITE)
        y += int(size * 1.18)


def _lines(draw, text: str, font, width: int) -> list[str]:
    """Wrap on spaces; a word too wide for a line on its own is broken."""
    pieces = []
    for word in text.split():
        while draw.textlength(word, font=font) > width:
            cut = len(word)
            while cut > 1 and draw.textlength(word[:cut], font=font) > width:
                cut -= 1
            hyphen = word.rfind("-", 1, cut)
            cut = hyphen + 1 if hyphen > cut // 2 else cut
            pieces.append(word[:cut])
            word = word[cut:]
        pieces.append(word)
    lines: list[str] = []
    for word in pieces:
        if lines and draw.textlength(f"{lines[-1]} {word}", font=font) <= width:
            lines[-1] = f"{lines[-1]} {word}"
        else:
            lines.append(word)
    return lines


def _tracked(draw, at, text: str, font, fill, spacing: int, width: int) -> None:
    """Letter-spaced small capitals, cut off before the right margin."""
    x, y = at
    for letter in text:
        step = draw.textlength(letter, font=font) + spacing
        if x + step > at[0] + width:
            break
        draw.text((x, y), letter, font=font, fill=fill)
        x += step


def _arrow(draw, x: int, y: int, fill) -> None:
    draw.line((x - 20, y, x + 18, y), fill=fill, width=8)
    draw.line((x + 2, y - 18, x + 20, y, x + 2, y + 18), fill=fill, width=8, joint="curve")


def _spaced_phone(phone: str) -> str:
    match = re.match(r"^\+254(\d{3})(\d{3})(\d{3})$", (phone or "").replace(" ", ""))
    return "+254 {} {} {}".format(*match.groups()) if match else (phone or "")


def _heading(size: int):
    return _font("SpaceGrotesk.ttf", size, "Bold")


def _body(size: int, weight: int):
    return _font(f"Inter-{weight}.ttf", size)


def _font(filename: str, size: int, variation: str | None = None):
    path = FONTS / filename
    for candidate in (path, *map(Path, _FALLBACK)):
        if not candidate.is_file():
            continue
        font = ImageFont.truetype(str(candidate), size=size)
        if variation and candidate == path:
            font.set_variation_by_name(variation)
        return font
    return ImageFont.load_default()
