"""The picture of a day: the figures, colours and signs of the day's page, and nothing that overlaps."""

import io
import itertools
import math
import re
from datetime import date
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import translation
from PIL import Image, ImageChops, ImageDraw

from activities.models import Activity
from activities.tests.test_log_levels import every_record
from activities.tests.test_map_background import KEYED, OfflineTiles, tile
from activities.tests.test_map_background import response as tile_response
from activities.tests.test_season_image import chunks, overlap
from activities.utils import day_image, image_basics, map_background
from activities.utils.sign_lines import LINES
from api.tests.support import make_activity, make_area
from api.tests.test_areas import make_covered_area, make_lift, make_piste, name_apart, ride
from api.tests.test_days import DaysTestCase, on
from core.languages import KNOWN
from core.models import UserProfile
from core.tests_design_tokens import lookup, theme_tokens
from core.tests_languages import live_languages
from osm.models import Aerialway, Piste

SIGNS_TSX = settings.BASE_DIR / "web" / "src" / "lines" / "signs.tsx"
LONG = "Skiarena Überlänge Äußere Höhen – Les Quatre Vallées ünd noch viel länger " * 2
CJK = "ゆきやま高原スキー場"
TRACK = [[[9.8, 46.8], [9.82, 46.82], [9.84, 46.8]]]
NO_LINES = {"track": [], "lifts": [], "pistes": []}


def rgb(color):
    return image_basics.hex_to_rgb(color)


def lift(pk, name="Lift", kind="chair_lift", new=False):
    return {"lift_id": pk, "name": name, "type": kind, "is_new_ever": new}


def piste(*ids, name="Piste", ref=None, difficulty="easy", new=False, listed=True):
    ride = {"piste_ids": list(ids), "name": name, "ref": ref, "difficulty": difficulty}
    return {**ride, "is_new_ever": new, "listed": listed}


def run(*rides):
    return {
        "lifts": [ride for ride in rides if "lift_id" in ride],
        "pistes": [ride for ride in rides if "piste_ids" in ride],
    }


def make_day(*runs, new=(0, 0), season=(0, 0), **values):
    """A day as ``day_figures`` returns it; ``new`` and ``season`` are (pistes, lifts)."""
    return {
        "date": date(2026, 1, 10),
        "processed": True,
        "area": {"id": 1, "name": "Alpenfirst"},
        "device": "Garmin fēnix 6X",
        "time_zone": "Europe/Zurich",
        "new": dict(zip(("pistes", "lifts"), new)),
        "new_in_season": dict(zip(("pistes", "lifts"), season)),
        "descent": 7075.4,
        "distance": 45_512.0,
        "longest_run": 6_190.0,
        "lift_rides": sum(len(run["lifts"]) for run in runs),
        "season_day": 4,
        "area_lifts": {"ridden": 11, "total": 17, "new": new[1], "today": 7},
        "runs": list(runs),
        **values,
    }


def line(pk, *points, **values):
    return {"id": pk, "coordinates": [list(point) for point in points], **values}


def make_lines(lifts=(), pistes=(), track=()):
    return {"lifts": list(lifts), "pistes": [{"difficulty": "easy", **way} for way in pistes], "track": list(track)}


def drawn(call):
    """(what ``call`` returns, [(text, box)] on the picture, the numbers in its signs)."""
    texts, numbers = [], []
    real = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        if kwargs["anchor"] == "mm":
            numbers.append(text)
        else:
            texts.append((text, draw.textbbox(xy, text, font=kwargs["font"], anchor=kwargs["anchor"])))
        return real(draw, xy, text, *args, **kwargs)

    with mock.patch.object(ImageDraw.ImageDraw, "text", record):
        return call(), texts, numbers


def words(texts):
    return [text for text, _ in texts]


def colors_in(image):
    return {color for _, color in image.getcolors(1 << 22)}


def plain_map(bounds, size):
    """A base map of one colour that nothing else on a picture has."""
    return Image.new("RGB", size, "#123456")


