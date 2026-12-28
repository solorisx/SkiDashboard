"""The picture of a ski day to share, drawn with Pillow alone: the day's page of the app as one picture.

It holds no name of the day or the user, and no time of day. The track is only there as far as the lifts and pistes reach.
Its words are in the active language.
"""

import html
import io
import math
import re
from itertools import pairwise

from django.utils.html import strip_tags
from django.utils.translation import gettext, ngettext
from PIL import Image, ImageDraw

from core.map_tiles import get_map_tile_config
from core.templatetags.sl_format import num, sl_date

from .counts import count_text, count_texts
from .image_basics import (
    COLOR_BG,
    COLOR_MUTED,
    COLOR_NEW,
    COLOR_ON_NEW,
    COLOR_RIDDEN,
    COLOR_SECONDARY,
    COLOR_TEXT,
    IMAGE_WIDTH,
    LEFT,
    RIGHT,
    WIDTH,
    Picture,
    cut_to_width,
    draw_brand,
    fitted_font,
    font_for,
    get_font,
    hex_to_rgb,
    one_line,
)
from .sign_lines import LINES

COLOR_CARD = "#1e293b"
COLOR_BORDER = "#334155"
COLOR_LEFT = "#a3b1c6"  # a lift still to ride
COLOR_RIDDEN_BEFORE = "#0f766e"  # a lift ridden before, but not on this day
COLOR_SIGN = "#ffffff"
COLOR_TRACK = "#94a3b8"
COLOR_FAINT_TRACK = "#475569"
# The track on the base map: light, with a dark edge, so that it is no road
COLOR_MAP_TRACK = "#e2e8f0"
MAP_TRACK_WIDTH = 3
MAP_TRACK_ALONE_WIDTH = 8  # without a lift or piste
MAP_TRACK_EDGE = 2  # on each side
SIGNS = {"green": "#15803d", "blue": "#1d4ed8", "red": "#cc1a1a", "black": "#0b1220", "other": "#475569"}

# As in web/src/lines/signs.tsx: OSM stores a grade, and where it is tells the colour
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

SHARP = 3  # signs are drawn this much larger, then reduced: Pillow's own lines have rough edges
SMALLEST_NUMBER = 0.3  # of the disc; one that needs to be smaller is not readable, and the ski track stands in
MAP_SHARP = 2
MOST_BOXES = 60  # of more lifts there is one bar
ROWS = 4
ROW_HEIGHT = 62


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


def _number_font(draw, number, big, room):
    """The bold font for a number in a disc ``big`` wide, so that its corners stay in ``room``; None if too small."""
    font = font_for(number, get_font(round(big * (0.5 if len(number) < 3 else 0.36)), bold=True))
    left, top, right, bottom = draw.textbbox((0, 0), number, font=font, anchor="mm")
    needed = math.hypot(right - left, bottom - top)
    if needed > room:
        font = font.font_variant(size=int(font.size * room / needed))
    return font if font.size >= big * SMALLEST_NUMBER else None


def _sign(size, ring, fill, *, drawing, number="", square=False):
    """A disc or a rounded square with a ring around it, and a number or a drawing of ``LINES`` inside."""
    big = size * SHARP
    image = Image.new("RGBA", (big, big))
    draw = ImageDraw.Draw(image)
    edge = max(3, round(size / 13)) * SHARP
    box = (0, 0, big - 1, big - 1)
    radius = big * (0.26 if square else 0.5)
    draw.rounded_rectangle(box, radius=radius, fill=hex_to_rgb(fill), outline=hex_to_rgb(ring), width=edge)
    font = _number_font(draw, number, big, big - 2 * edge) if number else None
    if font:
        draw.text((big / 2, big / 2), number, font=font, fill=hex_to_rgb(COLOR_SIGN), anchor="mm")
    else:
        scale = big * 0.62 / 24
        start = big * 0.19
        for line in LINES[drawing]:
            points = [(start + x * scale, start + y * scale) for x, y in line]
            _stroke(draw, points, 2 * scale, hex_to_rgb(COLOR_SIGN))
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _ride_sign(ride, size, new, colours):
    if "lift_id" in ride:
        drawing = LIFT_SIGNS.get(ride["type"], "other")
        return _sign(size, COLOR_NEW if new else COLOR_LEFT, COLOR_CARD, drawing=drawing, square=True)
    ref = one_line(ride["ref"])
    fill = SIGNS[colours.get(ride["difficulty"], "other")]
    return _sign(size, COLOR_NEW if new else COLOR_SIGN, fill, drawing="track", number=ref if len(ref) <= 3 else "")


