"""The fonts of the shared pictures: Inter, and DejaVu or a CJK font for names it has no letters for."""

import os
import sys
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from PIL import ImageDraw

from activities.models import Activity
from activities.tests.test_ski_days import SkiDaysBase
from activities.utils import image_basics, season_image
from api.tests.test_areas import make_covered_area, make_lift, make_piste, ride
from osm.models import Aerialway, Piste, SkiArea

# Made up: kana and kanji, simplified Chinese, Hangul, and one mixed with Latin
NAMES = ("ゆきやま高原スキー場", "云顶雪岭滑雪场", "하늘눈마을 스키장", "Snow 雪の丘 Resort")
LONG = "ゆきやま高原スキー場" * 8
# What Inter writes itself, and what no font has
OTHERS = ("Äußere Höhen – Les 4 Vallées", "Гора Снежная", "Χιονοδρομικό", "Alp 🎿", "")
GEORGIAN = "გუდაური"  # only DejaVu has it
NO_INTER = ("/nonexistent/a.otf", "/nonexistent/b.otf")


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
    return season_image.season_image("2025-2026", recap, so_far=True, from_garmin=False, from_polar=False)


class LetterTests(SimpleTestCase):
    def test_the_letters_of_german_and_french(self):
        for path in (*image_basics.INTER, *image_basics.DEJAVU):
            for char in "äöüÄÖÜéèêàçœôûî«»’·×©\u202f\u00a0":
                with self.subTest(path, char=char):
                    self.assertFalse(image_basics._lacks(path, char))


class PackageTests(SimpleTestCase):
    def test_the_image_and_the_tests_in_ci_install_the_fonts(self):
        for name in ("Dockerfile", ".github/workflows/ci.yml"):
            text = (settings.BASE_DIR / name).read_text()
            for package in ("fonts-inter", "fonts-dejavu-core", "fonts-wqy-microhei"):
                self.assertRegex(text, rf"(?<![\w-]){package}(?![\w-])", name)


class FontForTests(CjkFontNeeded, SimpleTestCase):
    def test_the_cjk_font_in_the_same_size_for_names_the_others_cannot_write(self):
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

    def test_dejavu_in_the_same_weight_for_what_only_it_has(self):
        for bold in (False, True):
            chosen = image_basics.font_for(GEORGIAN, image_basics.get_font(42, bold=bold))
            self.assertEqual((chosen.path, chosen.size), (image_basics.DEJAVU[bold], 42))

    def test_without_inter(self):
        with mock.patch.object(image_basics, "INTER", NO_INTER):
            font = image_basics.get_font(42, bold=True)
            self.assertEqual(font.path, image_basics.DEJAVU[1])
            for name in (*OTHERS, GEORGIAN, "ภูเขา"):
                self.assertIs(image_basics.font_for(name, font), font)
            self.assertEqual(image_basics.font_for(NAMES[0], font).path, image_basics.CJK_FONT)

    def test_without_the_font_as_before_and_a_warning(self):
        image_basics._warn_not_loaded.cache_clear()
        self.addCleanup(image_basics._warn_not_loaded.cache_clear)
        font = image_basics.get_font(42)
        with mock.patch.object(image_basics, "CJK_FONT", "/nonexistent/font.ttc"):
            with self.assertLogs("activities.utils.image_basics", level="WARNING") as logs:
                self.assertIs(image_basics.font_for(NAMES[0], font), font)
        self.assertIn("Font font.ttc not loaded", logs.output[0])
        self.assertNotIn(NAMES[0], logs.output[0])


class SeasonPictureFontTests(CjkFontNeeded, SimpleTestCase):
    def test_area_names(self):
        _, texts = drawn(lambda: season_picture(*NAMES, "Alp"))

        for name in NAMES:
            self.assertEqual(texts[name][0], image_basics.CJK_FONT, name)
        self.assertEqual(texts["Alp"][0], image_basics.INTER[1])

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
    def render(self, area, lift_name, piste_name):
        ski_area = make_covered_area(area)
        lift, piste = make_lift(ski_area), make_piste(ski_area)
        Aerialway.objects.filter(pk=lift.pk).update(name=lift_name)
        Piste.objects.filter(pk=piste.pk).update(name=piste_name)
        now = timezone.now()
        activity = ride(self.user, ski_area, [lift, piste], now, processed_on=now, name="Morning")
        url = reverse("generate_share_image", args=[activity.pk])
        with mock.patch("activities.utils.map_background.map_background", return_value=None):
            response, texts = drawn(lambda: self.client.get(url))
        self.assertEqual(response.status_code, 200)
        return texts

    def test_area_lift_and_piste_names(self):
        texts = self.render(*NAMES[:3])

        for text in NAMES[:3]:
            self.assertEqual(texts[text][0], image_basics.CJK_FONT, text)
        self.assertEqual(texts["Lift rides"][0], image_basics.INTER[0])

    def test_the_device(self):
        with mock.patch("api.days.shown_device", return_value="ゆき watch"):
            texts = self.render("Alp", "Lift", "Piste")

        [line] = [text for text in texts if text.endswith("ゆき watch")]
        self.assertEqual(texts[line][0], image_basics.CJK_FONT)

    def test_long_names_stay_on_the_picture_and_in_their_column(self):
        for name in (LONG, "Höhenweg " * 12):
            with self.subTest(name=name):
                texts = self.render(name, f"リ{name}", f"コ{name}")

                cut = {text: box for text, (_, box) in texts.items() if "…" in text}
                area, lift, piste = sorted(cut.values(), key=lambda box: (box[1], box[0]))
                self.assertTrue(area[0] >= 84 and area[2] <= 997, area)
                self.assertTrue(lift[0] >= 140 and lift[2] < 520 and piste[0] > 580 and piste[2] <= 997, (lift, piste))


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
                texts = DayPictureFontTests.render(self, name, name, name)
                self.assertLessEqual({shown} if shown else {"Unnamed lift"}, set(texts))
                self.assertFalse([text for text in texts if text.strip() != " ".join(text.split())])
                for model in (Activity, SkiArea):
                    model.objects.all().delete()