class DrawingTests(SimpleTestCase):
    def render(self, day, lines=NO_LINES, background=None):
        maps = []
        real = day_image._Map.__init__

        def record(drawn_map, box, *args):
            maps.append(box)
            real(drawn_map, box, *args)

        with mock.patch.object(day_image._Map, "__init__", record):
            image, texts, _ = drawn(lambda: day_image.day_image(day, lines, background))
        self.assertEqual(image.size, (1080, 1920))
        self.assert_apart([*texts, *(("the map", box) for box in maps)])
        return image, words(texts)

    def assert_apart(self, texts):
        for index, (text, (left, top, right, bottom)) in enumerate(texts):
            if text != "the map":
                self.assertTrue(left >= 80 and right <= 997 and top >= 0 and bottom <= 1900, (text, left, right))
            for other, box in texts[index + 1 :]:
                self.assertFalse(overlap((left, top, right, bottom), box), (text, other))

    def test_nothing_overlaps_in_any_language(self):
        for language in KNOWN:
            with self.subTest(language=language), translation.override(language):
                self.test_nothing_overlaps()
                self.render(make_day(processed=False))
                self.render(make_day(*[run(lift(i)) for i in range(5)] * 300, season=(123_456, 98_765)))

    def test_nothing_overlaps(self):
        point, other = (9.8, 46.8), (9.83, 46.82)
        sizes = ((0, 0), 1), ((0, 1), 17), ((123, 45), 60), ((123_456, 98_765), 172)
        for name, count, (new, total) in itertools.product(("Alp", LONG, CJK * 6), (1, 12), sizes):
            rides = [
                run(lift(i, f"{name}{i}", new=bool(new[1])), piste(i, name=f"{name}{i}", ref="999", new=bool(new[0])))
                for i in range(count)
            ]
            day = make_day(
                *rides * 12,
                new=new,
                area={"id": 1, "name": name},
                device=name,
                descent=123_456.0,
                distance=999_900.0,
                longest_run=99_900.0,
                lift_rides=1_234,
                season_day=365,
                area_lifts={"ridden": total, "total": total, "new": min(1, new[1]), "today": total},
            )
            lines = make_lines([line(1, point, other)], [line(1, other, point)], TRACK)
            for inter in (image_basics.INTER, ("/nonexistent/a.otf", "/nonexistent/b.otf")):
                with self.subTest(name=name[:3], count=count, new=new, total=total, inter=inter[0]):
                    with mock.patch.object(image_basics, "INTER", inter):
                        self.render(day, lines)

    def test_a_full_day(self):
        blue, red = piste(1, 2, name="Höhenweg", ref="1"), piste(3, name=None, ref="5a", difficulty="intermediate")
        chair, cabin = lift(1, "Sonnenlift"), lift(2, None, "gondola", new=True)
        day = make_day(run(chair, blue), run(chair, blue), run(cabin, {**red, "is_new_ever": True}), new=(1, 1))

        _, texts = self.render(day)

        self.assertEqual(
            texts,
            [
                "Slopelog",
                "Alpenfirst",
                "10 Jan 2026 · Garmin fēnix 6X",
                "1 new piste",
                "1 new lift",
                "slopelog.com",
                "2×",
                "Sonnenlift",
                "Unnamed lift",
                "2×",
                "Höhenweg",
                "Piste 5a",
                "11 of 17 lifts",
                " ridden so far",
                "7 on this day",
                "7\u202f075",
                "metres down",
                *("Distance skied", "45.5 km", "Longest run", "6.2 km", "Lift rides", "3", "Day of the season", "4"),
                "Map data © OpenStreetMap",
            ],
        )

    def test_a_full_day_in_german_and_french(self):
        red = piste(3, name=None, ref="5a", difficulty="intermediate", new=True)
        day = make_day(
            run(lift(1, None, new=True), red), run(lift(2), piste(4, name=None)), new=(1, 2), date=date(2025, 12, 24)
        )
        found = {}
        for language in ("de", "fr"):
            with translation.override(language):
                found[language] = self.render(day)[1]

        self.assertEqual(
            found["de"],
            [
                *("Slopelog", "Alpenfirst", "24. Dez. 2025 · Garmin fēnix 6X", "1 neue Piste", "2 neue Bahnen"),
                "slopelog.com",
                *("Bahn ohne Namen", "Lift", "Piste 5a", "Piste ohne Namen"),
                *("11 von 17 Bahnen", " bisher gefahren", "7 an diesem Tag", "7\u202f075", "Höhenmeter abwärts"),
                *("Strecke", "45.5 km", "Längste Abfahrt", "6.2 km", "Fahrten", "2", "Skitag der Saison", "4"),
                "Kartendaten © OpenStreetMap",
            ],
        )
        self.assertEqual(
            found["fr"],
            [
                *(
                    "Slopelog",
                    "Alpenfirst",
                    "24 déc. 2025 · Garmin fēnix 6X",
                    "1 nouvelle piste",
                    "2 nouvelles remontées",
                ),
                "slopelog.com",
                *("Remontée sans nom", "Lift", "Piste 5a", "Piste sans nom"),
                *("11 sur 17 remontées", " déjà parcourues", "7 ce jour-là", "7\u202f075", "m de descente"),
                *("Distance", "45,5 km", "Plus longue descente", "6,2 km"),
                *("Trajets en remontée", "2", "Jour de la saison", "4"),
                "Données de la carte © OpenStreetMap",
            ],
        )

    def test_what_is_not_new_in_german_and_french(self):
        rides = [run(lift(1), piste(1)), run(lift(1))]
        for language, season, runs, still in (
            (
                "de",
                ["Erstmals diese Saison", "3 Pisten, 1 Bahn"],
                "2 Abfahrten, 1 Bahn",
                "Dieser Tag wird noch ausgewertet",
            ),
            (
                "fr",
                ["Première fois cette saison", "3 pistes, 1 remontée"],
                "2 descentes, 1 remontée",
                "Cette journée est encore en cours d’analyse",
            ),
        ):
            with self.subTest(language), translation.override(language):
                self.assertEqual(self.render(make_day(*rides, season=(3, 1)))[1][3:5], season)
                self.assertIn(runs, self.render(make_day(*rides))[1])
                self.assertIn(still, self.render(make_day(processed=False))[1])

    def test_zero_kilometres_are_left_out_with_a_decimal_comma_too(self):
        with translation.override("fr"):
            _, texts = self.render(make_day(descent=0.4, distance=49.0, longest_run=50.0))

        self.assertNotIn("Distance", texts)
        self.assertIn("0,1 km", texts)

    def test_the_labels_keep_their_distance_from_the_figures(self):
        day = make_day(run(lift(1)), descent=123_456.0, distance=999_900.0, longest_run=99_900.0, lift_rides=1_234)
        for language in KNOWN:
            for inter in (image_basics.INTER, ("/nonexistent/a.otf", "/nonexistent/b.otf")):
                with translation.override(language), mock.patch.object(image_basics, "INTER", inter):
                    _, texts, _ = drawn(lambda: day_image._figures(image_basics.Picture(), day, 0))
                for (label, before), (_, after) in zip(texts[2::2], texts[3::2]):
                    with self.subTest(label, language=language, inter=inter[0]):
                        self.assertGreaterEqual(after[0] - before[2], 18)  # 20, but for how a letter sits

    def test_long_words_get_a_smaller_font_and_are_whole(self):
        day = make_day(run(lift(1)), descent=123_456.0, distance=999_900.0, lift_rides=1_234)
        for language in KNOWN:
            with translation.override(language):
                usual = self.render(day)[1]
                for extra in (20, 60):
                    longer = {"Distance skied": "W" * extra, "metres down": "M" * extra}
                    with mock.patch.object(
                        day_image, "gettext", lambda text: longer.get(text, translation.gettext(text))
                    ):
                        _, texts = self.render(day)
                    self.assertLessEqual(set(longer.values()), set(texts))
                    self.assertEqual(len(texts), len(usual))
                    self.assertFalse([text for text in texts if "…" in text])

    def test_the_large_line(self):
        rides = [run(lift(1), piste(1)), run(lift(1), piste(1)), run(lift(2))]
        yellow = rgb(image_basics.COLOR_NEW)
        for values, found in (
            ({"new": (2, 0), "season": (3, 3)}, ["2 new pistes"]),
            ({"new": (0, 1)}, ["1 new lift"]),
            ({"season": (3, 1)}, ["First this season", "3 pistes, 1 lift"]),
            ({}, ["3 runs, 2 lifts"]),
        ):
            with self.subTest(values):
                image, texts = self.render(make_day(*rides, **values, area_lifts=None))
                self.assertEqual(texts[3 : 3 + len(found)], found)
                self.assertEqual(yellow in colors_in(image), "new" in values)
        self.assertIn("1 run", self.render(make_day(run(piste(1))))[1])

    def test_no_area_no_rides_and_no_track(self):
        day = make_day(area=None, device=None, area_lifts=None, distance=None, longest_run=None, descent=None)

        _, texts = self.render(day)

        self.assertEqual(
            texts,
            ["Slopelog", "10 Jan 2026", "slopelog.com", "Day of the season", "4", "Map data © OpenStreetMap"],
        )

    def test_zero_is_left_out_as_on_the_page(self):
        _, texts = self.render(make_day(descent=0.4, distance=49.0, longest_run=50.0))

        self.assertNotIn("metres down", texts)
        self.assertNotIn("Distance skied", texts)
        self.assertIn("0.1 km", texts)

    def test_a_day_not_analysed_yet_has_no_figures(self):
        day = make_day(run(lift(1, new=True), piste(1, new=True)), new=(1, 1), processed=False)
        lines = make_lines([line(1, (9.8, 46.8), (9.83, 46.82))], track=TRACK)

        image, texts = self.render(day, lines)

        head = ["Slopelog", "Alpenfirst", "10 Jan 2026 · Garmin fēnix 6X", "This day is still being analysed"]
        self.assertEqual(texts, [*head, "slopelog.com"])
        self.assertIsNone(self.ink(image, (0, 560, 1080, 1780)))

    def test_the_rides_most_ridden(self):
        day = make_day(
            run(lift(1, "A"), piste(1, name="One"), piste(9, name="Beside", listed=False)),
            run(lift(2, "B"), piste(2, name="Two")),
            # The same piste by another way of it; two without a name are not the same
            run(lift(2, "B"), piste(3, name="Two"), piste(4, name=None), piste(5, name=None)),
            run(lift(3, "C", new=True), piste(6, name="New", new=True)),
            *(run(lift(pk, f"Lift {pk}")) for pk in (4, 5, 6)),
        )

        _, texts = self.render(day)

        rows = texts[texts.index("slopelog.com") + 1 : texts.index("11 of 17 lifts")]
        self.assertEqual(rows, ["2×", "B", "C", "A", "Lift 4", "2×", "Two", "New", "One", "Unnamed piste"])

    def boxes(self, lifts, spots):
        """The colours at ``spots`` of the boxes of a day with one row of a lift, and the texts."""
        image, texts = self.render(make_day(run(lift(1)), area_lifts=lifts))
        # One row of a lift under them: 1770 - 62 - 34 is their foot
        return [image.getpixel((round(x), 1654)) for x in spots], texts

    def fills(self, *kinds):
        """[colour] of (count, kind) pairs."""
        colours = {
            "ridden": image_basics.COLOR_RIDDEN,
            "new": image_basics.COLOR_NEW,
            "before": day_image.COLOR_RIDDEN_BEFORE,
            "left": image_basics.COLOR_BG,
        }
        return [rgb(colours[kind]) for count, kind in kinds for _ in range(count)]

    def test_the_boxes(self):
        step = (image_basics.WIDTH + 8) / 17
        middles = [image_basics.LEFT + i * step + (step - 8) / 2 for i in range(17)]

        colors, texts = self.boxes({"ridden": 11, "total": 17, "new": 2, "today": 7}, middles)

        self.assertEqual(colors, self.fills((5, "ridden"), (2, "new"), (4, "before"), (6, "left")))
        self.assertIn("11 of 17 lifts", texts)
        self.assertIn("7 on this day", texts)

    def test_more_than_sixty_lifts_are_a_bar_in_the_same_order(self):
        lifts = {"ridden": 90, "total": 200, "new": 20, "today": 50}
        # Ridden to 30 of 200, new to 50, ridden before to 90: a spot at both ends of each part
        parts = ((0, 30), (30, 50), (50, 90), (90, 200))
        width = image_basics.WIDTH / 200
        spots = [image_basics.LEFT + at for part in parts for at in (part[0] * width + 4, part[1] * width - 4)]

        colors, texts = self.boxes(lifts, spots)

        kinds = ((2, "ridden"), (2, "new"), (2, "before"), (2, "left"))
        self.assertEqual(colors, self.fills(*kinds))
        self.assertIn("50 on this day", texts)

    def test_nothing_about_the_day_without_a_lift_of_it(self):
        colors, texts = self.boxes({"ridden": 1, "total": 4, "new": 0, "today": 0}, (190, 420))

        self.assertEqual(colors, self.fills((1, "before"), (1, "left")))
        self.assertFalse([text for text in texts if "on this day" in text])

    def test_the_lifts_of_the_day_in_each_language(self):
        lifts = {"ridden": 111, "total": 172, "new": 100, "today": 101}
        for language, text in (("de", "101 an diesem Tag"), ("fr", "101 ce jour-là")):
            with self.subTest(language), translation.override(language):
                self.assertIn(text, self.boxes(lifts, ())[1])

    def ink(self, image, box=(0, 400, 1080, 1300)):
        """The box in which something is drawn on the background, within ``box``."""
        crop = image.crop(box)
        plain = Image.new("RGB", crop.size, rgb(image_basics.COLOR_BG))
        return ImageChops.difference(crop, plain).getbbox()

    def map_ink(self, lines, runs=(), background=None):
        """What the map draws, on a box of 1080 x 900."""
        picture = image_basics.Picture()
        day_image._map(picture, make_day(*runs), lines, (0, 400, 1080, 1300), day_image.EUROPE, background)
        return picture.image, self.ink(picture.image)

    def test_the_map_is_in_proportion_and_north_up(self):
        # 0.02° north and as many metres east, to the north-east
        east = 0.02 / math.cos(math.radians(46.81))
        image, (left, top, right, bottom) = self.map_ink(make_lines(pistes=[line(1, (9.8, 46.8), (9.8 + east, 46.82))]))

        self.assertAlmostEqual(right - left, bottom - top, delta=4)
        self.assertGreater(bottom - top, 780)
        blue = rgb(day_image.SIGNS["blue"])
        self.assertEqual(image.getpixel((540 + 200, 850 - 200)), blue)
        self.assertNotEqual(image.getpixel((540 - 200, 850 - 200)), blue)

    def test_extreme_lines_stay_on_the_map(self):
        for name, points in {
            "north to south": [(9.8, 46.8), (9.8, 46.9)],
            "west to east": [(9.8, 46.8), (10.4, 46.8)],
            "a few metres": [(9.8, 46.8), (9.80001, 46.80001)],
            "no length": [(9.8, 46.8), (9.8, 46.8)],
        }.items():
            with self.subTest(name):
                new = run(lift(1, new=True))
                _, (left, top, right, bottom) = self.map_ink(make_lines([line(1, *points)]), [new])
                self.assertTrue(
                    left >= 15 and top >= 15 and right <= 1065 and bottom <= 885, (left, top, right, bottom)
                )

    def test_lines_on_both_sides_of_180_degrees(self):
        lines = make_lines([line(1, (179.99, -40.0), (-179.99, -40.01))], [line(1, (-179.99, -40.01), (179.98, -40.0))])
        moved = make_lines([line(1, (9.99, -40.0), (10.01, -40.01))], [line(1, (10.01, -40.01), (9.98, -40.0))])

        self.assertEqual(self.map_ink(lines)[1], self.map_ink(moved)[1])

    def test_lines_with_one_point_are_left_out(self):
        whole = [line(1, (9.8, 46.8), (9.83, 46.82))]
        one = line(2, (11.0, 47.0))
        rides = [run(lift(1), lift(2, new=True), piste(2, new=True))]

        found = self.map_ink(make_lines([*whole, one], [one], [[[9.8, 46.8]]]), rides)

        self.assertEqual(found[0].tobytes(), self.map_ink(make_lines(whole), rides)[0].tobytes())
        self.assertIsNone(self.map_ink(make_lines([one], [one], [[[9.8, 46.8]]]), rides)[1])

    def test_the_track_outside_the_frame_changes_nothing_inside(self):
        lifts = [line(1, (9.8, 46.8), (9.83, 46.82))]
        near = [[9.8, 46.82], [9.83, 46.8]]
        away = [[near[1], [9.9, 46.7], [15.0, 40.0]], [[7.0, 40.0], [7.1, 40.1]]]

        without, _ = self.map_ink(make_lines(lifts, track=[near]))
        image, _ = self.map_ink(make_lines(lifts, track=[near, *away]))

        self.assertEqual(image.crop((0, 400, 600, 1300)).tobytes(), without.crop((0, 400, 600, 1300)).tobytes())
        self.assertIn(rgb(day_image.COLOR_FAINT_TRACK), colors_in(without))

    def test_the_track_alone_is_the_picture_of_a_day_without_rides(self):
        image, ink = self.map_ink(make_lines(track=TRACK))

        self.assertGreater(ink[2] - ink[0], 900)
        self.assertIn(rgb(day_image.COLOR_TRACK), colors_in(image))

    def test_the_track_on_the_base_map(self):
        level = [[9.8, 46.81], [9.83, 46.81]]
        for lifts, width in (([line(1, (9.8, 46.8), (9.83, 46.82))], 3), ([], 8)):
            with self.subTest(width):
                image, _ = self.map_ink(make_lines(lifts, track=[level]), background=plain_map)
                column = [image.convert("L").getpixel((300, y)) for y in range(840, 861)]
                self.assertAlmostEqual(sum(grey > 128 for grey in column), width, delta=1)
                self.assertAlmostEqual(sum(grey < 36 for grey in column), 4, delta=2)  # the edge; the map has 48

        # No edge is across another part of the track
        crossing = [[[9.8, 46.8], [9.83, 46.82]], [[9.8, 46.82], [9.83, 46.8]]]
        image, _ = self.map_ink(make_lines(track=crossing), background=plain_map)
        self.assertEqual(image.getpixel((540, 850)), rgb(day_image.COLOR_MAP_TRACK))
        for x in (530, 550):
            self.assertEqual(image.getpixel((x, 850 - x + 540)), rgb(day_image.COLOR_MAP_TRACK))

    def test_without_the_base_map_the_picture_is_as_before(self):
        rides = run(lift(1, new=True), piste(1))
        lines = make_lines([line(1, (9.8, 46.8), (9.83, 46.82))], [line(1, (9.83, 46.82), (9.81, 46.8))], TRACK)
        plain, texts = self.render(make_day(rides), lines)

        without, _ = self.render(make_day(rides), lines, lambda bounds, size: None)
        with_map, texts_with_map = self.render(make_day(rides), lines, plain_map)

        self.assertEqual(without.tobytes(), plain.tobytes())
        self.assertIn(rgb("#123456"), colors_in(with_map))
        self.assertEqual(texts[:-1], texts_with_map[:-1])

    def test_the_credit_of_the_base_map(self):
        day, lines = make_day(run(lift(1))), make_lines([line(1, (9.8, 46.8), (9.83, 46.82))])
        ours = dict(zip(KNOWN, ("Map data", "Kartendaten", "Données de la carte")))
        for attribution, shown in (
            ('&copy; <a href="https://osm.example">OpenStreetMap</a>\ncontributors', "© OpenStreetMap contributors"),
            ("<b>Alp</b> &amp; Co", "{} © OpenStreetMap · Alp & Co"),
            ("© Alp, © OpenStreetMap", "© Alp, © OpenStreetMap"),
            ("", "{} © OpenStreetMap"),
        ):
            for language in KNOWN:
                with (
                    self.subTest(attribution, language=language),
                    override_settings(MAP_TILE_ATTRIBUTION=attribution),
                    translation.override(language),
                ):
                    image, texts = self.render(day, lines, plain_map)
                    self.assertIn(rgb("#123456"), colors_in(image))
                    self.assertEqual(texts[-1], shown.format(ours[language]))
                    self.assertEqual(
                        self.render(day, lines, lambda *_: None)[1][-1], f"{ours[language]} © OpenStreetMap"
                    )

    @override_settings(
        MAP_TILE_ATTRIBUTION="A very long name of a map service, © OpenStreetMap contributors and others"
    )
    def test_no_base_map_where_its_credit_has_no_room(self):
        background = mock.Mock()
        lines = make_lines([line(1, (9.8, 46.8), (9.83, 46.82))])

        _, texts = self.render(make_day(run(lift(1))), lines, background)

        background.assert_not_called()
        self.assertEqual(texts[-1], "Map data © OpenStreetMap")

    def test_no_base_map_is_asked_for_without_lines_or_before_the_analysis(self):
        background = mock.Mock()
        self.render(make_day(run(lift(1))), NO_LINES, background)
        self.render(make_day(processed=False), make_lines(track=TRACK), background)
        background.assert_not_called()

    def test_one_sign_on_a_new_piste_of_several_ways(self):
        ways = [
            line(1, (9.8, 46.8), (9.81, 46.81)),
            line(2, (9.81, 46.81), (9.83, 46.82)),
            line(3, (9.8, 46.82), (9.83, 46.8)),
        ]
        rides = [run(piste(1, 2, ref="7", new=True), piste(3, ref="8")), run(lift(1, new=True))]
        lines = make_lines([line(1, (9.8, 46.8), (9.83, 46.82))], ways)

        _, _, numbers = drawn(lambda: self.map_ink(lines, rides))

        self.assertEqual(numbers, ["7"])

    def test_signs_without_a_free_spot_are_left_out(self):
        lifts, ways, rides = [], [], []
        for i in range(60):
            x, y = 9.8 + (i % 10) * 0.004, 46.8 + (i // 10) * 0.004
            lifts.append(line(i, (x, y), (x + 0.004, y + 0.003)))
            ways.append(line(i, (x + 0.004, y + 0.003), (x + 0.001, y)))
            rides.append(run(lift(i, new=True), piste(i, ref=str(i), new=True)))
        spots = []
        real = Image.Image.paste

        def record(image, pasted, at, *args):
            if pasted.size == (50, 50):
                spots.append(at)
            return real(image, pasted, at, *args)

        with mock.patch.object(Image.Image, "paste", record):
            self.map_ink(make_lines(lifts, ways), rides)

        self.assertTrue(20 < len(spots) < 120, len(spots))
        # Corners are rounded to a pixel
        self.assertGreater(min(math.dist(a, b) for a, b in itertools.combinations(spots, 2)), 48)

    def test_a_piste_whose_first_way_has_no_room_has_its_sign_on_another(self):
        ways = [line(1, (9.8, 46.8), (9.80001, 46.80001)), line(2, (9.8, 46.8), (9.83, 46.82))]
        lifts = [line(1, (9.8, 46.8), (9.80001, 46.80001))]
        rides = [run(lift(1, new=True), piste(1, 2, ref="7", new=True))]

        self.assertEqual(drawn(lambda: self.map_ink(make_lines(lifts, ways), rides))[2], ["7"])

    def test_a_number_stays_inside_its_disc(self):
        for ref, shown in (
            ("5a", True),
            ("123", True),
            ("甲乙", True),
            ("甲乙丙", False),
            ("WWW", False),
            ("MM", True),
        ):
            for size in (46, 50):
                boxes = []
                real = ImageDraw.ImageDraw.text

                def record(draw, xy, text, *args, **kwargs):
                    boxes.append(draw.textbbox(xy, text, font=kwargs["font"], anchor=kwargs["anchor"]))
                    return real(draw, xy, text, *args, **kwargs)

                with self.subTest(ref=ref, size=size), mock.patch.object(ImageDraw.ImageDraw, "text", record):
                    sign = day_image._ride_sign(piste(1, ref=ref), size, False, day_image.EUROPE)
                    self.assertEqual(len(boxes), int(shown))
                    for left, top, right, bottom in boxes:
                        middle, room = size * day_image.SHARP / 2, (size / 2 - 3) * day_image.SHARP
                        corners = itertools.product((left, right), (top, bottom))
                        self.assertLess(max(math.dist((middle, middle), corner) for corner in corners), room)
                    if not shown:
                        track = day_image._ride_sign(piste(1), size, False, day_image.EUROPE)
                        self.assertEqual(sign.tobytes(), track.tobytes())

    def test_a_long_number_is_not_in_the_sign(self):
        for ref, numbers in (
            ("5a", ["5a"]),
            ("123", ["123"]),
            ("1234", []),
            (None, []),
            ("1\n2", ["1 2"]),
            ("甲", ["甲"]),
        ):
            with self.subTest(ref=ref):
                self.assertEqual(drawn(lambda: day_image._ride_sign(piste(1, ref=ref), 46, False, {}))[2], numbers)


def flat_path(path):
    """The lines of an SVG path of signs.tsx, each as many points."""
    tokens = re.findall(r"[a-zA-Z]|-?(?:\d+\.\d+|\.\d+|\d+)", path)
    lines, at, command, control = [], (0.0, 0.0), "", None

    def take(count):
        return [float(tokens.pop(0)) for _ in range(count)]

    def point(relative):
        x, y = take(2)
        return (at[0] + x, at[1] + y) if relative else (x, y)

    while tokens:
        if tokens[0].isalpha():
            command = tokens.pop(0)
        relative, kind = command.islower(), command.upper()
        if kind == "M":
            at = point(relative)
            lines.append([at])
            command = "l" if relative else "L"  # more pairs are lines
            continue
        if kind == "Z":
            lines[-1].append(lines[-1][0])
            at = lines[-1][0]
            continue
        if kind in "HV":
            [value] = take(1)
            axis = "HV".index(kind)
            value += at[axis] if relative else 0
            points = [(value, at[1]) if axis == 0 else (at[0], value)]
        elif kind == "L":
            points = [point(relative)]
        elif kind in "CS":
            first = point(relative) if kind == "C" else (2 * at[0] - control[0], 2 * at[1] - control[1])
            control, end = point(relative), point(relative)
            points = [bezier(at, first, control, end, step / 60) for step in range(1, 61)]
        else:
            assert kind == "A", command
            rx, ry, turned, large, sweep = take(5)
            assert turned == 0
            points = arc(at, rx, ry, large, sweep, point(relative))
        lines[-1] += points
        at = points[-1]
    return lines


def bezier(a, b, c, d, t):
    parts = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t**2 * (1 - t), t**3)
    return tuple(sum(part * p[axis] for part, p in zip(parts, (a, b, c, d))) for axis in (0, 1))