def _head(picture, day):
    """Mark and name; under them where and when."""
    draw_brand(picture)
    area = one_line(day["area"] and day["area"]["name"])
    line = " · ".join(filter(None, (sl_date(day["date"]), one_line(day["device"]))))
    y = 262
    if area:
        font = font_for(area, get_font(64, bold=True))
        picture.text(LEFT, y, cut_to_width(picture.draw, area, font, WIDTH), font)
        y += 66
    font = font_for(line, get_font(36))
    picture.text(LEFT, y, cut_to_width(picture.draw, line, font, WIDTH), font, COLOR_MUTED)
    return y + 48


def _headline(picture, day, y):
    """The large line of the day's page: what was new, on yellow. Returns where the rest goes."""
    if not day["processed"]:
        line = gettext("This day is still being analysed")
        picture.text(LEFT, y + 52, line, fitted_font(picture.draw, line, 84, WIDTH))
        return y + 118
    if not day["runs"]:
        return y
    lines = count_texts(day["new"], new=True)
    if lines:
        size = min(fitted_font(picture.draw, line, 92, WIDTH - 48).size for line in lines)
        font = get_font(size, bold=True)
        for line in lines:
            box = (LEFT, y, LEFT + picture.width(line, font) + 48, y + 118)
            picture.draw.rectangle(box, fill=hex_to_rgb(COLOR_NEW))
            picture.text(LEFT + 24, y + 59, line, font, COLOR_ON_NEW)
            y += 130
        return y
    parts = count_texts(day["new_in_season"])
    if parts:
        picture.fitted(LEFT, y + 24, [(gettext("First this season"), False, COLOR_SECONDARY)], 40, WIDTH)
        y += 58
    else:
        parts = [count_text("runs", len(day["runs"]))]
        lifts = {lift["lift_id"] for run in day["runs"] for lift in run["lifts"]}
        if lifts:
            parts.append(count_text("lifts", len(lifts)))
    line = ", ".join(parts)
    picture.text(LEFT, y + 52, line, fitted_font(picture.draw, line, 84, WIDTH))
    return y + 118


def _most(rides, key):
    """[(ride, how often, whether new)], most often first, then the new ones, then as ridden."""
    found = {}
    for ride in rides:
        first, count, new = found.get(key(ride), (ride, 0, False))
        found[key(ride)] = (first, count + 1, new or ride["is_new_ever"])
    return sorted(found.values(), key=lambda entry: (-entry[1], not entry[2]))


def _piste_key(piste):
    """What makes two rides one row: another way of the same piste has other ids, but the same name and number."""
    if piste["name"] or piste["ref"]:
        return piste["name"], piste["ref"]
    return tuple(piste["piste_ids"])


def _columns(runs):
    """The lifts and the pistes ridden most, each only if there is one."""
    lifts = [lift for run in runs for lift in run["lifts"]]
    pistes = [piste for run in runs for piste in run["pistes"] if piste["listed"]]
    columns = _most(lifts, lambda lift: lift["lift_id"]), _most(pistes, _piste_key)
    return [column[:ROWS] for column in columns if column]


