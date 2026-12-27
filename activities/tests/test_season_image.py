"""The picture of a season: the season page's figures, money only when asked for, nothing that overlaps."""

import io
import os
import struct
import subprocess
import sys
from datetime import date
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.utils import translation
from PIL import Image, ImageDraw

from activities.models import ActivitySource
from activities.utils import image_basics, season_image
from api.tests.test_areas import make_covered_area, make_lift, make_pass, make_piste
from api.tests.test_recap import SEASON, RecapTestCase
from core.languages import KNOWN
from core.models import UserProfile
from core.premium import grant_premium
from core.tests_design_tokens import contrast, lookup, theme_tokens
from core.tests_languages import live_languages
from cost.models import SeasonPass, TicketPrice
from osm.models import Piste

URL = "/activities/insights/{}/share-image/"


def drawn(call):
    """(what ``call`` returns, its ``ImageDraw.text`` calls as (text, box on the image))."""
    texts = []
    real = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        texts.append((text, draw.textbbox(xy, text, font=kwargs["font"], anchor=kwargs["anchor"])))
        return real(draw, xy, text, *args, **kwargs)

    with mock.patch.object(ImageDraw.ImageDraw, "text", record):
        return call(), texts


def overlap(one, other):
    """Whether two boxes do, by at least a pixel: a text can start where the one before it ends."""
    wide = min(one[2], other[2]) - max(one[0], other[0])
    return wide >= 1 and min(one[3], other[3]) > max(one[1], other[1])


def area(name, days=3, lifts=1, pistes=2):
    return {"name": name, "days": days, "new": {"lifts": lifts, "pistes": pistes}}


def figures(areas, pistes=74, lifts=31, days=45, descent=219_060):
    return {"areas": areas, "new": {"pistes": pistes, "lifts": lifts}, "days": days, "descent": descent}


def per_day(amount, from_lowest=False, currency="CHF"):
    return {"per_day": {"amount": Decimal(amount), "currency": currency}, "from_lowest": from_lowest}


def chunks(png):
    """The names of a PNG's chunks."""
    names, at = [], 8
    while at < len(png):
        length, name = struct.unpack(">I4s", png[at : at + 8])
        names.append(name.decode())
        at += length + 12
    return names


# English, German, French
POLAR_SENTENCES = ("With data from Polar.", "Mit Daten von Polar.", "Avec des données de Polar.")
LONG = "Skiarena Überlänge Äußere Höhen – Les Quatre Vallées ünd noch viel länger " * 2


