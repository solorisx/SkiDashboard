"""The picture of a ski day to share, drawn with Pillow alone: the day's page of the app as one picture.

It holds no name of the day or the user, and no time of day. The track is only there as far as the lifts and pistes reach.
"""

import io
import math
import re

from PIL import Image, ImageDraw

from core.templatetags.sl_format import num, sl_date

from .image_basics import IMAGE_WIDTH, _cut_to_width, _draw_brand, font_for, get_font, hex_to_rgb, one_line
from .season_image import COLOR_BG, COLOR_MUTED, COLOR_NEW, COLOR_ON_NEW, COLOR_RIDDEN, COLOR_SECONDARY, COLOR_TEXT
from .season_image import LEFT, RIGHT, WIDTH, _count, _fit, _Picture
from .sign_lines import LINES

COLOR_CARD = "#1e293b"
COLOR_BORDER = "#334155"
COLOR_BOX = "#a3b1c6"  # a lift still to ride: --sl-text-faint
COLOR_SIGN = "#ffffff"
COLOR_TRACK = "#94a3b8"
COLOR_FAINT_TRACK = "#475569"
SIGNS = {"green": "#15803d", "blue": "#1d4ed8", "red": "#cc1a1a", "black": "#0b1220", "other": "#475569"}

# As in web/src/lines/signs.tsx: OSM stores a grade, where it is tells the colour
EUROPE = {"novice": "green", "easy": "blue", "intermediate": "red", "advanced": "black"}
EUROPE |= {"expert": "black", "extreme": "black"}
NORTH_AMERICA = EUROPE | {"easy": "green", "intermediate": "blue"}
EAST_ASIA = EUROPE | {"easy": "green"}
EAST_ASIAN_ZONE = re.compile(r"Asia/(Tokyo|Seoul|Shanghai|Urumqi|Chongqing|Chungking|Harbin|Kashgar)$")
NORTH_AMERICAN_ZONE = re.compile(
    r"(America/(?!Argentina|Buenos_Aires|Catamarca|Cordoba|Jujuy|Mendoza|Santiago|Punta_Arenas|Coyhaique)"
    r"|US/|Canada/|Australia/|Pacific/Auckland)"
)
LIFT_SIGNS = {
    "gondola": "cabin",
    "cable_car": "cabin",
    "mixed_lift": "cabin",
    "chair_lift": "chair",
    "t-bar": "bar",
    "j-bar": "bar",
    "drag_lift": "bar",
    "platter": "platter",
    "rope_tow": "rope",
    "magic_carpet": "carpet",
}

SHARP = 3  # signs and lines are drawn this much larger, then reduced: Pillow's own have rough edges
MOST_BOXES = 60
ROWS = 4


def _colours(time_zone):
    if EAST_ASIAN_ZONE.match(time_zone):
        return EAST_ASIA
    return NORTH_AMERICA if NORTH_AMERICAN_ZONE.match(time_zone) else EUROPE


def _stroke(draw, points, width, color):
    """A line with round ends and corners."""
    draw.line(points, fill=color, width=round(width))
    r = (width - 1) / 2
    for x, y in points:  # Pillow's own corners have gaps
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)


def _sign(size, ring, fill, lines=None, number="", square=False):
    """A disc or a rounded square with a ring around it, and a drawing or a number inside."""
    big = size * SHARP
    image = Image.new("RGBA", (big, big))
    draw = ImageDraw.Draw(image)
    edge = max(3, round(size / 13)) * SHARP
    box = (0, 0, big - 1, big - 1)
    if square:
        draw.rounded_rectangle(box, radius=big * 0.26, fill=hex_to_rgb(fill), outline=hex_to_rgb(ring), width=edge)
    else:
        draw.ellipse(box, fill=hex_to_rgb(fill), outline=hex_to_rgb(ring), width=edge)
    if number:
        font = get_font(round(big * (0.5 if len(number) < 3 else 0.36)), bold=True)
        draw.text((big / 2, big / 2), number, font=font, fill=hex_to_rgb(COLOR_SIGN), anchor="mm")
    else:
        scale = big * 0.62 / 24
        start = (big - 24 * scale) / 2
        for line in LINES[lines]:
            points = [(start + x * scale, start + y * scale) for x, y in line]
            _stroke(draw, points, 2 * scale, hex_to_rgb(COLOR_SIGN))
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _lift_sign(lift, size, new):
    ring = COLOR_NEW if new else COLOR_BOX
    return _sign(size, ring, COLOR_CARD, LIFT_SIGNS.get(lift["type"], "other"), square=True)