class _Map:
    """A canvas for ``box`` of the picture, framed by ``lines``: north up and in proportion."""

    ROOM = 44  # around the lines, for the signs

    def __init__(self, box, lines):
        self.left, self.top, right, bottom = box
        self.size = right - self.left, bottom - self.top
        points = [point for line in lines for point in line]
        self.lon = points[0][0]
        lons, lats = [self._near(x) for x, _ in points], [y for _, y in points]
        self.middle = (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2
        self.stretch = math.cos(math.radians(self.middle[1]))
        # Not less than some ten metres
        wide = max((max(lons) - min(lons)) * self.stretch, 1e-4)
        high = max(max(lats) - min(lats), 1e-4)
        self.scale = min((self.size[0] - 2 * self.ROOM) / wide, (self.size[1] - 2 * self.ROOM) / high)
        self.canvas = Image.new("RGB", [side * MAP_SHARP for side in self.size], hex_to_rgb(COLOR_BG))
        self.draw = ImageDraw.Draw(self.canvas)

    def underlay(self, background):
        """Put the base map under the lines. Returns whether there is one."""
        across = self.size[0] / 2 / self.scale / self.stretch
        up = self.size[1] / 2 / self.scale
        lon, lat = self.middle
        image = background((lon - across, lat + up, lon + across, lat - up), self.size)
        if image:
            self.canvas.paste(image.resize(self.canvas.size, Image.Resampling.LANCZOS))
        return image is not None

    def _near(self, lon):
        """The longitude on the side of 180° on which the first point is."""
        return self.lon + (lon - self.lon + 180) % 360 - 180

    def at(self, point):
        """Where a point is on the box, in pixels."""
        x = (self._near(point[0]) - self.middle[0]) * self.stretch * self.scale + self.size[0] / 2
        y = (self.middle[1] - point[1]) * self.scale + self.size[1] / 2
        return x, y

    def _inside(self, a, b):
        """Whether a step can be seen: the track goes on outside the frame."""
        return all(
            min(a[axis], b[axis]) < self.size[axis] + self.ROOM and max(a[axis], b[axis]) > -self.ROOM
            for axis in (0, 1)
        )

    def line(self, coordinates, width, color):
        part = []
        for a, b in pairwise(map(self.at, coordinates)):
            if self._inside(a, b):
                part = part or [a]
                part.append(b)
            elif part:
                self._draw(part, width, color)
                part = []
        if part:
            self._draw(part, width, color)

    def _draw(self, points, width, color):
        points = [(x * MAP_SHARP, y * MAP_SHARP) for x, y in points]
        _stroke(self.draw, points, width * MAP_SHARP, hex_to_rgb(color))

    def paste(self, image):
        image.paste(self.canvas.resize(self.size, Image.Resampling.LANCZOS), (self.left, self.top))


def _along(line, share):
    """The point at a share of the line's length, in degrees: exact enough for a sign."""
    steps = [(a, b, math.dist(a, b)) for a, b in pairwise(line)]
    left = share * sum(length for *_, length in steps)
    for a, b, length in steps:
        if length and left <= length:
            return a[0] + (b[0] - a[0]) * left / length, a[1] + (b[1] - a[1]) * left / length
        left -= length
    return line[-1]


def _map(picture, day, lines, box, colours, background=None):
    """The lines of the day. Without a lift or piste the track is all there is to see.

    Returns whether the base map is behind them.
    """
    lifts, pistes = ([line for line in lines[kind] if len(line["coordinates"]) > 1] for kind in ("lifts", "pistes"))
    track = [part for part in lines["track"] if len(part) > 1]
    ridden = [line["coordinates"] for line in (*lifts, *pistes)]
    if not (ridden or track):
        return False
    new_lifts = {lift["lift_id"]: lift for run in day["runs"] for lift in run["lifts"] if lift["is_new_ever"]}
    new_pistes = {}
    for piste in (piste for run in day["runs"] for piste in run["pistes"] if piste["is_new_ever"]):
        new_pistes |= dict.fromkeys(piste["piste_ids"], piste)
    new = [
        (rides[line["id"]], line["coordinates"])
        for rides, kind in ((new_lifts, lifts), (new_pistes, pistes))
        for line in kind
        if line["id"] in rides
    ]

    drawn = _Map(box, ridden or track)
    on_map = background is not None and drawn.underlay(background)
    if on_map:
        width = MAP_TRACK_WIDTH if ridden else MAP_TRACK_ALONE_WIDTH
        looks = [(width + 2 * MAP_TRACK_EDGE, COLOR_BG), (width, COLOR_MAP_TRACK)]
    else:
        looks = [(2.5, COLOR_FAINT_TRACK) if ridden else (8, COLOR_TRACK)]
    for look in looks:  # all edges first, so that none is across a line
        for part in track:
            drawn.line(part, *look)
    for _, coordinates in new:
        drawn.line(coordinates, 30, COLOR_NEW)
    for width, color in ((13, COLOR_BG), (5, COLOR_SECONDARY)):
        for lift in lifts:
            drawn.line(lift["coordinates"], width, color)
    for piste in pistes:
        drawn.line(piste["coordinates"], 14, COLOR_SIGN)
    for piste in pistes:
        drawn.line(piste["coordinates"], 8, SIGNS[colours.get(piste["difficulty"], "other")])
    drawn.paste(picture.image)
    _map_signs(picture, drawn, new, colours)
    return on_map


def _map_signs(picture, drawn, new, colours):
    """A sign on each new line, where the signs before it leave the most room; none where they leave too little.

    A piste of several ways has one.
    """
    size = 50
    signed, taken = [], []
    for ride, coordinates in new:
        if any(ride is other for other in signed):
            continue
        spots = [drawn.at(_along(coordinates, share)) for share in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8)]
        spot = max(spots, key=lambda at: min([70, *(math.dist(at, other) for other in taken)]))
        if any(math.dist(spot, other) < size for other in taken):
            continue
        signed.append(ride)
        taken.append(spot)
        sign = _ride_sign(ride, size, True, colours)
        corner = round(drawn.left + spot[0] - size / 2), round(drawn.top + spot[1] - size / 2)
        picture.image.paste(sign, corner, sign)


