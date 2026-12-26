"""What the day's and the season's picture share. Without matplotlib, which only the day's map needs."""

import logging
from functools import lru_cache

from django.conf import settings
from PIL import Image, ImageFont

logger = logging.getLogger(__name__)

# Image dimensions for Instagram story format
IMAGE_WIDTH = 1080
IMAGE_HEIGHT = 1920

# For names DejaVu can't write (Japanese, Chinese, Korean): Debian's fonts-wqy-microhei, one weight only
CJK_FONT = "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"


def get_font(size, bold=False):
    """
    Get a font object. Falls back to default if custom fonts not available.
    """
    try:
        return ImageFont.truetype(f"/usr/share/fonts/opentype/inter/Inter-{'Bold' if bold else 'Regular'}.otf", size)
    except OSError:
        pass
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype(f"/usr/share/fonts/truetype/dejavu/{name}", size)
    except Exception as e:
        # The default font ignores the size: the texts would be tiny
        logger.warning(f"Font {name} not loaded: {type(e).__name__}")
        return ImageFont.load_default()


@lru_cache(maxsize=4096)
def _lacks(path, char):
    """Whether the font at ``path`` draws the box for a missing letter instead of ``char``."""
    font = _probe_font(path)
    mask, box = font.getmask(char), font.getmask("\uffff")
    return mask.size == box.size and bytes(mask) == bytes(box)


@lru_cache(maxsize=4)
def _probe_font(path):
    return ImageFont.truetype(path, 20)


def one_line(name):
    """``name`` with every run of whitespace as one space: a line break in it can't be measured or drawn."""
    return " ".join((name or "").split())


def font_for(text, font):
    """``font``, or the CJK font in its size when that one has more of ``text``'s letters than ``font``."""
    path = getattr(font, "path", None)  # the default font has none
    if not isinstance(path, str) or text.isascii():
        return font
    letters = set(text)
    missing = [char for char in letters if _lacks(path, char)]
    if not missing:
        return font
    try:
        if sum(_lacks(CJK_FONT, char) for char in letters) >= len(missing):
            return font
        return ImageFont.truetype(CJK_FONT, font.size)
    except OSError as e:
        logger.warning(f"CJK font not loaded: {type(e).__name__}")
        return font


def hex_to_rgb(hex_color):
    """Convert hex color to RGB tuple."""
    hex_color = hex_color.lstrip("#")
    return tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))


def _cut_to_width(draw, text, font, max_width):
    """``text``, or its start and "…" when it is wider than ``max_width`` pixels."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    while text and draw.textlength(f"{text}…", font=font) > max_width:
        text = text[:-1]
    return f"{text.rstrip()}…"


def _draw_brand(img, draw, text, middle_y, mark_height, font_size, left=None, color="#ffffff"):
    """The mark and ``text`` side by side on the line ``middle_y``: from ``left``, else centred together."""
    mark = Image.open(settings.BASE_DIR / "static" / "brand" / "mark-dark.png").convert("RGBA")
    mark = mark.resize((round(mark.width * mark_height / mark.height), mark_height), Image.Resampling.LANCZOS)
    font = get_font(font_size, bold=True)
    gap = 20
    if left is None:
        # Where the letters end: the font's advance width adds blank space after the last one
        text_mask, (text_offset, _) = font.getmask2(text, anchor="lm")
        left = round((IMAGE_WIDTH - mark.width - gap - text_offset - text_mask.getbbox()[2]) / 2)
    img.paste(mark, (left, middle_y - mark_height // 2), mark)
    draw.text((left + mark.width + gap, middle_y), text, fill=hex_to_rgb(color), anchor="lm", font=font)