def _piste_sign(piste, size, new, colours):
    ref = piste["ref"] or ""
    fill = SIGNS[colours.get(piste["difficulty"], "other")]
    return _sign(size, COLOR_NEW if new else COLOR_SIGN, fill, "track", ref if len(ref) <= 3 else "")


def _head(picture, day):
    """Mark and name; under them where and when."""
    _draw_brand(picture.image, picture.draw, "Slopelog", 146, 72, 42, left=LEFT, color=COLOR_TEXT)
    area = one_line(day["area"] and day["area"]["name"])
    line = " · ".join(filter(None, (sl_date(day["date"]), one_line(day["device"]))))
    y = 262
    if area:
        font = font_for(area, get_font(64, bold=True))
        picture.text(LEFT, y, _cut_to_width(picture.draw, area, font, WIDTH), font)
        y += 66
    font = get_font(36)
    picture.text(LEFT, y, _cut_to_width(picture.draw, line, font, WIDTH), font, COLOR_MUTED)
    return y + 48


def _join(counts, before=""):
    return [
        _count(counts[kind], f"{before}{word}")
        for kind, word in (("pistes", "piste"), ("lifts", "lift"))
        if counts[kind]
    ]


def _headline(picture, day, y):
    """The large line of the day's page: what was new, on yellow. Returns where the rest goes."""
    lines = _join(day["new"], "new ")
    if lines:
        size = min(_fit(picture.draw, line, 92, WIDTH - 48).size for line in lines)
        font = get_font(size, bold=True)
        for line in lines:
            box = (LEFT, y, LEFT + picture.width(line, font) + 48, y + 118)
            picture.draw.rectangle(box, fill=hex_to_rgb(COLOR_NEW))
            picture.text(LEFT + 24, y + 59, line, font, COLOR_ON_NEW)
            y += 130
        return y
    firsts = _join(day["new_in_season"])
    if firsts:
        picture.text(LEFT, y + 24, "First this season", get_font(40), COLOR_SECONDARY)
        y += 58
    lifts = len({lift["lift_id"] for run in day["runs"] for lift in run["lifts"]})
    line = ", ".join(firsts or [_count(len(day["runs"]), "run"), *([_count(lifts, "lift")] if lifts else [])])
    picture.text(LEFT, y + 52, line, _fit(picture.draw, line, 84, WIDTH))
    return y + 118


def _most(rides, key):
    """[(ride, how often, whether new)], most often first, then the new ones, then as ridden."""
    found = {}
    for ride in rides:
        entry = found.setdefault(key(ride), [ride, 0, False])
        entry[1] += 1
        entry[2] |= ride["is_new_ever"]
    return sorted(found.values(), key=lambda entry: (-entry[1], not entry[2]))


class _Map:
    """The lines of the day on ``box``, north up and in proportion."""

    def __init__(self, picture, box, lines):
        self.picture, self.box = picture, box
        left, top, right, bottom = box
        ridden = [line["coordinates"] for line in (*lines["lifts"], *lines["pistes"])] or lines["track"]
        points = [point for line in ridden for point in line]
        west, east = min(p[0] for p in points), max(p[0] for p in points)
        south, north = min(p[1] for p in points), max(p[1] for p in points)
        self.stretch = math.cos(math.radians((south + north) / 2))
        room = 44
        wide, high = max((east - west) * self.stretch, 1e-4), max(north - south, 1e-4)
        self.scale = min((right - left - 2 * room) / wide, (bottom - top - 2 * room) / high)
        self.middle = (west + east) / 2, (south + north) / 2
        self.canvas = Image.new("RGB", ((right - left) * 2, (bottom - top) * 2), hex_to_rgb(COLOR_BG))
        self.draw = ImageDraw.Draw(self.canvas)

    def at(self, point):
        x = (point[0] - self.middle[0]) * self.stretch * self.scale + (self.box[2] - self.box[0]) / 2
        y = (self.middle[1] - point[1]) * self.scale + (self.box[3] - self.box[1]) / 2
        return x, y

    def lines(self, lines, width, color):
        for coordinates in lines:
            if len(coordinates) > 1:
                _stroke(self.draw, [(x * 2, y * 2) for x, y in map(self.at, coordinates)], width * 2, hex_to_rgb(color))

    def paste(self):
        left, top, right, bottom = self.box
        self.picture.image.paste(
            self.canvas.resize((right - left, bottom - top), Image.Resampling.LANCZOS), (left, top)
        )