def _km(metres):
    """Kilometres with one decimal, "" when that is zero."""
    kilometres = num((metres or 0) / 1000, 1)
    return f"{kilometres} km" if kilometres.strip("0.,") else ""


def _figures(picture, day, y):
    """The descent large, the others beside it. Unknown or zero is left out."""
    draw = picture.draw
    descent = num(day["descent"] or 0)
    rest = [
        (gettext("Distance skied"), _km(day["distance"])),
        (gettext("Longest run"), _km(day["longest_run"])),
        (gettext("Lift rides"), num(day["lift_rides"]) if day["lift_rides"] else ""),
        (gettext("Day of the season"), num(day["season_day"])),
    ]
    rest = [row for row in rest if row[1]]
    draw.line((LEFT, y, RIGHT, y), fill=hex_to_rgb(COLOR_BORDER), width=2)
    draw.line((LEFT, y + 232, RIGHT, y + 232), fill=hex_to_rgb(COLOR_BORDER), width=2)
    left = LEFT
    if descent != "0":
        font = fitted_font(draw, descent, 104, 400)
        picture.text(LEFT - 4, y + 96, descent, font)
        label = gettext("metres down")
        label_font = fitted_font(draw, label, 36, 400, bold=False)
        picture.text(LEFT, y + 178, label, label_font, COLOR_MUTED)
        left = LEFT + max(picture.width(descent, font), picture.width(label, label_font)) + 44
        draw.line((left, y + 36, left, y + 196), fill=hex_to_rgb(COLOR_BORDER), width=2)
        left += 44
    # One size for all rows: that of the row that needs the smallest
    sizes = [
        fitted_font(draw, label, 33, RIGHT - left - picture.width(value, get_font(33, bold=True)) - 20, False).size
        for label, value in rest
    ]
    for index, (label, value) in enumerate(rest):
        middle = y + 116 + (index - (len(rest) - 1) / 2) * 49
        picture.text(left, middle, label, get_font(min(sizes)), COLOR_MUTED)
        picture.text(RIGHT, middle, value, get_font(33, bold=True), anchor="rm")
    return y + 232


def _boxes(picture, lifts, y):
    """One box per lift of the area: ridden on this day (new ones in yellow), only before it, still to ride."""
    ridden, total, new, today = lifts["ridden"], lifts["total"], lifts["new"], lifts["today"]
    text = ngettext(
        "<b>%(ridden)s of %(count)s lift</b> ridden so far", "<b>%(ridden)s of %(count)s lifts</b> ridden so far", total
    )
    # Bold is every second part
    parts = re.split("</?b>", text % {"ridden": num(ridden), "count": num(total)})
    looks = (False, COLOR_SECONDARY), (True, COLOR_TEXT)
    day = gettext("%(today)s on this day") % {"today": num(today)} if today else ""
    font = get_font(36, bold=True)
    room = WIDTH - (picture.width(day, font) + 32 if day else 0)  # the sentence has what is left of the line
    picture.fitted(LEFT, y + 22, [(part, *looks[i % 2]) for i, part in enumerate(parts) if part], 36, room)
    if day:
        picture.text(RIGHT, y + 22, day, font, COLOR_RIDDEN, anchor="rm")
    top, bottom = y + 56, y + 96
    kinds = ((today - new, COLOR_RIDDEN), (new, COLOR_NEW), (ridden - today, COLOR_RIDDEN_BEFORE))
    if total > MOST_BOXES:
        x = LEFT
        for count, color in kinds:
            end = x + WIDTH * count / total
            if count:
                picture.draw.rectangle((x, top, end, bottom), fill=hex_to_rgb(color))
            x = end
        picture.draw.rectangle((LEFT, top, RIGHT, bottom), outline=hex_to_rgb(COLOR_LEFT), width=2)
        return
    gap = 8 if total <= 30 else 4
    step = (WIDTH + gap) / total
    fills = [color for count, color in kinds for _ in range(count)]
    for index in range(total):
        box = (round(LEFT + index * step), top, round(LEFT + (index + 1) * step) - gap, bottom)
        if index < len(fills):
            picture.draw.rounded_rectangle(box, 5, fill=hex_to_rgb(fills[index]))
        else:
            picture.draw.rounded_rectangle(box, 5, outline=hex_to_rgb(COLOR_LEFT), width=2)