class DrawingTests(SimpleTestCase):
    def render(self, recap, so_far=True, from_garmin=True, from_polar=True, cost=None):
        cost = per_day("41.09", from_lowest=True) if cost is None else cost
        credits = {"from_garmin": from_garmin, "from_polar": from_polar}
        return drawn(lambda: season_image.season_image(SEASON, recap, so_far=so_far, **credits, cost=cost or None))

    def assert_apart(self, texts):
        boxes = [box for _, box in texts]
        for index, (text, box) in enumerate(texts):
            left, top, right, bottom = box
            self.assertTrue(left >= 84 and right <= 997 and top >= 0 and bottom <= 1900, (text, box))
            for other in boxes[index + 1 :]:
                self.assertFalse(overlap(box, other), (text, box, other))

    def test_nothing_overlaps_without_inter(self):
        with mock.patch.object(image_basics, "INTER", ("/nonexistent/a.otf", "/nonexistent/b.otf")):
            self.test_nothing_overlaps()

    def test_nothing_overlaps(self):
        for count in (0, 1, 5, 12):
            for new in ((74, 31), (0, 1), (0, 0), (123456, 98765)):
                for name in ("Alp", LONG):
                    with self.subTest(areas=count, new=new, name=name):
                        areas = [area(f"{name}", days=1234, lifts=999, pistes=999) for _ in range(count)]
                        image, texts = self.render(figures(areas, *new, days=12345, descent=12_345_678))
                        self.assertEqual(image.size, (1080, 1920))
                        self.assert_apart(texts)

    def test_nothing_overlaps_in_any_language(self):
        for language in KNOWN:
            with self.subTest(language=language), translation.override(language):
                self.test_nothing_overlaps()
                self.test_nothing_overlaps_without_inter()

    def test_the_credits(self):
        areas = [area(LONG) for _ in range(12)]
        for language, polar in zip(KNOWN, POLAR_SENTENCES):
            for garmin, from_polar in ((False, False), (True, False), (False, True), (True, True)):
                with self.subTest(language, garmin=garmin, polar=from_polar), translation.override(language):
                    _, texts = self.render(figures(areas), from_garmin=garmin, from_polar=from_polar)
                    self.assert_apart(texts)
                    found = [text for text, _ in texts if text in (season_image.GARMIN_SENTENCE, *POLAR_SENTENCES)]
                    expected = [season_image.GARMIN_SENTENCE] * garmin + [polar] * from_polar
                    self.assertEqual(found, expected)

    def test_german_and_french(self):
        def texts(*args, **kwargs):
            return [text for text, _ in self.render(*args, **kwargs)[1]]

        many = figures([area(f"Area {i}", days=20 - i) for i in range(7)], pistes=3, lifts=1)
        one = figures([area("A", days=1, lifts=1, pistes=0)], pistes=0, lifts=0, days=1)
        for language, all_seven, single in (
            (
                "de",
                ["Saison 2025/26", "bisher", "3 neue Pisten", "1 neue Bahn", "45 Skitage", " in 7 Gebieten", "20 Tage"]
                + ["3 neu", "+ 2 weitere", "Mindestens CHF\u00a041.09 pro Skitag", "219\u202f060 m abwärts"],
                ["1 Skitag", "in 1 Gebiet", "1 Tag", "1 neu", "CHF\u00a01\u202f206 pro Skitag"],
            ),
            (
                "fr",
                ["Saison 2025/26", "jusqu’ici", "3 nouvelles pistes", "1 nouvelle remontée", "45 journées de ski"]
                + [" dans 7 domaines", "20 jours", "3 nouvelles", "+ 2 autres"]
                # Money has a point in French too
                + ["Au moins CHF\u00a041.09 par journée de ski", "219\u202f060 m de descente"],
                ["1 journée de ski", "dans 1 domaine", "1 jour", "1 nouvelle"]
                + ["CHF\u00a01\u202f206 par journée de ski"],
            ),
        ):
            with self.subTest(language), translation.override(language):
                found = texts(many)
                self.assertLessEqual({*all_seven, season_image.GARMIN_SENTENCE}, set(found))
                self.assertLessEqual(set(single), set(texts(one, cost=per_day("1206.00"))))

    def test_none_is_singular_in_french_only(self):
        nothing = figures([], pistes=0, lifts=0, days=0)
        for language, text in (("en", "0 ski days"), ("de", "0 Skitage"), ("fr", "0 journée de ski")):
            with self.subTest(language), translation.override(language):
                self.assertIn(text, [text for text, _ in self.render(nothing)[1]])

    def test_the_yellow_lines_are_of_one_size(self):
        sizes = []
        real = ImageDraw.ImageDraw.text

        def record(draw, xy, text, *args, **kwargs):
            if "nouvelle" in text:
                sizes.append(kwargs["font"].size)
            return real(draw, xy, text, *args, **kwargs)

        with translation.override("fr"), mock.patch.object(ImageDraw.ImageDraw, "text", record):
            season_image.season_image(SEASON, figures([]), so_far=False, from_garmin=False, from_polar=False)
        self.assertEqual(len(sizes), 2)
        self.assertEqual(len(set(sizes)), 1)

    def test_only_names_are_cut(self):
        areas = [area(LONG, days=1234, lifts=999, pistes=999) for _ in range(12)]
        for language in KNOWN:
            with self.subTest(language), translation.override(language):
                _, texts = self.render(figures(areas, 123456, 98765, days=12345, descent=12_345_678))
                cut = [text for text, _ in texts if "…" in text]
                self.assertEqual(len(cut), 5)
                self.assertTrue(all(LONG.startswith(text[:-1]) for text in cut))

    def test_five_areas_and_how_many_more(self):
        areas = [area(f"Area {i}", days=20 - i) for i in range(12)]

        _, texts = self.render(figures(areas))

        texts = [text for text, _ in texts]
        self.assertEqual([text for text in texts if text.startswith("Area ")], [f"Area {i}" for i in range(5)])
        self.assertIn("+ 7 more", texts)
        self.assertNotIn("+ 0 more", [text for text, _ in self.render(figures(areas[:5]))[1]])

    def test_the_bars_are_by_days_in_the_colour_of_ridden(self):
        image, _ = self.render(figures([area("A", days=10), area("B", days=5)], pistes=0, lifts=0))

        ridden = image_basics.hex_to_rgb(season_image.COLOR_RIDDEN)
        empty = image_basics.hex_to_rgb(season_image.COLOR_EMPTY)
        # The first name is at 631 without anything new, then one row every 139
        self.assertEqual([image.getpixel((x, 682)) for x in (90, 990)], [ridden, ridden])
        self.assertEqual([image.getpixel((x, 821)) for x in (500, 580)], [ridden, empty])

    def test_the_colour_of_ridden_is_the_dark_themes_and_stands_out(self):
        tokens = theme_tokens()["dark"]
        self.assertEqual(season_image.COLOR_RIDDEN, lookup("--sl-ridden", tokens))
        # On the picture's dark blue
        self.assertGreaterEqual(contrast(season_image.COLOR_RIDDEN, image_basics.COLOR_BG), 3)

    def test_the_yellow_lines_and_without_them_the_days(self):
        yellow = image_basics.hex_to_rgb(season_image.COLOR_NEW)
        image, texts = self.render(figures([area("A")], pistes=1, lifts=1))
        self.assertEqual(image.getpixel((90, 340)), yellow)
        self.assertEqual(image.getpixel((90, 490)), yellow)
        self.assertLessEqual({"1 new piste", "1 new lift", "45 ski days", " in 1 area"}, {t for t, _ in texts})

        image, texts = self.render(figures([area("A", lifts=0, pistes=0)], pistes=0, lifts=0, days=1))
        self.assertNotIn(yellow, [color for _, color in image.getcolors(1 << 20)])
        sizes = {text: box[3] - box[1] for text, box in texts}
        self.assertGreater(sizes["1 ski day"], 60)
        self.assertIn("in 1 area", sizes)
        self.assertIn("3 days", sizes)
        self.assertFalse([text for text in sizes if "new" in text])

    def test_so_far_only_while_the_season_runs(self):
        for so_far in (True, False):
            texts = [text for text, _ in self.render(figures([]), so_far=so_far)[1]]
            self.assertIn("Season 2025/26", texts)
            self.assertEqual("so far" in texts, so_far)

    def test_money_as_the_app_writes_it(self):
        for cost, line in (
            (per_day("41.09"), "CHF\u00a041.09 a ski day"),
            (per_day("1206.00", currency="EUR"), "EUR\u00a01\u202f206 a ski day"),
            (per_day("50.50", from_lowest=True), "At least CHF\u00a050.50 a ski day"),
        ):
            self.assertIn(line, [text for text, _ in self.render(figures([]), cost=cost)[1]])
        for cost in ({}, {"per_day": None, "from_lowest": False}):
            texts = [text for text, _ in self.render(figures([]), cost=cost)[1]]
            self.assertFalse([text for text in texts if "CHF" in text or "ski day" in text and "a ski" in text])

    def test_a_missing_font_is_logged_once(self):
        image_basics._warn_not_loaded.cache_clear()
        self.addCleanup(image_basics._warn_not_loaded.cache_clear)
        with (
            mock.patch.object(image_basics.ImageFont, "truetype", side_effect=OSError),
            mock.patch.object(image_basics.ImageFont, "load_default"),
        ):
            with self.assertLogs("activities.utils.image_basics", level="WARNING") as logs:
                image_basics.get_font(20, bold=True)
                image_basics.get_font(30, bold=True)
        self.assertEqual(len(logs.output), 2)
        self.assertIn("Inter-Bold.otf", logs.output[0])
        self.assertIn("DejaVuSans-Bold.ttf", logs.output[1])

    def test_the_fonts_are_there(self):
        for bold in (False, True):
            weight = "Bold" if bold else "Regular"
            self.assertEqual(image_basics.get_font(20, bold=bold).getname(), ("Inter", weight))
            with mock.patch.object(image_basics, "INTER", ("/nonexistent/a.otf", "/nonexistent/b.otf")):
                self.assertEqual(image_basics.get_font(20, bold=bold).getname()[0], "DejaVu Sans")

    def test_the_pictures_do_not_load_matplotlib(self):
        code = """
import sys
from datetime import date
import django; django.setup()
from django.urls import get_resolver
get_resolver().url_patterns
import activities.views, api.days, api.recap
from activities.utils.day_image import day_image_bytes
from activities.utils.season_image import season_image_bytes
recap = {"areas": [], "new": {"pistes": 1, "lifts": 0}, "days": 1, "descent": 100}
assert season_image_bytes("2025-2026", recap, so_far=True, from_garmin=True, from_polar=True).read(4) == b"\\x89PNG"
counts = {"lifts": 0, "pistes": 0}
day = {"processed": True, "date": date(2026, 1, 10), "area": None, "device": None, "time_zone": "Europe/Zurich"}
day |= {"new": counts, "new_in_season": counts, "runs": [{"lifts": [], "pistes": []}], "area_lifts": None}
day |= {"descent": 9.0, "distance": None, "longest_run": None, "lift_rides": 0, "season_day": 1}
lines = {"track": [[[9.8, 46.8], [9.9, 46.9]]], "lifts": [], "pistes": []}
assert day_image_bytes(day, lines).read(4) == b"\\x89PNG"
print(sorted(name for name in sys.modules if name.split(".")[0] == "matplotlib"))
"""
        output = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env={**os.environ, "DJANGO_SETTINGS_MODULE": "core.settings"},
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
        self.assertEqual(output.strip().splitlines()[-1], "[]")