def _along(line, share):
    steps = [math.dist(a[:2], b[:2]) for a, b in zip(line, line[1:])]
    left = share * sum(steps)
    for a, b, step in zip(line, line[1:], steps):
        if left <= step and step:
            return a[0] + (b[0] - a[0]) * left / step, a[1] + (b[1] - a[1]) * left / step
        left -= step
    return line[-1][:2]


def _map(picture, day, lines, box, colours):
    if not (lines["lifts"] or lines["pistes"] or lines["track"]):
        return
    drawn = _Map(picture, box, lines)
    lifts = {lift["lift_id"]: lift for run in day["runs"] for lift in run["lifts"] if lift["is_new_ever"]}
    pistes = {
        pk: piste for run in day["runs"] for piste in run["pistes"] if piste["is_new_ever"] for pk in piste["piste_ids"]
    }
    new = [line for line in lines["lifts"] if line["id"] in lifts] + [
        line for line in lines["pistes"] if line["id"] in pistes
    ]
    bare = not (lines["lifts"] or lines["pistes"])
    drawn.lines(lines["track"], 8 if bare else 2.5, COLOR_TRACK if bare else COLOR_FAINT_TRACK)
    drawn.lines([line["coordinates"] for line in new], 30, COLOR_NEW)
    drawn.lines([line["coordinates"] for line in lines["lifts"]], 13, COLOR_BG)
    drawn.lines([line["coordinates"] for line in lines["lifts"]], 5, COLOR_SECONDARY)
    drawn.lines([line["coordinates"] for line in lines["pistes"]], 14, COLOR_SIGN)
    for line in lines["pistes"]:
        drawn.lines([line["coordinates"]], 8, SIGNS[colours.get(line["difficulty"], "other")])
    drawn.paste()
    # A sign on each new line, where the signs before it leave the most room
    taken, signed = [], set()
    for line in new:
        ride = lifts.get(line["id"]) if line in lines["lifts"] else pistes.get(line["id"])
        if id(ride) in signed or len(line["coordinates"]) < 2:
            continue
        signed.add(id(ride))
        spots = [drawn.at(_along(line["coordinates"], share)) for share in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8)]
        spot = max(spots, key=lambda at: min([70, *(math.dist(at, other) for other in taken)]))
        taken.append(spot)
        sign = _lift_sign(ride, 50, True) if "lift_id" in ride else _piste_sign(ride, 50, True, colours)
        picture.image.paste(sign, (round(box[0] + spot[0] - 25), round(box[1] + spot[1] - 25)), sign)


def _km(metres):
    return f"{num(metres / 1000, 1)} km" if metres and round(metres / 100) else ""


def _figures(picture, day, y):
    """The descent large, the others beside it. Unknown or zero is left out."""
    draw = picture.draw
    descent = round(day["descent"] or 0)
    rest = [
        ("Distance", _km(day["distance"])),
        ("Longest run", _km(day["longest_run"])),
        ("Lift rides", num(day["lift_rides"]) if day["lift_rides"] else ""),
        ("Ski day this season", num(day["season_day"])),
    ]
    rest = [row for row in rest if row[1]]
    draw.line((LEFT, y, RIGHT, y), fill=hex_to_rgb(COLOR_BORDER), width=2)
    draw.line((LEFT, y + 232, RIGHT, y + 232), fill=hex_to_rgb(COLOR_BORDER), width=2)
    left = LEFT
    if descent:
        font = get_font(104, bold=True)
        picture.text(LEFT - 4, y + 96, num(descent), font)
        picture.text(LEFT, y + 178, "metres down", get_font(36), COLOR_MUTED)
        left = LEFT + max(picture.width(num(descent), font), picture.width("metres down", get_font(36))) + 44
        draw.line((left, y + 36, left, y + 196), fill=hex_to_rgb(COLOR_BORDER), width=2)
        left += 44
    for index, (label, value) in enumerate(rest):
        middle = y + 116 + (index - (len(rest) - 1) / 2) * 49
        picture.text(left, middle, label, get_font(33), COLOR_MUTED)
        picture.text(RIGHT, middle, value, get_font(33, bold=True), anchor="rm")
    return y + 232