def _name(ride):
    name = one_line(ride["name"])
    if name:
        return name
    if "lift_id" in ride:
        return gettext("Unnamed lift")
    ref = one_line(ride["ref"])
    if ref:
        return gettext("Piste %(ref)s") % {"ref": ref}
    place = ride.get("place")
    if not place:
        return gettext("Unnamed piste")
    text = {
        "from": gettext("Piste from %(lift)s"),
        "to": gettext("Piste to %(lift)s"),
        "near": gettext("Piste near %(lift)s"),
    }
    return text[place["kind"]] % {"lift": one_line(place["lift"])}


def _lists(picture, columns, y, colours):
    """The lifts and pistes ridden most, side by side."""
    plain, bold = get_font(33), get_font(33, bold=True)
    # The names of pistes are the longer ones
    places = [(LEFT, 390), (LEFT + 438, WIDTH - 438)] if len(columns) == 2 else [(LEFT, WIDTH)]
    for (left, width), rows in zip(places, columns):
        middle = y + 26
        names = [_name(ride) for ride, *_ in rows]
        for name, (ride, count, new) in zip(names, rows):
            sign = _ride_sign(ride, 46, new, colours)
            picture.image.paste(sign, (left, middle - 23), sign)
            right = left + width
            if count > 1:
                times = f"{num(count)}×"
                picture.text(right, middle, times, bold, COLOR_SECONDARY, anchor="rm")
                right -= picture.width(times, bold) + 16
            # Two that are called the same are told apart by their length
            length = _km(ride.get("length")) if names.count(name) > 1 else ""
            if length:
                picture.text(right, middle, length, get_font(26), COLOR_MUTED, anchor="rm")
                right -= picture.width(length, get_font(26)) + 12
            font = font_for(name, plain)
            picture.text(left + 62, middle, cut_to_width(picture.draw, name, font, right - left - 62), font)
            middle += ROW_HEIGHT


def _map_credit():
    """The credit of the base map as plain text. The lines are OpenStreetMap's, whoever draws the map."""
    credit = one_line(html.unescape(strip_tags(get_map_tile_config()["attribution"])))
    if "openstreetmap" in credit.lower():
        return credit
    return " · ".join(filter(None, (gettext("Map data © OpenStreetMap"), credit)))


def day_image(day, lines, background=None):
    """The picture as a PIL image. ``day`` and ``lines`` are ``day_figures`` and ``day_lines`` of ``api.days``.

    ``background`` returns the base map for (west, north, east, south) and a size, or None.
    """
    picture = Picture()
    top = _headline(picture, day, _head(picture, day))
    address = "slopelog.com", get_font(36, bold=True)
    picture.text(RIGHT, 1840, *address, anchor="rm")
    if not day["processed"]:
        return picture.image  # its figures and lines are not final
    credit = _map_credit()
    font = font_for(credit, get_font(26))
    if picture.width(credit, font) > WIDTH - picture.width(*address) - 40:
        background = None  # a map needs its whole credit
    colours = _colours(day["time_zone"])
    # From the foot up: the map gets what is left
    y = 1770
    columns = _columns(day["runs"])
    if columns:
        y -= ROW_HEIGHT * max(map(len, columns))
        _lists(picture, columns, y, colours)
        y -= 34
    if day["runs"] and day["area_lifts"]:
        y -= 96
        _boxes(picture, day["area_lifts"], y)
        y -= 34
    y -= 232
    _figures(picture, day, y)
    if not _map(picture, day, lines, (0, top + 8, IMAGE_WIDTH, y - 16), colours, background):
        credit, font = gettext("Map data © OpenStreetMap"), get_font(26)
    picture.text(LEFT, 1840, credit, font, COLOR_MUTED)
    return picture.image


def day_image_bytes(day, lines, background=None):
    """The picture as a PNG in a BytesIO."""
    buffer = io.BytesIO()
    day_image(day, lines, background).save(buffer, format="PNG", optimize=True)
    buffer.seek(0)
    return buffer
