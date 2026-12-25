"""Both share images say where their data comes from."""

from datetime import timedelta
from unittest import mock

from django.contrib.gis.geos import LineString, Point
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from activities.models import Activity, ActivityBadge, Badge, Lap, LiftRide, PisteRide
from activities.tests.test_ski_days import SkiDaysBase
from activities.utils import image_generator
from osm.models import Aerialway, Piste, SkiArea, Way

SENTENCE = "Derived in part from Garmin device-sourced data."
# The head of the day image ends above the map, that of the season image above the descent arrow
DAY_HEAD_END = 330
SEASON_HEAD_END = 390


def drawn_texts(render):
    """Every ``ImageDraw.text`` call made by ``render`` as ((x, y), text, font size)."""
    drawn = []
    real_text = image_generator.ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        drawn.append((xy, text, getattr(kwargs.get("font"), "size", None)))
        return real_text(draw, xy, text, *args, **kwargs)

    with mock.patch.object(image_generator.ImageDraw.ImageDraw, "text", record):
        render()
    return drawn


def below(drawn, y):
    return [call for call in drawn if call[0][1] > y]


class DayImageTests(SkiDaysBase):
    def setUp(self):
        super().setUp()
        # With a track: the placeholder map draws a text of its own
        line = LineString((7.1, 46.5), (7.11, 46.51), srid=4326)
        self.activity = self.add(2026, 1, 10, 9, timezone="Europe/Zurich", geom=line)

    def draw(self, device_name):
        self.activity.device_name = device_name
        return drawn_texts(lambda: image_generator.create_shareable_image(self.activity))

    def assert_head(self, drawn, date_y):
        texts = [text for _, text, _ in drawn]
        self.assertEqual(drawn[texts.index("January 10, 2026")][0], (540, date_y))

    def test_the_device_follows_the_date(self):
        drawn = self.draw("Garmin fēnix 6X")

        texts = [text for _, text, _ in drawn]
        self.assertEqual(texts.count("Garmin fēnix 6X"), 1)
        index = texts.index("January 10, 2026")
        self.assertEqual(drawn[index + 1], ((540, 276), "Garmin fēnix 6X", 32))
        self.assert_head(drawn, 236)

    def test_the_name_as_shown(self):
        for stored, shown in {"garmin edge_530": "Garmin edge 530", "suunto 34": "Suunto"}.items():
            with self.subTest(stored=stored):
                self.assertIn(((540, 276), shown, 32), self.draw(stored))

    def test_no_device(self):
        for stored in (None, "StravaGPX"):
            with self.subTest(stored=stored):
                drawn = self.draw(stored)

                self.assertEqual(
                    [call for call in drawn if call[0][1] < DAY_HEAD_END],
                    [
                        ((540, 60), "Ski day", 60),
                        ((540, 185), "Unknown Area", 28),
                        ((540, 250), "January 10, 2026", 28),
                    ],
                )

    def test_a_long_name_is_cut_to_one_line(self):
        font = image_generator.get_font(32)
        measure = image_generator.ImageDraw.Draw(image_generator.Image.new("RGB", (1, 1)))
        for stored in ("Garmin " + "W" * 248, ("Garmin " + "wide " * 50)[:255]):
            with self.subTest(stored=stored):
                self.assertEqual(len(stored), 255)
                lines = [text for xy, text, _ in self.draw(stored) if xy == (540, 276)]

                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].endswith("…"))
                self.assertNotIn("\n", lines[0])
                self.assertLessEqual(measure.textlength(lines[0], font=font), 960)
                self.assertGreater(measure.textlength(lines[0], font=font), 900)

    def test_nothing_else_moves_in_a_full_image(self):
        when = self.activity.start_time
        lap = Lap.objects.create(
            activity=self.activity,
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
        # Six of each, so each column has its five rows and "Other"
        for index in range(6):
            lift = Aerialway.objects.create(name=f"Lift {index}", aerialway="chair_lift", geom=line)
            LiftRide.objects.create(lap=lap, aerialway=lift, timestamp=when)
            way = Way.objects.create(osm_id=index + 1)
            piste = Piste.objects.create(way=way, name=f"Piste {index}", geom=line)
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=when)

        without, with_device = self.draw(None), self.draw("Garmin fēnix 6X")

        texts = [text for _, text, _ in without]
        self.assertIn("1× Other lifts", texts)
        self.assertIn("1× Other pistes", texts)
        self.assertEqual(below(with_device, DAY_HEAD_END), below(without, DAY_HEAD_END))


class SeasonImageTests(SkiDaysBase):
    def draw(self):
        url = reverse("generate_season_share_image", args=["2025-2026"])
        return drawn_texts(lambda: self.assertEqual(self.client.get(url).status_code, 200))

    def test_one_garmin_day_among_others(self):
        self.add(2026, 1, 10, 9, device_name="suunto 34")
        self.add(2026, 1, 11, 9, device_name="garmin edge_530")
        self.add(2026, 1, 12, 9)

        drawn = self.draw()

        self.assertEqual([call for call in drawn if call[1] == SENTENCE], [((540, 348), SENTENCE, 28)])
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

    def test_nothing_else_moves_in_a_full_image(self):
        for index, rarity in enumerate(("bronze", "silver", "gold", "platinum", "legendary")):
            area = SkiArea.objects.create(name=f"Area {index}", osm_id=index + 1)
            activity = self.add(2026, 1, index + 1, 9, ski_area=area, total_descent=3000 + index)
            badge = Badge.objects.create(
                natural_key=f"COMPLETENESS_{rarity}", name=rarity, description="Test", rarity=rarity
            )
            ActivityBadge.objects.create(activity=activity, badge=badge)
        without = self.draw()
        Activity.objects.update(device_name="Garmin fēnix 6X")

        with_garmin = self.draw()

        self.assertIn("+ 2 more mountains", [text for _, text, _ in without])
        self.assertIn("Legendary", [text for _, text, _ in without])
        self.assertEqual(below(with_garmin, SEASON_HEAD_END), below(without, SEASON_HEAD_END))
        self.assertEqual([call for call in with_garmin if call[1] != SENTENCE], without)
