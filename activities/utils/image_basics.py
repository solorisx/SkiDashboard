"""What the pictures of a day and of a season share: size, colours, fonts and text. Pillow alone."""

import logging
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

# Image dimensions for Instagram story format
IMAGE_WIDTH = 1080
IMAGE_HEIGHT = 1920
LEFT = 84
RIGHT = IMAGE_WIDTH - LEFT
WIDTH = RIGHT - LEFT

# The dark theme's colours of static/css/design-tokens.css
COLOR_BG = "#0f172a"
COLOR_TEXT = "#f1f5f9"
COLOR_SECONDARY = "#cbd5e1"
COLOR_MUTED = "#b6c2d2"
COLOR_NEW = "#ffd02e"
COLOR_ON_NEW = "#0f172a"
COLOR_RIDDEN = "#2dd4bf"

# (regular, bold), of the Debian packages fonts-inter and fonts-dejavu-core
FONTS = Path("/usr/share/fonts")
INTER = (f"{FONTS}/opentype/inter/Inter-Regular.otf", f"{FONTS}/opentype/inter/Inter-Bold.otf")
DEJAVU = (f"{FONTS}/truetype/dejavu/DejaVuSans.ttf", f"{FONTS}/truetype/dejavu/DejaVuSans-Bold.ttf")
# For Japanese, Chinese and Korean, which neither has: fonts-wqy-microhei, one weight only
CJK_FONT = f"{FONTS}/truetype/wqy/wqy-microhei.ttc"


@lru_cache(maxsize=16)
def _warn_not_loaded(path, error):
    """Once per process: a picture asks for a font some thirty times."""
    logger.warning(f"Font {Path(path).name} not loaded: {error}")


def get_font(size, bold=False):
    """Inter as in the app, without it DejaVu, whose letters are wider."""
    for path in (INTER[bold], DEJAVU[bold]):
        try:
            return ImageFont.truetype(path, size)
        except OSError as e:
            _warn_not_loaded(path, type(e).__name__)
    # Ignores the size: the texts would be tiny
    return ImageFont.load_default()


@lru_cache(maxsize=4096)
def _lacks(path, char):
    """Whether the font at ``path`` draws the box for a missing letter instead of ``char``."""
    font = _probe_font(path)
    mask, box = font.getmask(char), font.getmask("\uffff")
    return mask.size == box.size and bytes(mask) == bytes(box)


@lru_cache(maxsize=8)
def _probe_font(path):
    return ImageFont.truetype(path, 20)


def one_line(name):
    """``name`` with every run of whitespace as one space: a line break in it can't be measured or drawn."""
    return " ".join((name or "").split())


def font_for(text, font):
    """``font``, or DejaVu or the CJK font in its size, whichever lacks the fewest of ``text``'s letters."""
    path = getattr(font, "path", None)  # the default font has none
    if not isinstance(path, str) or text.isascii():
        return font
    letters = set(text)
    fewest = sum(_lacks(path, char) for char in letters)
    for other in (DEJAVU["Bold" in path], CJK_FONT):
        if not fewest:
            break
        try:
            lacking = sum(_lacks(other, char) for char in letters)
            if lacking < fewest:
                font, fewest = ImageFont.truetype(other, font.size), lacking
        except OSError as e:
            _warn_not_loaded(other, type(e).__name__)
    return font


def hex_to_rgb(hex_color):
    """Convert hex color to RGB tuple."""
    hex_color = hex_color.lstrip("#")
    return tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))


def cut_to_width(draw, text, font, max_width):
    """``text``, or its start and "…" when it is wider than ``max_width`` pixels."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    while text and draw.textlength(f"{text}…", font=font) > max_width:
        text = text[:-1]
    return f"{text.rstrip()}…"


def draw_brand(picture):
    """The mark and the name at the top left."""
    mark = Image.open(settings.BASE_DIR / "static" / "brand" / "mark-dark.png").convert("RGBA")
    mark = mark.resize((round(mark.width * 72 / mark.height), 72), Image.Resampling.LANCZOS)
    picture.image.paste(mark, (LEFT, 110), mark)
    picture.text(LEFT + mark.width + 20, 146, "Slopelog", get_font(42, bold=True))


def fitted_font(draw, text, size, max_width, bold=True):
    """The font of ``size``, or a smaller one in which ``text`` is at most ``max_width`` wide."""
    font = get_font(size, bold)
    width = draw.textlength(text, font=font)
    return font if width <= max_width else get_font(int(size * max_width / width), bold)


class Picture:
    """An empty picture in the app's dark blue, and texts on it."""

    def __init__(self):
        self.image = Image.new("RGB", (IMAGE_WIDTH, IMAGE_HEIGHT), color=hex_to_rgb(COLOR_BG))
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, text, font, color=COLOR_TEXT, anchor="lm"):
        self.draw.text((x, y), text, font=font, fill=hex_to_rgb(color), anchor=anchor)

    def width(self, text, font):
        return self.draw.textlength(text, font=font)

    def fitted(self, x, y, parts, size, room):
        """(text, whether bold, colour) side by side from ``x``, all in ``size`` or smaller, so that they fit ``room``."""

        def fonts(size):
            return [get_font(size, bold) for _, bold, _ in parts]

        def wide(fonts):
            return sum(self.width(text, font) for (text, _, _), font in zip(parts, fonts))

        if (width := wide(fonts(size))) > room:
            size = int(size * room / width)
        for (text, _, color), font in zip(parts, fonts(size)):
            self.text(x, y, text, font, color)
            x += self.width(text, font)

    def runs(self, right, y, runs):
        """(text, font, colour) side by side, ending at ``right``. Returns where they start."""
        x = start = right - sum(self.width(text, font) for text, font, _ in runs)
        for text, font, color in runs:
            self.text(x, y, text, font, color)
            x += self.width(text, font)
        return start