class ViewTests(RecapTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()

    def picture(self, season=SEASON, status=200, query=""):
        """(response, texts on the picture)"""
        response, texts = drawn(lambda: self.client.get(URL.format(season) + query))
        self.assertEqual(response.status_code, status, response.content[:200])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        return response, [text for text, _ in texts]

    def skiing(self):
        home, away = make_covered_area("Home"), make_covered_area("Far")
        piste, lift = make_piste(home), make_lift(home)
        Piste.objects.filter(pk=piste.pk).update(name="Blue Run")
        make_pass(self.user, date(2025, 11, 1), date(2026, 4, 30), skiarea=home)
        SeasonPass.objects.update(price="890.00", price_currency="CHF")
        TicketPrice.objects.create(
            skiarea=away,
            price="60.00",
            user=self.user,
            valid_from=date(2020, 1, 1),
            valid_until=date(2030, 1, 1),
        )
        self.skied(home, [lift, piste], 2025, 12, 1, total_descent=4000)
        self.skied(home, [], 2025, 12, 2, total_descent=2000)
        self.skied(away, [], 2025, 12, 3, total_descent=1000)

    def test_the_figures_of_the_season_page(self):
        self.skiing()
        page = self.recap()
        cost = self.client.get("/api/v1/recap/cost", {"season": SEASON}).json()

        _, texts = self.picture(query="?cost=1")

        self.assertEqual((page["new"], page["days"], len(page["areas"])), ({"lifts": 1, "pistes": 1}, 3, 2))
        for text in ("1 new piste", "1 new lift", "3 ski days", " in 2 areas", "Home", "2 days", "2 new", "Far"):
            self.assertIn(text, texts)
        self.assertIn(f"{page['descent']:,.0f} m down".replace(",", "\u202f"), texts)
        self.assertEqual(cost["per_day"], {"amount": "316.67", "currency": "CHF"})
        self.assertIn("CHF\u00a0316.67 a ski day", texts)
        self.assertNotIn("so far", texts)

    def test_in_the_language_of_the_profile(self):
        self.skiing()
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        for language, live, text in (
            ("de", "de,fr", "CHF\u00a0316.67 pro Skitag"),
            ("fr", "de,fr", "CHF\u00a0316.67 par journée de ski"),
            ("fr", "", "CHF\u00a0316.67 a ski day"),
        ):
            UserProfile.objects.filter(pk=profile.pk).update(language=language)
            with self.subTest(language=language, live=live), live_languages(live):
                before = translation.get_language()
                response, texts = self.picture(query="?cost=1")
                self.assertIn(text, texts)
                self.assertEqual(translation.get_language(), before)
                self.assertIn(f"slopelog_season_{SEASON}_summary.png", response["Content-Disposition"])

    def test_no_money_without_the_switch(self):
        self.skiing()
        _, with_cost = self.picture(query="?cost=1")
        self.assertTrue([text for text in with_cost if "CHF" in text])

        for query in ("", "?cost=0", "?cost=true", "?cost="):
            with self.subTest(query=query), mock.patch("api.recap.cost") as cost:
                response, texts = self.picture(query=query)
                cost.assert_not_called()
                self.assertFalse([text for text in texts if "CHF" in text or "a ski day" in text])

    def test_the_file_says_nothing_of_the_user_or_the_money(self):
        self.skiing()
        names = set()
        for query in ("", "?cost=1"):
            response, _ = self.picture(query=query)
            names.add(response["Content-Disposition"])
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(set(chunks(response.content)), {"IHDR", "IDAT", "IEND"})
            self.assertEqual(Image.open(io.BytesIO(response.content)).info, {})
        self.assertEqual(names, {f'attachment; filename="slopelog_season_{SEASON}_summary.png"'})

    def test_no_name_of_the_user_and_no_date_of_a_day(self):
        self.user.first_name, self.user.last_name = "Firstname", "Lastname"
        self.user.save()
        self.skiing()

        _, texts = self.picture(query="?cost=1")

        for part in ("Firstname", "Lastname", "Dec", "2025-12", "Blue Run"):
            self.assertFalse([text for text in texts if part in text], part)

    def test_only_the_users_own_season(self):
        self.skiing()
        area_of_another = make_covered_area("Elsewhere")
        self.day(2025, 12, 5, user=self.other, ski_area=area_of_another, device_name="Garmin fr745")
        self.day(2025, 1, 5, device_name="Garmin fr745", descent=50_000)  # another season

        _, texts = self.picture()

        self.assertIn("3 ski days", texts)
        self.assertNotIn("Elsewhere", texts)
        self.assertIn("7\u202f000 m down", texts)
        self.assertNotIn(season_image.GARMIN_SENTENCE, texts)

    def polar_day(self, *when, canonical=True, user=None, **fields):
        day = self.day(*when, user=user or self.user, **fields)
        ActivitySource.objects.create(
            activity=day, user=day.user, provider="polar", external_id=str(day.pk), canonical=canonical
        )
        return day

    def test_polar_is_credited_for_a_day_of_the_season_that_comes_from_there(self):
        attached = self.polar_day(2025, 12, 1, canonical=False)
        ActivitySource.objects.create(
            activity=attached, user=self.user, provider="strava", external_id="1", canonical=True
        )
        self.polar_day(2025, 1, 5)  # another season
        self.polar_day(2025, 12, 5, user=self.other)
        self.day(2025, 12, 6, device_name="Polar Vantage V2")  # from a file
        self.assertNotIn(POLAR_SENTENCES[0], self.picture()[1])

        self.polar_day(2025, 12, 7)
        texts = self.picture()[1]
        self.assertIn(POLAR_SENTENCES[0], texts)
        self.assertNotIn(season_image.GARMIN_SENTENCE, texts)

        self.day(2025, 12, 8, device_name="Garmin fr745")
        texts = self.picture()[1]
        self.assertLessEqual({season_image.GARMIN_SENTENCE, POLAR_SENTENCES[0]}, set(texts))

    def test_the_running_season_is_so_far(self):
        self.day(2026, 12, 1)

        self.assertIn("so far", self.picture("2026-2027")[1])

    def test_a_season_without_a_day(self):
        _, texts = self.picture()

        self.assertIn("0 ski days", texts)

    def test_signed_in_only(self):
        self.client.logout()

        response = self.client.get(URL.format(SEASON))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    @override_settings(PREMIUM_ENABLED=True)
    def test_the_plan_of_the_season_page(self):
        response, texts = self.picture(status=403)
        self.assertEqual(texts, [])
        self.picture("2026-2027")

        grant_premium(self.user, source="test")
        self.picture()

    def test_the_tenth_is_the_last_and_the_answer_says_when(self):
        for _ in range(10):
            self.picture()

        response, _ = self.picture(status=429)

        self.assertGreater(int(response["Retry-After"]), 0)

    def test_an_error_is_logged_without_details(self):
        with mock.patch("api.recap.recap", side_effect=ValueError("secret detail")):
            with self.assertLogs("activities.views.insights", level="ERROR") as logs:
                self.picture(status=500)

        self.assertNotIn("secret detail", "".join(logs.output))

    def test_whose_picture_it_is(self):
        self.assertEqual(self.picture()[0]["X-Slopelog-User"], str(self.user.pk))