def _boxes(picture, day, y):
    """One box per lift of the area: ridden, new on this day, still to ride."""
    lifts = day["area_lifts"]
    if not lifts:
        return y
    ridden, total, new = lifts["ridden"], lifts["total"], lifts["new"]
    bold, plain = get_font(36, bold=True), get_font(36)
    text = f"{num(ridden)} of {_count(total, 'lift')}"
    picture.text(LEFT, y + 22, text, bold)
    picture.text(LEFT + picture.width(text, bold), y + 22, " ridden so far", plain, COLOR_SECONDARY)
    top, bottom = y + 56, y + 96
    if total > MOST_BOXES:
        x = LEFT
        for count, color in ((ridden - new, COLOR_RIDDEN), (new, COLOR_NEW)):
            end = x + WIDTH * count / total
            if count:
                picture.draw.rectangle((x, top, end, bottom), fill=hex_to_rgb(color))
            x = end
        picture.draw.rectangle((LEFT, top, RIGHT, bottom), outline=hex_to_rgb(COLOR_BOX), width=2)
        return bottom
    gap = 8 if total <= 30 else 4
    step = (WIDTH + gap) / total
    for index in range(total):
        box = (round(LEFT + index * step), top, round(LEFT + (index + 1) * step) - gap, bottom)
        if index < ridden:
            picture.draw.rounded_rectangle(box, 5, fill=hex_to_rgb(COLOR_RIDDEN if index < ridden - new else COLOR_NEW))
        else:
            picture.draw.rounded_rectangle(box, 5, outline=hex_to_rgb(COLOR_BOX), width=2)
    return bottom


def _name(ride):
    if "lift_id" in ride:
        return one_line(ride["name"]) or "Unnamed lift"
    return one_line(ride["name"]) or (f"Piste {one_line(ride['ref'])}" if ride["ref"] else "Unnamed piste")


def _lists(picture, day, y, colours, rows):
    """The lifts and pistes ridden most, side by side."""
    lifts = _most([lift for run in day["runs"] for lift in run["lifts"]], lambda lift: lift["lift_id"])
    pistes = [piste for run in day["runs"] for piste in run["pistes"] if piste["listed"]]
    pistes = _most(
        pistes,
        lambda piste: (piste["name"], piste["ref"]) if piste["name"] or piste["ref"] else tuple(piste["piste_ids"]),
    )
    font, bold = get_font(33), get_font(33, bold=True)
    columns = [found for found in (lifts, pistes) if found]
    # The names of pistes are the longer ones
    places = [(LEFT, 390), (LEFT + 438, WIDTH - 438)] if len(columns) == 2 else [(LEFT, WIDTH)]
    for (left, width), found in zip(places, columns):
        for index, (ride, count, new) in enumerate(found[:rows]):
            middle = round(y + 26 + index * 62)
            sign = _lift_sign(ride, 46, new) if "lift_id" in ride else _piste_sign(ride, 46, new, colours)
            picture.image.paste(sign, (round(left), middle - 23), sign)
            times = f"{count}×" if count > 1 else ""
            end = left + width - (picture.width(times, bold) + 16 if times else 0)
            name = _name(ride)
            chosen = font_for(name, font)
            picture.text(left + 62, middle, _cut_to_width(picture.draw, name, chosen, end - left - 62), chosen)
            picture.text(left + width, middle, times, bold, COLOR_SECONDARY, anchor="rm")
    return y + 62 * min(rows, max(map(len, columns), default=0))


def day_image(day, lines):
    """The picture as a PIL image. ``day`` and ``lines`` are the answers of ``GET /days/{id}`` and its map."""
    picture = _Picture()
    colours = _colours(day["time_zone"])
    top = _headline(picture, day, _head(picture, day))
    # From the foot up: the map gets what is left
    rides = [ride for run in day["runs"] for ride in (*run["lifts"], *run["pistes"])]
    y = 1770
    if rides:
        kinds = {
            ("l", r["lift_id"]) if "lift_id" in r else ("p", r["name"], r["ref"])
            for r in rides
            if r.get("listed", True)
        }
        rows = min(ROWS, max(sum(k[0] == kind for k in kinds) for kind in "lp"))
        y -= 62 * rows
        _lists(picture, day, y, colours, rows)
        y -= 34
    if day["area_lifts"]:
        y -= 96
        _boxes(picture, day, y)
        y -= 34
    y -= 232
    _figures(picture, day, y)
    _map(picture, day, lines, (0, top + 8, IMAGE_WIDTH, y - 16), colours)
    picture.text(LEFT, 1840, "Map data © OpenStreetMap", get_font(26), COLOR_MUTED)
    picture.text(RIGHT, 1840, "slopelog.com", get_font(36, bold=True), anchor="rm")
    return picture.image