def arc(start, rx, ry, large, sweep, end):
    """SVG 1.1, F.6.5, without a turned ellipse."""
    x, y = (start[0] - end[0]) / 2, (start[1] - end[1]) / 2
    size = (x / rx) ** 2 + (y / ry) ** 2
    if size > 1:
        rx, ry = rx * math.sqrt(size), ry * math.sqrt(size)
    root = max(0, rx**2 * ry**2 / (rx**2 * y**2 + ry**2 * x**2) - 1) ** 0.5 * (1 if large != sweep else -1)
    cx, cy = root * rx * y / ry, -root * ry * x / rx
    angle = math.atan2((y - cy) / ry, (x - cx) / rx)
    turn = math.atan2((-y - cy) / ry, (-x - cx) / rx) - angle
    turn += math.tau if sweep and turn < 0 else -math.tau if not sweep and turn > 0 else 0
    middle = cx + (start[0] + end[0]) / 2, cy + (start[1] + end[1]) / 2
    angles = [angle + turn * step / 60 for step in range(1, 61)]
    return [(middle[0] + rx * math.cos(a), middle[1] + ry * math.sin(a)) for a in angles]


def off_line(point, points):
    """The distance of a point from a line."""

    def off(a, b):
        length = math.dist(a, b)
        if not length:
            return math.dist(a, point)
        share = ((point[0] - a[0]) * (b[0] - a[0]) + (point[1] - a[1]) * (b[1] - a[1])) / length**2
        share = min(1, max(0, share))
        return math.dist(point, (a[0] + share * (b[0] - a[0]), a[1] + share * (b[1] - a[1])))

    return min(off(a, b) for a, b in itertools.pairwise(points))


