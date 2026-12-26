"""The picture of a season to share, drawn with Pillow alone: one canvas, nothing kept between requests.

It holds no map, track, date of a day, record or name of the user, and money only when it is given.
"""

import io

from core.templatetags.sl_format import num

from .image_basics import (
    COLOR_MUTED,
    COLOR_NEW,
    COLOR_ON_NEW,
    COLOR_RIDDEN,
    COLOR_SECONDARY,
    LEFT,
    RIGHT,
    WIDTH,
    Picture,
    count_of,
    cut_to_width,
    draw_brand,
    fitted_font,
    font_for,
    get_font,
    hex_to_rgb,
    one_line,
)

COLOR_EMPTY = "#334155"  # the part of a bar that is left
COLOR_BOX = "#475569"

GARMIN_SENTENCE = "Derived in part from Garmin device-sourced data."
AREAS_SHOWN = 5


def money(value):
    """ "CHF 41.09" or "CHF 1 206", as the app writes an amount of {amount, currency}."""
    amount = value["amount"]
    return f"{value['currency']}\u00a0{num(amount, 0 if amount == int(amount) else 2)}"


def _head(picture, label, so_far):
    draw_brand(picture)
    season = f"Season {label[:4]}/{label[-2:]}"
    font = get_font(58, bold=True)
    picture.text(LEFT, 272, season, font, COLOR_SECONDARY)
    if so_far:
        picture.text(LEFT + picture.width(season, font) + 24, 272, "so far", get_font(44), COLOR_MUTED)


def _headline(picture, recap):
    """What was new, on yellow; without anything new the ski days are the large line. Returns where the rest goes."""
    new = recap["new"]
    lines = [count_of(new[kind], f"new {word}") for kind, word in (("pistes", "piste"), ("lifts", "lift")) if new[kind]]
    days = count_of(recap["days"], "ski day")
    areas = len(recap["areas"])
    rest = f"in {count_of(areas, 'area')}" if areas else ""
    y = 331
    for line in lines:
        font = fitted_font(picture.draw, line, 104, WIDTH - 52)
        box = (LEFT, y, LEFT + picture.width(line, font) + 52, y + 136)
        picture.draw.rectangle(box, fill=hex_to_rgb(COLOR_NEW))
        picture.text(LEFT + 26, y + 68, line, font, COLOR_ON_NEW)
        y += 152
    if not lines:
        picture.text(LEFT, y + 68, days, fitted_font(picture.draw, days, 104, WIDTH))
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
        runs = [(count_of(area["days"], "day"), figures, COLOR_SECONDARY)]
        if new:
            runs += [(" · ", figures, COLOR_SECONDARY), (f"{num(new)} new", strong, COLOR_NEW)]
        start = picture.runs(RIGHT, y, runs)
        name = one_line(area["name"])
        font = font_for(name, name_font)
        picture.text(LEFT, y, cut_to_width(picture.draw, name, font, start - LEFT - 32), font)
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
    picture = Picture()
    _head(picture, label, so_far)
    _areas(picture, recap["areas"], _headline(picture, recap))

    if cost and cost["per_day"]:
        amount = money(cost["per_day"])
        line = f"{'At least ' if cost['from_lowest'] else ''}{amount} a ski day"
        box = (LEFT, 1636, RIGHT, 1750)
        picture.draw.rounded_rectangle(box, radius=28, outline=hex_to_rgb(COLOR_BOX), width=3)
        picture.text(LEFT + 39, 1693, line, fitted_font(picture.draw, line, 52, WIDTH - 78))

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
