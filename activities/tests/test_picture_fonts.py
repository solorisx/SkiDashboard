"""Names in Japanese, Chinese and Korean on the shared pictures: DejaVu has no letters for them."""

import os
import sys
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.gis.geos import LineString, Point
from django.test import SimpleTestCase
from PIL import ImageDraw

from activities.models import Lap, LiftRide, PisteRide
from activities.tests.test_ski_days import SkiDaysBase
from activities.utils import image_basics, image_generator, season_image
from api.tests.test_areas import make_covered_area
from osm.models import Aerialway, Piste, Way

# Made up: kana and kanji, simplified Chinese, Hangul, and one mixed with Latin
NAMES = ("ゆきやま高原スキー場", "云顶雪岭滑雪场", "하늘눈마을 스키장", "Snow 雪の丘 Resort")
LONG = "ゆきやま高原スキー場" * 8
# What DejaVu writes itself, and what neither font has
OTHERS = ("Äußere Höhen – Les 4 Vallées", "Гора Снежная", "Χιονοδρομικό", "გუდაური", "Alp 🎿", "ภูเขา", "")


class CjkFontNeeded:
    """Without the font these tests are skipped with a line on the screen; in CI (``CI`` is set) they fail."""

    def setUp(self):
        super().setUp()
        if not os.path.exists(image_basics.CJK_FONT):
            message = f"{image_basics.CJK_FONT} is missing: install the package fonts-wqy-microhei"
            if os.environ.get("CI"):
                self.fail(message)
            sys.stderr.write(f"\nSKIPPED {self.id()}: {message}\n")
            self.skipTest(message)


def drawn(create):
    """(what ``create`` returns, {text: (font file, box)} of its ``ImageDraw.text`` calls)."""
    texts = {}
    real = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        font = kwargs["font"]
        texts[text] = (font.path, draw.textbbox(xy, text, font=font, anchor=kwargs["anchor"]))
        return real(draw, xy, text, *args, **kwargs)

    with mock.patch.object(ImageDraw.ImageDraw, "text", record):
        return create(), texts


def season_picture(*names):
    areas = [{"name": name, "days": 3, "new": {"lifts": 1, "pistes": 2}} for name in names]
    recap = {"areas": areas, "new": {"pistes": 2, "lifts": 1}, "days": 9, "descent": 12_000}
    return season_image.season_image("2025-2026", recap, so_far=True, from_garmin=False)


class PackageTests(SimpleTestCase):
    def test_the_image_and_the_tests_in_ci_install_the_fonts(self):
        for name in ("Dockerfile", ".github/workflows/ci.yml"):
            text = (settings.BASE_DIR / name).read_text()
            for package in ("fonts-dejavu-core", "fonts-wqy-microhei"):
                self.assertIn(package, text, name)


class FontForTests(CjkFontNeeded, SimpleTestCase):
    def test_the_cjk_font_in_the_same_size_for_names_dejavu_cannot_write(self):
        for bold, size in ((False, 28), (True, 60)):
            font = image_basics.get_font(size, bold=bold)
            for name in NAMES:
                with self.subTest(name=name, size=size):
                    chosen = image_basics.font_for(name, font)
                    self.assertEqual((chosen.path, chosen.size), (image_basics.CJK_FONT, size))
                    boxed = [char for char in name if image_basics._lacks(chosen.path, char)]
                    self.assertEqual(boxed, [])

    def test_every_other_name_keeps_its_font(self):
        font = image_basics.get_font(42, bold=True)
        for name in OTHERS:
            with self.subTest(name=name):
                self.assertIs(image_basics.font_for(name, font), font)

    def test_without_the_font_as_before_and_a_warning(self):
        font = image_basics.get_font(42)
        with mock.patch.object(image_basics, "CJK_FONT", "/nonexistent/font.ttc"):
            with self.assertLogs("activities.utils.image_basics", level="WARNING") as logs:
                self.assertIs(image_basics.font_for(NAMES[0], font), font)
        self.assertIn("CJK font not loaded", logs.output[0])
        self.assertNotIn(NAMES[0], logs.output[0])