class SameAsTheAppTests(SimpleTestCase):
    """web/src/lines/signs.tsx and the tokens are where colours and signs are decided."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.source = SIGNS_TSX.read_text()
        cls.tokens = theme_tokens()["dark"]

    def table(self, name):
        """The text between the braces of ``const name = {...}``."""
        [found] = re.findall(rf"^(?:export )?const {name}\b[^=]*= {{(.*?)}}(?: as const)?;$", self.source, re.S | re.M)
        return found

    def scheme(self, name):
        return dict(re.findall(r'(\w+): "(\w+)"', self.table(name)))

    def test_grades(self):
        europe = self.scheme("EUROPE")
        self.assertEqual(set(europe), {"novice", "easy", "intermediate", "advanced", "expert", "extreme", "freeride"})
        colours = dict(re.findall(r'(\w+): \{ sign: "[^"]+", token: "([\w-]+)"', self.table("COLOURS")))
        self.assertEqual(set(colours), {"green", "blue", "red", "black", "freeride", "unknown"})
        for name, ours in (
            ("EUROPE", day_image.EUROPE),
            ("NORTH_AMERICA", day_image.NORTH_AMERICA),
            ("EAST_ASIA", day_image.EAST_ASIA),
        ):
            self.assertEqual("...EUROPE" in self.table(name), name != "EUROPE")
            theirs = {**europe, **self.scheme(name)}
            for grade in {*theirs, *ours, "constructor", None}:
                with self.subTest(scheme=name, grade=grade):
                    token = f"--sl-{colours[theirs.get(grade, 'unknown')]}"
                    self.assertEqual(day_image.SIGNS[ours.get(grade, "other")], lookup(token, self.tokens))

    def test_zones(self):
        for name, ours in (
            ("EAST_ASIAN_ZONE", day_image.EAST_ASIAN_ZONE),
            ("NORTH_AMERICAN_ZONE", day_image.NORTH_AMERICAN_ZONE),
        ):
            [theirs] = re.findall(rf"^const {name} =\s+/\^(.*)/;$", self.source, re.M)
            self.assertEqual(ours.pattern, theirs.replace("\\/", "/"))
        for zone, colours in (
            ("Europe/Zurich", day_image.EUROPE),
            ("America/Santiago", day_image.EUROPE),
            ("America/Denver", day_image.NORTH_AMERICA),
            ("Asia/Tokyo", day_image.EAST_ASIA),
        ):
            self.assertIs(day_image._colours(zone), colours)

    def test_types_of_lifts(self):
        theirs = re.findall(r'"?([\w-]+)"?: \{ icon: "(\w+)"', self.table("LIFT_TYPES"))
        self.assertEqual(day_image.LIFT_SIGNS, dict(theirs))
        self.assertGreater(len(theirs), 5)

    def test_drawings(self):
        paths = dict(re.findall(r'(\w+): "(M[^"]+)"', self.table("LIFTS")))
        paths["track"] = re.search(r'const TRACK = "([^"]+)"', self.source)[1]
        self.assertEqual(set(LINES), set(paths))
        for name, path in paths.items():
            with self.subTest(name):
                theirs = flat_path(path)
                self.assertEqual(len(LINES[name]), len(theirs))
                for ours, line_ in zip(LINES[name], theirs):
                    self.assertLess(math.dist(ours[0], line_[0]), 0.08)
                    self.assertLess(math.dist(ours[-1], line_[-1]), 0.08)
                    # In units of a 24 px grid
                    self.assertLess(max(off_line(point, line_) for point in ours), 0.1)
                    self.assertLess(max(off_line(point, ours) for point in line_), 0.2)

    def test_labels_of_the_figures(self):
        for language in KNOWN:
            texts = (settings.BASE_DIR / "web" / "src" / "messages" / language / "app.ts").read_text()
            labels = dict(re.findall(r'"stat\.(\w+)": "([^"]+)"', texts))
            with translation.override(language):
                _, found, _ = drawn(lambda: day_image._figures(image_basics.Picture(), make_day(run(lift(1))), 0))

            for key in ("descent", "distance", "longestRun", "liftRides", "seasonDay"):
                self.assertIn(labels[key], words(found))

    def test_colours(self):
        for ours, token in (
            (image_basics.COLOR_BG, "bg-page"),
            (image_basics.COLOR_TEXT, "text-primary"),
            (image_basics.COLOR_SECONDARY, "text-secondary"),
            (image_basics.COLOR_MUTED, "text-muted"),
            (image_basics.COLOR_NEW, "new"),
            (image_basics.COLOR_ON_NEW, "on-new"),
            (image_basics.COLOR_RIDDEN, "ridden"),
            (day_image.COLOR_CARD, "bg-card"),
            (day_image.COLOR_BORDER, "border"),
            (day_image.COLOR_LEFT, "text-faint"),
            (day_image.COLOR_RIDDEN_BEFORE, "ridden-before"),
            (day_image.COLOR_SIGN, "on-primary"),
            (day_image.COLOR_TRACK, "chart-6"),
            (day_image.COLOR_FAINT_TRACK, "border-strong"),
        ):
            with self.subTest(token):
                self.assertEqual(ours, lookup(f"--sl-{token}", self.tokens))


class ViewTests(OfflineTiles, DaysTestCase):
    def picture(self, activity, status=200):
        """(response, texts on the picture)"""
        response, texts, _ = drawn(lambda: self.client.get(f"/activities/{activity.pk}/share-image/"))
        self.assertEqual(response.status_code, status, response.content[:200])
        return response, words(texts)

    def assert_as_the_page(self, activity):
        """The figures of the picture are those of ``GET /days/{id}``."""
        page = self.day(activity)
        _, texts = self.picture(activity)

        for kind, word in (("pistes", "piste"), ("lifts", "lift")):
            count = page["new"][kind]
            self.assertEqual(f"{count} new {word}{'s' if count != 1 else ''}" in texts, count > 0)
        self.assertIn(page["area"]["name"], texts)
        self.assertIn(f"{page['descent']:,.0f}".replace(",", "\u202f"), texts)
        self.assertEqual(texts[texts.index("Distance skied") + 1], f"{page['distance'] / 1000:.1f} km")
        self.assertEqual(texts[texts.index("Longest run") + 1], f"{page['longest_run'] / 1000:.1f} km")
        self.assertEqual(texts[texts.index("Lift rides") + 1], str(page["lift_rides"]))
        self.assertEqual(texts[texts.index("Day of the season") + 1], str(page["season_day"]))
        lifts = page["area_lifts"]
        self.assertIn(f"{lifts['ridden']} of {lifts['total']} lifts", texts)
        names = {ride["name"] for run in page["runs"] for ride in (*run["lifts"], *run["pistes"])}
        self.assertLessEqual(names, set(texts))
        return texts

    def test_the_figures_of_the_page(self):
        first = self.ride(on(2026, 1, 15), "gondola_and_chair")
        second = self.ride(on(2026, 1, 16), "gondola_and_chair")

        self.assertIn("3 new pistes", self.assert_as_the_page(first))
        self.assertIn("2 runs, 2 lifts", self.assert_as_the_page(second))

    def test_the_colours_of_the_country(self):
        area = make_covered_area()
        ways = [make_piste(area), make_piste(area)]
        for way, grade in zip(ways, ("easy", "intermediate")):
            Piste.objects.filter(pk=way.pk).update(name=grade, piste_difficulty=grade)
        activity = ride(self.user, area, [make_lift(area), *ways], processed_on=on(2026, 1, 10))
        for zone, colours in (
            ("Europe/Zurich", {"blue", "red"}),
            ("America/Denver", {"green", "blue"}),
            ("Asia/Tokyo", {"green", "red"}),
        ):
            Activity.objects.filter(pk=activity.pk).update(timezone=zone)
            with self.subTest(zone):
                self.assertEqual(self.day(activity)["time_zone"], zone)
                image = Image.open(io.BytesIO(self.picture(activity)[0].content)).convert("RGB")
                found = {name for name, color in day_image.SIGNS.items() if rgb(color) in colors_in(image)}
                self.assertEqual(found & {"green", "blue", "red"}, colours)

    def test_the_answer(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        Activity.objects.filter(pk=activity.pk).update(name="Private \U0001f3bf\nname")

        response, texts = self.picture(activity)

        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="slopelog_2026-01-15.png"')
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["X-Slopelog-User"], str(self.user.pk))
        self.assertEqual(set(chunks(response.content)), {"IHDR", "IDAT", "IEND"})
        self.assertFalse([text for text in texts if "Private" in text or "08:" in text or "09:" in text])

    def test_in_the_language_of_the_profile(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        for language, live, text in (
            ("de", "de,fr", "3 neue Pisten"),
            ("fr", "de,fr", "3 nouvelles pistes"),
            ("fr", "de", "3 new pistes"),
            ("en", "de,fr", "3 new pistes"),
        ):
            UserProfile.objects.filter(pk=profile.pk).update(language=language)
            with self.subTest(language=language, live=live), live_languages(live):
                # The browser's doesn't count, and nothing stays active
                before = translation.get_language()
                response, texts, _ = drawn(
                    lambda: self.client.get(f"/activities/{activity.pk}/share-image/", HTTP_ACCEPT_LANGUAGE="fr")
                )
                self.assertIn(text, words(texts))
                self.assertEqual(translation.get_language(), before)
                self.assertEqual(response["Content-Disposition"], 'attachment; filename="slopelog_2026-01-15.png"')

    def test_no_name_in_the_log(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        with every_record() as records:
            self.picture(activity)

        text = " ".join(record.getMessage() for record in records)
        for name in ("Fictive Peak", "Alpha Gondola", "Bravo Red", str(activity.name)):
            self.assertNotIn(name, text)

    def test_only_own_days_and_only_signed_in(self):
        other = make_activity(User.objects.create_user("other"))
        with mock.patch("activities.views.activity.hit") as hit:
            for pk in (other.pk, other.pk + 1000):
                self.assertEqual(self.client.get(f"/activities/{pk}/share-image/").status_code, 404)
            hit.assert_not_called()
        self.client.logout()
        response = self.client.get(f"/activities/{other.pk}/share-image/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_the_errors_are_text_that_is_not_kept(self):
        activity = make_activity(self.user)
        with mock.patch("api.days.day_figures", side_effect=ValueError), self.assertLogs("activities.views.activity"):
            responses = [self.picture(activity, 500)[0]]
        for _ in range(10):
            self.picture(activity)
        responses.append(self.picture(activity, 429)[0])
        for response in responses:
            self.assertEqual((response["Content-Type"], response["Cache-Control"]), ("text/plain", "private, no-store"))
            self.assertNotIn("Content-Disposition", response)

    def test_a_past_season_stays_available_without_the_areas_boxes(self):
        activity = self.ride(on(2020, 1, 15), "gondola_and_chair")
        with override_settings(PREMIUM_ENABLED=True):
            self.day(activity, 403)
            _, texts = self.picture(activity)

        self.assertIn("3 new pistes", texts)
        self.assertNotIn(" ridden so far", texts)
        self.assertIn(" ridden so far", self.picture(activity)[1])

    def test_a_day_not_analysed_yet(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        Activity.objects.filter(pk=activity.pk).update(processed_on=None)

        _, texts = self.picture(activity)

        self.assertIn("This day is still being analysed", texts)
        self.assertFalse([text for text in texts if "new" in text or "km" in text or "metres" in text])

    def test_an_area_without_a_boundary_and_a_day_without_a_track(self):
        lift = Aerialway.objects.create(name="No Lines", aerialway="chair_lift")
        activity = ride(self.user, make_area("Bare"), [lift], processed_on=on(2026, 1, 10))

        _, texts = self.picture(activity)

        self.assertLessEqual({"Bare", "1 new lift", "No Lines"}, set(texts))
        self.assertNotIn(" ridden so far", texts)

    def test_a_day_with_a_track_only(self):
        track = LineString((7.1, 46.5), (7.102, 46.502), srid=4326)
        activity = make_activity(self.user, geom=track, processed_on=on(2026, 1, 10))

        image = Image.open(io.BytesIO(self.picture(activity)[0].content)).convert("RGB")

        self.assertIn(rgb(day_image.COLOR_TRACK), colors_in(image))

    @override_settings(**KEYED)
    def test_the_base_map(self):
        activity = self.ride(on(2026, 1, 15), "gondola_and_chair")
        self.serve(lambda path: tile_response(status=404))
        with every_record() as records:
            without, _ = self.picture(activity)
        [warning] = [record.getMessage() for record in records if "No map" in record.getMessage()]
        self.assertFalse([record for record in records if "secret-key" in record.getMessage()])
        self.assertTrue(warning.endswith("tiles of s.tiles.example: ValueError"), warning)
        with mock.patch.object(map_background, "map_background", return_value=None):
            self.assertEqual(self.picture(activity)[0].content, without.content)

        self.serve(lambda path: tile("#6d6d6d"))
        with_map, texts = self.picture(activity)

        self.assertNotEqual(with_map.content, without.content)
        self.assertIn("© OpenStreetMap contributors", texts)
        self.assertEqual({headers["Referer"] for *_, headers in self.server.requests}, {"http://testserver/"})
        self.serve()
        self.assertEqual(self.picture(activity)[0].content, with_map.content)
        Activity.objects.filter(pk=activity.pk).update(processed_on=None)
        map_background.TILES.clear()
        self.picture(activity)
        self.assertEqual(self.server.requests, [])

    def test_the_queries_do_not_grow_with_the_rides(self):
        area = make_covered_area()
        counts = []
        for index, number in enumerate((1, 5)):
            pistes = [make_piste(area) for _ in range(number)]
            name_apart(*pistes)
            lines = [*(make_lift(area) for _ in range(number)), *pistes]
            activity = ride(self.user, area, lines, on(2026, 1, 10 + index), processed_on=on(2026, 1, 20))
            self.picture(activity)
            cache.clear()
            with CaptureQueriesContext(connection) as captured:
                self.picture(activity)
            counts.append(len(captured))
        self.assertEqual(*counts)
