"""The picture of a season to share, drawn with Pillow alone: one canvas, nothing kept between requests.

It holds no map, track, date of a day, record or name of the user, and money only when it is given.
"""

import io

from PIL import Image, ImageDraw

from core.templatetags.sl_format import num

from .image_basics import (
    IMAGE_HEIGHT,
    IMAGE_WIDTH,
    _cut_to_width,
    _draw_brand,
    font_for,
    get_font,
    hex_to_rgb,
    one_line,
)

# The dark theme's colours of static/css/design-tokens.css
COLOR_BG = "#0f172a"
COLOR_TEXT = "#f1f5f9"
COLOR_SECONDARY = "#cbd5e1"
COLOR_MUTED = "#b6c2d2"
COLOR_NEW = "#ffd02e"
COLOR_ON_NEW = "#0f172a"
COLOR_EMPTY = "#334155"  # the part of a bar that is left
COLOR_BOX = "#475569"
COLOR_RIDDEN = COLOR_TEXT  # the bars of the areas: the one place for the colour of "ridden"

GARMIN_SENTENCE = "Derived in part from Garmin device-sourced data."
AREAS_SHOWN = 5
LEFT = 84
RIGHT = IMAGE_WIDTH - LEFT
WIDTH = RIGHT - LEFT


def _count(number, word):
    return f"{num(number)} {word}{'' if number == 1 else 's'}"


def money(value):
    """ "CHF 41.09" or "CHF 1 206", as the app writes an amount of {amount, currency}."""
    amount = value["amount"]
    return f"{value['currency']}\u00a0{num(amount, 0 if amount == int(amount) else 2)}"


def _fit(draw, text, size, max_width, bold=True):
    """The font of ``size``, or a smaller one in which ``text`` is at most ``max_width`` wide."""
    font = get_font(size, bold)
    width = draw.textlength(text, font=font)
    return font if width <= max_width else get_font(int(size * max_width / width), bold)


class _Picture:
    def __init__(self):
        self.image = Image.new("RGB", (IMAGE_WIDTH, IMAGE_HEIGHT), color=hex_to_rgb(COLOR_BG))
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, text, font, color=COLOR_TEXT, anchor="lm"):
        self.draw.text((x, y), text, font=font, fill=hex_to_rgb(color), anchor=anchor)

    def width(self, text, font):
        return self.draw.textlength(text, font=font)

    def runs(self, right, y, runs):
        """(text, font, colour) side by side, ending at ``right``. Returns where they start."""
        x = start = right - sum(self.width(text, font) for text, font, _ in runs)
        for text, font, color in runs:
            self.text(x, y, text, font, color)
            x += self.width(text, font)
        return start


def _head(picture, label, so_far):
    _draw_brand(picture.image, picture.draw, "Slopelog", 146, 72, 42, left=LEFT, color=COLOR_TEXT)
    season = f"Season {label[:4]}/{label[-2:]}"
    font = get_font(58, bold=True)
    picture.text(LEFT, 272, season, font, COLOR_SECONDARY)
    if so_far:
        picture.text(LEFT + picture.width(season, font) + 24, 272, "so far", get_font(44), COLOR_MUTED)


def _headline(picture, recap):
    """What was new, on yellow; without anything new the ski days are the large line. Returns where the rest goes."""
    new = recap["new"]
    lines = [_count(new[kind], f"new {word}") for kind, word in (("pistes", "piste"), ("lifts", "lift")) if new[kind]]
    days = _count(recap["days"], "ski day")
    areas = len(recap["areas"])
    rest = f"in {_count(areas, 'area')}" if areas else ""
    y = 331
    for line in lines:
        font = _fit(picture.draw, line, 104, WIDTH - 52)
        box = (LEFT, y, LEFT + picture.width(line, font) + 52, y + 136)
        picture.draw.rectangle(box, fill=hex_to_rgb(COLOR_NEW))
        picture.text(LEFT + 26, y + 68, line, font, COLOR_ON_NEW)
        y += 152
    if not lines:
        picture.text(LEFT, y + 68, days, _fit(picture.draw, days, 104, WIDTH))
        if rest:
            picture.text(LEFT, y + 186, rest, get_font(52))
        return y + (300 if rest else 186)
    bold, plain = get_font(52, bold=True), get_font(52)
    picture.text(LEFT, y + 57, days, bold)
    if rest:
        picture.text(LEFT + picture.width(days, bold), y + 57, f" {rest}", plain)
    return y + 171


def _areas(picture, areas, y):
    """Up to five areas with their days, what was new there and a bar by days; ``y``: the middle of the first name."""
    if not areas:
        return
    name_font, figures, strong = get_font(42, bold=True), get_font(34), get_font(34, bold=True)
    most = max(area["days"] for area in areas)
    for area in areas[:AREAS_SHOWN]:
        new = area["new"]["lifts"] + area["new"]["pistes"]
        runs = [(_count(area["days"], "day"), figures, COLOR_SECONDARY)]
        if new:
            runs += [(" · ", figures, COLOR_SECONDARY), (f"{num(new)} new", strong, COLOR_NEW)]
        start = picture.runs(RIGHT, y, runs)
        name = one_line(area["name"])
        font = font_for(name, name_font)
        picture.text(LEFT, y, _cut_to_width(picture.draw, name, font, start - LEFT - 32), font)
        for color, share in ((COLOR_EMPTY, 1), (COLOR_RIDDEN, area["days"] / most)):
            box = (LEFT, y + 42, LEFT + max(18, round(WIDTH * share)), y + 60)
            picture.draw.rounded_rectangle(box, radius=9, fill=hex_to_rgb(color))
        y += 139
    if len(areas) > AREAS_SHOWN:
        picture.text(LEFT, y - 22, f"+ {num(len(areas) - AREAS_SHOWN)} more", get_font(36), COLOR_MUTED)


def season_image(label, recap, *, so_far, from_garmin, cost=None):
    """The picture as a PIL image.

    ``recap`` and ``cost`` are the answers of ``api.recap``; without ``cost``, or without a figure per day in it,
    there is no money on the picture.
    """
    picture = _Picture()
    _head(picture, label, so_far)
    _areas(picture, recap["areas"], _headline(picture, recap))

    if cost and cost["per_day"]:
        amount = money(cost["per_day"])
        line = f"{'At least ' if cost['from_lowest'] else ''}{amount} a ski day"
        box = (LEFT, 1636, RIGHT, 1750)
        picture.draw.rounded_rectangle(box, radius=28, outline=hex_to_rgb(COLOR_BOX), width=3)
        picture.text(LEFT + 39, 1693, line, _fit(picture.draw, line, 52, WIDTH - 78))

    if round(recap["descent"]):
        picture.text(LEFT, 1810, f"{num(recap['descent'])} m down", get_font(34), COLOR_MUTED)
    picture.text(RIGHT, 1810, "slopelog.com", get_font(34, bold=True), anchor="rm")
    if from_garmin:
        picture.text(LEFT, 1862, GARMIN_SENTENCE, get_font(28), COLOR_MUTED)
    return picture.image


def season_image_bytes(label, recap, *, so_far, from_garmin, cost=None):
    """The picture as a PNG in a BytesIO."""
    buffer = io.BytesIO()
    season_image(label, recap, so_far=so_far, from_garmin=from_garmin, cost=cost).save(
        buffer, format="PNG", optimize=True
    )
    buffer.seek(0)
    return buffer
