"""Both share images say where their data comes from."""

from unittest import mock

from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image, ImageDraw

from activities.models import Activity
from activities.tests.test_chart_series import utc
from activities.tests.test_ski_days import SkiDaysBase
from activities.utils import image_basics
from osm.models import SkiArea

SENTENCE = "Derived in part from Garmin device-sourced data."


def drawn_texts(render):
    """Every ``ImageDraw.text`` call made by ``render`` as ((x, y), text, font size)."""
    drawn = []
    real_text = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append((xy, text, getattr(kwargs.get("font"), "size", None)))
        return real_text(draw, xy, text, *args, **kwargs)

    with mock.patch.object(ImageDraw.ImageDraw, "text", record):
        render()
    return drawn


class DayImageTests(SkiDaysBase):
    def setUp(self):
        super().setUp()
        line = LineString((7.1, 46.5), (7.11, 46.51), srid=4326)
        values = {"timezone": "Europe/Zurich", "geom": line, "processed_on": utc(2026, 1, 11)}
        self.activity = self.add(2026, 1, 10, 9, **values)
        self.url = reverse("generate_share_image", args=[self.activity.pk])

    def draw(self, device_name):
        Activity.objects.update(device_name=device_name)
        cache.clear()  # the limit
        return drawn_texts(lambda: self.assertEqual(self.client.get(self.url).status_code, 200))

    def test_the_device_follows_the_date_as_shown(self):
        for stored, shown in {
            "Garmin fēnix 6X": "Garmin fēnix 6X",
            "garmin edge_530": "Garmin edge 530",
            "suunto 34": "Suunto",
        }.items():
            with self.subTest(stored=stored):
                drawn = self.draw(stored)
                self.assertEqual(drawn[1], ((84, 262), f"10 Jan 2026 · {shown}", 36))
                self.assertEqual(len([text for _, text, _ in drawn if shown in text]), 1)

    def test_no_device(self):
        for stored in (None, "StravaGPX"):
            with self.subTest(stored=stored):
                self.assertEqual(self.draw(stored)[1], ((84, 262), "10 Jan 2026", 36))

    def test_a_long_name_is_cut_to_one_line(self):
        font = image_basics.get_font(36)
        measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        for stored in ("Garmin " + "W" * 248, ("Garmin " + "wide " * 50)[:255]):
            with self.subTest(stored=stored):
                self.assertEqual(len(stored), 255)
                lines = [text for _, text, _ in self.draw(stored) if "Garmin" in text]

                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].endswith("…"))
                self.assertNotIn("\n", lines[0])
                self.assertLessEqual(measure.textlength(lines[0], font=font), 912)
                self.assertGreater(measure.textlength(lines[0], font=font), 850)

    def test_nothing_else_moves(self):
        without, with_device = self.draw(None), self.draw("Garmin fēnix 6X")

        self.assertGreater(len(without), 5)
        self.assertEqual([*without[:1], *without[2:]], [*with_device[:1], *with_device[2:]])


class SeasonImageTests(SkiDaysBase):
    def draw(self):
        url = reverse("generate_season_share_image", args=["2025-2026"])
        return drawn_texts(lambda: self.assertEqual(self.client.get(url).status_code, 200))

    def test_one_garmin_day_among_others(self):
        self.add(2026, 1, 10, 9, device_name="suunto 34")
        self.add(2026, 1, 11, 9, device_name="garmin edge_530")
        self.add(2026, 1, 12, 9)

        drawn = self.draw()

        self.assertEqual([call for call in drawn if call[1] == SENTENCE], [((84, 1862), SENTENCE, 28)])
        self.assertFalse([text for _, text, _ in drawn if "edge" in text])

    def test_no_garmin_day(self):
        self.add(2026, 1, 10, 9, device_name="suunto 34")
        self.add(2026, 1, 11, 9)
        # Another season of this user, and this season of another user
        self.add(2025, 1, 10, 9, device_name="Garmin fr745")
        other = self.add(2026, 1, 10, 9, device_name="Garmin fr745")
        other.user = self.user.__class__.objects.create_user("other", "other@example.com", "pw")
        other.save()

        self.assertNotIn(SENTENCE, [text for _, text, _ in self.draw()])

    def test_query_count_does_not_grow_with_the_days(self):
        self.add(2026, 1, 1, 9, device_name="suunto 34")
        # The first request also writes the rate limit and session rows
        self.draw()
        with CaptureQueriesContext(connection) as one:
            self.draw()
        for day in range(2, 7):
            self.add(2026, 1, day, 9, device_name="suunto 34")

        with self.assertNumQueries(len(one)):
            self.draw()

    def test_the_line_moves_nothing(self):
        for index in range(7):
            area = SkiArea.objects.create(name=f"Area {index}", osm_id=index + 1)
            self.add(2026, 1, index + 1, 9, ski_area=area, total_descent=3000 + index)
        without = self.draw()
        Activity.objects.update(device_name="Garmin fēnix 6X")

        with_garmin = self.draw()

        self.assertIn("+ 2 more", [text for _, text, _ in without])
        self.assertEqual([call for call in with_garmin if call[1] != SENTENCE], without)
