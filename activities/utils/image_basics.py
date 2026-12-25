"""What the day's and the season's picture share. Without matplotlib, which only the day's map needs."""

import logging

from django.conf import settings
from PIL import Image, ImageFont

logger = logging.getLogger(__name__)

# Image dimensions for Instagram story format
IMAGE_WIDTH = 1080
IMAGE_HEIGHT = 1920


def get_font(size, bold=False):
    """
    Get a font object. Falls back to default if custom fonts not available.
    """
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    try:
        return ImageFont.truetype(f"/usr/share/fonts/truetype/dejavu/{name}", size)
    except Exception as e:
        # The default font ignores the size: the texts would be tiny
        logger.warning(f"Font {name} not loaded: {type(e).__name__}")
        return ImageFont.load_default()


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