class SeasonPictureFontTests(CjkFontNeeded, SimpleTestCase):
    def test_area_names(self):
        _, texts = drawn(lambda: season_picture(*NAMES, "Alp"))

        for name in NAMES:
            self.assertEqual(texts[name][0], image_basics.CJK_FONT, name)
        self.assertIn("DejaVu", texts["Alp"][0])

    def test_a_long_name_ends_before_its_figures(self):
        _, texts = drawn(lambda: season_picture(LONG))

        [name] = [text for text in texts if text.startswith("ゆき")]
        self.assertTrue(name.endswith("…"))
        self.assertLessEqual(texts[name][1][2], texts["3 days"][1][0] - 20)

    def test_a_picture_without_such_names_is_the_same_with_and_without_the_font(self):
        with_font = season_picture(*OTHERS[:-1])
        with mock.patch.object(image_basics, "CJK_FONT", "/nonexistent/font.ttc"):
            without = season_picture(*OTHERS[:-1])

        self.assertEqual(with_font.tobytes(), without.tobytes())


class DayPictureFontTests(CjkFontNeeded, SkiDaysBase):
    def render(self, name, area, lifts, pistes):
        line = LineString((7.1, 46.5), (7.11, 46.51), srid=4326)
        ski_area = make_covered_area(area)
        activity = self.add(2026, 1, 10, 9, timezone="Europe/Zurich", geom=line, name=name, ski_area=ski_area)
        when = activity.start_time
        lap = Lap.objects.create(
            activity=activity,
            lap_index=0,
            timestamp=when,
            start_time=when,
            start_position=Point(7.1, 46.5, srid=4326),
            end_position=Point(7.11, 46.5, srid=4326),
            total_elapsed_time=timedelta(minutes=10),
            total_timer_time=timedelta(minutes=10),
            total_distance=1000,
        )
        line = LineString((7.1, 46.5), (7.11, 46.5), srid=4326)
        for index, lift_name in enumerate(lifts):
            lift = Aerialway.objects.create(name=lift_name, aerialway="chair_lift", geom=line)
            LiftRide.objects.create(lap=lap, aerialway=lift, timestamp=when)
            way = Way.objects.create(osm_id=1000 + Way.objects.count())
            piste = Piste.objects.create(way=way, name=pistes[index], geom=line)
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=when)
        return drawn(lambda: image_generator.create_shareable_image(activity))[1]

    def test_activity_area_lift_and_piste_names(self):
        texts = self.render(NAMES[0], NAMES[1], [NAMES[2]], [NAMES[3]])

        for text in (NAMES[0], NAMES[1], f"1× {NAMES[2]}", f"1× {NAMES[3]}"):
            self.assertEqual(texts[text][0], image_basics.CJK_FONT, text)

    def test_long_names_stay_on_the_picture_and_in_their_column(self):
        texts = self.render(LONG, LONG + "場", ["リ" + LONG], ["コ" + LONG])

        cut = {text: box for text, (_, box) in texts.items() if "…" in text}
        title, badge, lift, piste = sorted(cut.values(), key=lambda box: (box[1], box[0]))
        self.assertTrue(title[0] >= 30 and title[2] <= 1050, title)
        self.assertTrue(badge[0] >= 40 and badge[2] <= 1040, badge)
        self.assertTrue(lift[0] >= 40 and lift[2] < piste[0] and piste[2] <= 1040, (lift, piste))

    def test_other_long_names_are_cut_after_the_same_letters_as_before(self):
        texts = self.render("A" * 40, "B" * 40, ["C" * 40], ["D" * 40])

        for text in ("A" * 22 + "...", "B" * 27 + "...", "1× " + "C" * 18 + "...", "1× " + "D" * 18 + "..."):
            self.assertIn(text, texts)


class NameWhitespaceTests(SkiDaysBase):
    """A line break, a tab, nothing or only spaces in a name, with or without the CJK font."""

    def test_the_season_picture(self):
        for name, shown in (("雪の\n丘", "雪の 丘"), ("Höhen\r\n\t Weg ", "Höhen Weg"), ("", ""), (" \n\t ", "")):
            with self.subTest(name=name):
                _, texts = drawn(lambda: season_picture(name))
                self.assertIn(shown, texts)

    def test_the_day_picture(self):
        cases = (("Höhen\nWeg", "Höhen Weg"), ("雪の\t\u2028丘", "雪の 丘"), ("", None), (" \n\t ", None))
        for name, shown in cases:
            with self.subTest(name=name):
                texts = DayPictureFontTests.render(self, name, name, [name], [name])
                if shown:
                    self.assertLessEqual({shown, f"1× {shown}"}, set(texts))
                else:
                    self.assertLessEqual({"Ski Activity", "Unknown Area"}, set(texts))
                self.assertFalse([text for text in texts if text != " ".join(text.split())])
                for model in (Lap, Aerialway, Piste):
                    model.objects.all().delete()
