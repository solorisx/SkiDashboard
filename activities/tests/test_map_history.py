"""A day is matched against the lifts and pistes that existed on it (``osm.history``)."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace
from unittest import mock

from django.contrib.gis.geos import LineString
from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from activities.activity_parser import ActivityParser
from activities.ingest.track import track_to_streams
from activities.models import Activity, LiftRide, PisteRide
from osm import history, topology
from osm.models import Aerialway, Piste, SkiArea, Way, WayNode

from .regression.resort import lonlat
from .test_lift_fallbacks import REPLACED_OSM_ID, REPLACEMENT_OSM_ID, START, FallbackTestCase, track

# The gone rows were last seen in SEEN; the newest import is later than any of the days
SEEN = datetime(2025, 10, 1, 12, 0, tzinfo=timezone.utc)
IMPORT = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
OLD_DAY = START.date()  # 106 days after SEEN
NEW_DAY = (SEEN + timedelta(days=400)).date()

VALLEY, SUMMIT = (0, 0, 1500), (0, 1000, 1900)
# A climb on foot away from every lift: without a turning point there is no run
AWAY = (0, -400, 1560)
UP_AND_DOWN = (VALLEY, SUMMIT, VALLEY, AWAY)
DOWN = (SUMMIT, VALLEY, AWAY)


def down_at(x):
    """``DOWN``, run x m beside the line."""
    return (x, 1000, 1900), (x, 0, 1500), (x, -400, 1560)


class HistoryTestCase(FallbackTestCase):
    def setUp(self):
        super().setUp()
        self.recordings = count(1)
        self.dated = set()
        # Living lifts far away: most lifts have to be of the newest import for any to count as gone
        for i in range(8):
            self.lift(f"far {i}", bottom=(90_000, 100 * i), top=(90_000, 100 * i + 50))

    def gone(self, row, seen=SEEN):
        type(row).objects.filter(pk=row.pk).update(verified_on=seen)
        return row

    def stored(self, row, created):
        self.dated.add((type(row), row.pk))
        type(row).objects.filter(pk=row.pk).update(created_on=created)
        return row

    def import_done(self):
        """Every row that was not marked gone is of the newest import, and stored long ago unless a test dated it."""
        for model in (Aerialway, Piste):
            model.objects.filter(verified_on__isnull=True).update(verified_on=IMPORT)
            dated = [pk for kind, pk in self.dated if kind is model]
            model.objects.exclude(pk__in=dated).update(created_on=SEEN - timedelta(days=900))
        topology.bump()

    def piste(self, name, *corners, kind="downhill", offset=0):
        way = Way.objects.create(osm_id=next(self.osm_ids))
        points = [(x + offset, y) for x, y in corners]
        for sequence, xy in enumerate(points):
            WayNode.objects.create(way=way, node=self.node(xy), sequence=sequence)
        geom = LineString([lonlat(*xy) for xy in points], srid=4326)
        return Piste.objects.create(way=way, geom=geom, name=name, piste_type=kind)

    def recording(self, day, corners, zone="UTC", at=None):
        start = at or datetime.combine(day, START.timetz())
        recorded = track(*corners)
        shift = start - START
        points = [replace(point, time=point.time + shift) for point in recorded.points]
        return replace(recorded, points=points, external_id=str(next(self.recordings)), timezone=zone)

    def strava_import(self, day, corners, parser=None):
        recorded = self.recording(day, corners)
        detail = SimpleNamespace(
            type="AlpineSki",
            name="Day",
            start_date=recorded.start_time,
            start_date_local=recorded.start_time.replace(tzinfo=None),
            timezone="(GMT+00:00) UTC",
            map=SimpleNamespace(summary_polyline=None),
            elapsed_time=int(recorded.duration.total_seconds()),
            moving_time=int(recorded.duration.total_seconds()),
            max_speed=None,
            calories=None,
            average_heartrate=None,
            max_heartrate=None,
            device_name=None,
        )
        return (parser or ActivityParser()).sync_strava_activity(
            self.user,
            recorded.external_id,
            write_back=False,
            prefetched=(detail, track_to_streams(recorded)),
        )

    def parse(self, day, *corners, parser=None, **kwargs):
        return (parser or ActivityParser()).process_track(self.user, self.recording(day, corners, **kwargs))

    def lifts(self, activity):
        rides = LiftRide.objects.filter(lap__activity=activity).order_by("timestamp", "id")
        return [ride.aerialway.name for ride in rides]

    def pistes(self, activity):
        rides = PisteRide.objects.filter(lap__activity=activity).order_by("timestamp", "piste__name")
        return [ride.piste.name for ride in rides]


class LiftTests(HistoryTestCase):
    def test_a_t_bar_replaced_by_a_chair(self):
        self.gone(self.lift("T-bar", kind="t-bar"))
        self.stored(self.lift("Chair", bottom=(20, 0), top=(20, 1000)), SEEN + timedelta(days=200))
        self.import_done()

        # The ride follows the line of the lift that was not there yet, or no longer
        old = self.parse(OLD_DAY, (20, 0, 1500), (20, 500, 1700), SUMMIT, VALLEY, AWAY)
        new = self.parse(NEW_DAY, *UP_AND_DOWN)

        self.assertEqual((self.lifts(old), self.lifts(new)), (["T-bar"], ["Chair"]))

    def test_a_chair_stored_a_week_after_the_t_bar_was_last_seen(self):
        self.gone(self.lift("T-bar", kind="t-bar"))
        self.stored(self.lift("Chair", bottom=(20, 0), top=(20, 1000)), SEEN + timedelta(days=7))
        self.import_done()

        for days, expected in ((6, ["T-bar"]), (7, ["Chair"]), (60, ["Chair"]), (181, ["Chair"])):
            with self.subTest(days=days):
                day = self.parse(SEEN.date() + timedelta(days=days), *UP_AND_DOWN)
                self.assertEqual(self.lifts(day), expected)

    def test_after_a_long_gap_between_imports_the_t_bar_counts_up_to_day_180(self):
        self.gone(self.lift("T-bar", kind="t-bar"))
        self.stored(self.lift("Chair", bottom=(20, 0), top=(20, 1000)), SEEN + timedelta(days=300))
        self.import_done()

        for days, expected in ((180, ["T-bar"]), (181, ["Chair"])):
            with self.subTest(days=days):
                day = self.parse(SEEN.date() + timedelta(days=days), *UP_AND_DOWN)
                self.assertEqual(self.lifts(day), expected)

    def test_a_torn_down_drag_lift(self):
        self.gone(self.lift("Drag", kind="drag_lift"))
        self.import_done()

        old, new = self.parse(OLD_DAY, *UP_AND_DOWN), self.parse(NEW_DAY, *UP_AND_DOWN)

        self.assertEqual((self.lifts(old), self.lifts(new)), (["Drag"], []))

    def test_it_is_found_180_days_after_it_was_last_seen_and_not_181(self):
        self.gone(self.lift("Drag"))
        self.import_done()

        for days, expected in ((180, ["Drag"]), (181, [])):
            with self.subTest(days=days):
                day = self.parse(SEEN.date() + timedelta(days=days), *UP_AND_DOWN)
                self.assertEqual(self.lifts(day), expected)

    def test_the_day_is_the_local_one(self):
        self.gone(self.lift("Drag"))
        self.import_done()
        # 23:30 UTC on the last day of the lift is the next day in Zurich
        at = datetime.combine(SEEN.date() + timedelta(days=180), datetime.min.time(), tzinfo=timezone.utc)

        day = self.parse(None, *UP_AND_DOWN, at=at + timedelta(hours=23, minutes=30), zone="Europe/Zurich")

        self.assertEqual(self.lifts(day), [])

    def test_a_lift_drawn_again_in_the_other_direction_counts_on_all_days(self):
        self.gone(self.lift("former"))
        again = self.lift("drawn again", bottom=(60, 0), top=(60, 1000))
        for way_node in again.way.waynode_set.all():
            WayNode.objects.filter(pk=way_node.pk).update(sequence=1 - way_node.sequence)
        self.stored(again, SEEN + timedelta(days=2))
        self.import_done()

        # The ride follows the former line
        for day in (OLD_DAY, NEW_DAY):
            with self.subTest(day=day):
                self.assertEqual(self.lifts(self.parse(day, *UP_AND_DOWN)), ["drawn again"])

    def test_one_end_more_than_100_m_off_is_another_lift(self):
        self.gone(self.lift("former"))
        self.stored(self.lift("elsewhere", bottom=(20, 0), top=(130, 1000)), SEEN + timedelta(days=2))
        self.import_done()

        self.assertEqual(self.lifts(self.parse(OLD_DAY, *UP_AND_DOWN)), ["former"])

    def test_ends_in_the_next_cell_of_the_search_are_near(self):
        # 20 m apart, on the two sides of 46.51 degrees north, where the search changes cells
        for up, at in (("former", 1100), ("again", 1120)):
            row = self.lift(up, bottom=(0, at), top=(0, at + 900))
            self.gone(row) if up == "former" else self.stored(row, SEEN + timedelta(days=2))
        self.import_done()

        absent = history.absent_lifts(OLD_DAY, (7.0, 46.0, 8.0, 47.0))

        self.assertEqual(list(Aerialway.objects.filter(pk__in=absent).values_list("name", flat=True)), ["former"])

    def test_a_lift_of_an_excluded_type_hides_no_other(self):
        # The import never dates it, so it looks gone before a lift that was stored later
        self.gone(self.lift("material", kind="goods"))
        self.stored(self.lift("chair", bottom=(20, 0), top=(20, 1000)), SEEN + timedelta(days=200))
        self.import_done()

        self.assertEqual(self.lifts(self.parse(OLD_DAY, *UP_AND_DOWN)), ["chair"])

    def test_lifts_first_stored_by_one_import_do_not_replace_each_other(self):
        # An import dated its lifts when it started and stored them after that
        for kind in ("chair_lift", "t-bar"):
            with self.subTest(neighbour=kind):
                LiftRide.objects.all().delete()
                Aerialway.objects.filter(name__in=("gone since", "neighbour")).delete()
                self.stored(self.gone(self.lift("gone since", via=[(0, 500)])), SEEN + timedelta(hours=2))
                other = self.lift("neighbour", bottom=(60, 0), top=(60, 1000), kind=kind)
                self.stored(other, SEEN + timedelta(hours=3))
                self.import_done()

                old = self.parse(OLD_DAY, *UP_AND_DOWN)
                beside = self.parse(OLD_DAY + timedelta(days=1), (60, 0, 1500), (60, 1000, 1900), (60, 0, 1500), AWAY)

                self.assertEqual((self.lifts(old), self.lifts(beside)), (["gone since"], ["neighbour"]))

    def test_of_two_that_were_both_in_the_map_the_ridden_one_is_taken(self):
        self.gone(self.lift("gone since", via=[(0, 500)]))
        other = self.lift("neighbour", bottom=(60, 0), top=(60, 1000))
        self.stored(other, SEEN - timedelta(days=500))
        self.import_done()

        old = self.parse(OLD_DAY, *UP_AND_DOWN)
        beside = self.parse(OLD_DAY + timedelta(days=1), (60, 0, 1500), (60, 1000, 1900), (60, 0, 1500), AWAY)

        self.assertEqual((self.lifts(old), self.lifts(beside)), (["gone since"], ["neighbour"]))

    def test_a_recording_that_starts_at_the_top_of_a_torn_down_lift(self):
        self.gone(self.lift("Drag"))
        self.import_done()

        old, new = self.parse(OLD_DAY, *DOWN), self.parse(NEW_DAY, *DOWN)

        self.assertEqual((self.lifts(old), self.lifts(new)), (["Drag"], []))

    def test_a_station_of_an_absent_lift_does_not_hide_a_lift_without_stations(self):
        self.gone(self.lift("Drag"))
        self.bare_lift("bare", (40, 0), (40, 1000))
        self.import_done()

        day = self.parse(NEW_DAY, *UP_AND_DOWN)

        self.assertEqual(self.lifts(day), ["bare"])

    def test_without_dates_nothing_is_left_out(self):
        self.lift("Drag")
        Aerialway.objects.update(verified_on=None)
        topology.bump()

        self.assertEqual(self.lifts(self.parse(NEW_DAY, *UP_AND_DOWN)), ["Drag"])

    def test_an_import_from_strava(self):
        self.gone(self.lift("Drag"))
        self.import_done()

        for day, expected in ((OLD_DAY, ["Drag"]), (NEW_DAY, [])):
            with self.subTest(day=day):
                self.assertEqual(self.lifts(self.strava_import(day, UP_AND_DOWN)), expected)

    def test_a_lift_drawn_again_does_not_keep_one_of_another_type_away(self):
        # A T-bar drawn again, with a chair stored beside it later: the chair was not put in the T-bar's place
        self.gone(self.lift("former T-bar", kind="t-bar"))
        self.stored(self.lift("T-bar", bottom=(-60, 0), top=(-60, 1000), kind="t-bar"), SEEN + timedelta(days=2))
        self.stored(self.lift("chair", bottom=(60, 0), top=(60, 1000)), SEEN + timedelta(days=200))
        self.import_done()

        day = self.parse(OLD_DAY, (60, 0, 1500), (60, 1000, 1900), (60, 0, 1500), AWAY)

        self.assertEqual(self.lifts(day), ["chair"])

    def test_the_ski_area_is_looked_up_among_all_lifts_after_another_day(self):
        # The area has no outline: it is found by the lift near the start
        lift = self.gone(self.lift("Drag"))
        with mock.patch("osm.models.get_country_code", return_value=None):  # it asks an outside service
            area = SkiArea.objects.create(osm_id=next(self.osm_ids), name="Area")
            area.ways.add(lift.way)
            self.import_done()

            for name, parse in (
                ("file", lambda day, parser: self.parse(day, *UP_AND_DOWN, parser=parser)),
                ("strava", lambda day, parser: self.strava_import(day, UP_AND_DOWN, parser=parser)),
            ):
                with self.subTest(source=name):
                    parser = ActivityParser()
                    parse(NEW_DAY, parser).delete()

                    self.assertEqual(parse(OLD_DAY, parser).ski_area, area)
                    Activity.objects.all().delete()

    def test_a_replacement_that_did_not_exist_is_not_taken(self):
        # A known fault of the map is mended by taking the neighbour of one lift
        original = self.lift("original")
        replacement = self.lift("replacement", bottom=(3000, 0), top=(3000, 1000))
        for lift, osm_id in ((original, REPLACED_OSM_ID), (replacement, REPLACEMENT_OSM_ID)):
            Way.objects.filter(pk=lift.way_id).update(osm_id=osm_id)
        self.gone(replacement)
        self.import_done()

        old, new = self.parse(OLD_DAY, *UP_AND_DOWN), self.parse(NEW_DAY, *UP_AND_DOWN)

        self.assertEqual((self.lifts(old), self.lifts(new)), (["replacement"], ["original"]))


class GraphTests(HistoryTestCase):
    """A ride over two lifts, which takes the graph: the upper one was a T-bar and is a chair now."""

    MID, END = (0, 600), (0, 1400)
    RIDE = ((0, 0, 1500), (0, 1400, 2000), (0, 0, 1500), AWAY)

    def setUp(self):
        super().setUp()
        self.lift("lower", top=self.MID)
        self.gone(self.lift("T-bar", bottom=self.MID, top=self.END, kind="t-bar"))
        chair = self.lift("Chair", bottom=(10, 600), top=(10, 1400))
        self.stored(chair, SEEN + timedelta(days=200))
        self.import_done()

    def test_each_set_of_absent_lifts_has_its_graph(self):
        old, new = self.parse(OLD_DAY, *self.RIDE), self.parse(NEW_DAY, *self.RIDE)

        self.assertEqual(self.lifts(old), ["lower", "T-bar"])
        self.assertEqual(self.lifts(new), ["lower", "Chair"])

    def test_the_same_set_shares_a_graph(self):
        self.parse(OLD_DAY, *self.RIDE)

        with self.assertLogs("core", "INFO") as logs:
            self.parse(OLD_DAY + timedelta(days=1), *self.RIDE)

        messages = [record.getMessage() for record in logs.records]
        self.assertNotIn("Building lift graph", messages)
        self.assertTrue(any(message.startswith("Retrieved nearby cached lift graph") for message in messages))

    def test_a_parser_that_parses_two_days_drops_what_it_held(self):
        parser = ActivityParser()

        old = self.parse(OLD_DAY, *self.RIDE, parser=parser)
        new = self.parse(NEW_DAY, *self.RIDE, parser=parser)

        self.assertEqual((self.lifts(old), self.lifts(new)), (["lower", "T-bar"], ["lower", "Chair"]))


class PisteTests(HistoryTestCase):
    def both_days(self, *corners):
        self.import_done()
        return [self.pistes(self.parse(day, *corners)) for day in (OLD_DAY, NEW_DAY)]

    def test_a_piste_drawn_again_as_two(self):
        self.gone(self.piste("Blue Run", (0, 1000), (0, 0)))
        self.piste("Upper Blue Run", (0, 1000), (0, 500), offset=5)
        self.piste("Lower Blue Run", (0, 500), (0, 0), offset=5)

        for rides in self.both_days(*DOWN):
            self.assertEqual(rides, ["Upper Blue Run", "Lower Blue Run"])

    def test_the_share_of_it_that_lies_on_the_living_ones(self):
        for y, expected in ((500, ["Gone", "Living"]), (350, ["Living"])):
            with self.subTest(living_down_to=y):
                PisteRide.objects.all().delete()
                Piste.objects.all().delete()
                self.gone(self.piste("Gone", (0, 1000), (0, 0)))
                self.piste("Living", (0, 1000), (0, y))
                self.import_done()

                self.assertEqual(sorted(self.pistes(self.parse(OLD_DAY, *DOWN))), expected)

    def test_how_far_beside_it_a_piste_may_be_drawn_again(self):
        longer_ago, one_import, later = -timedelta(days=500), timedelta(hours=2), timedelta(days=2)
        for stored, offset, expected in (
            (later, 30, ["Beside"]),
            (later, 45, ["Beside", "Gone"]),
            (longer_ago, 30, ["Beside", "Gone"]),
            (one_import, 30, ["Beside", "Gone"]),
        ):
            with self.subTest(stored=stored, offset=offset):
                PisteRide.objects.all().delete()
                Piste.objects.all().delete()
                Activity.objects.all().delete()
                self.gone(self.piste("Gone", (0, 1000), (0, 0)))
                self.stored(self.piste("Beside", (0, 1000), (0, 0), offset=offset), SEEN + stored)
                self.import_done()

                # Between the two, so that the run fits both and only the redraw rule decides
                self.assertEqual(sorted(self.pistes(self.parse(OLD_DAY, *down_at(offset / 2)))), expected)

    def test_a_short_piste_is_only_taken_for_drawn_again_close_by(self):
        for length, offset, expected in (
            (132, 30, ["Beside"]),
            (128, 30, ["Beside", "Gone"]),
            (128, 10, ["Beside"]),
        ):
            with self.subTest(length=length, offset=offset):
                PisteRide.objects.all().delete()
                Piste.objects.all().delete()
                Activity.objects.all().delete()
                corners = ((0, 500 + length), (0, 500))
                self.gone(self.piste("Gone", *corners))
                self.stored(self.piste("Beside", *corners, offset=offset), SEEN + timedelta(days=2))
                self.import_done()

                self.assertEqual(sorted(self.pistes(self.parse(OLD_DAY, *down_at(offset / 2)))), expected)

    def test_of_a_gone_and_a_living_one_side_by_side_the_one_under_the_run_is_ridden(self):
        # Too far apart to be the same run drawn again
        self.gone(self.piste("Gone", (0, 1000), (0, 0)))
        self.piste("Living", (0, 1000), (0, 0), offset=40)
        self.import_done()

        for day, x, expected in ((OLD_DAY, 0, ["Gone"]), (OLD_DAY, 40, ["Living"]), (NEW_DAY, 40, ["Living"])):
            with self.subTest(day=day, x=x):
                Activity.objects.all().delete()
                self.assertEqual(self.pistes(self.parse(day, *down_at(x))), expected)

    def test_an_older_and_a_newer_piste_together_cover_it(self):
        self.gone(self.piste("Gone", (0, 1000), (0, 0)))
        self.piste("Upper", (0, 1000), (0, 600), offset=5)
        self.stored(self.piste("Lower", (0, 350), (0, 0), offset=30), SEEN + timedelta(days=2))

        self.assertEqual(self.both_days(*DOWN)[0], ["Upper", "Lower"])

    def test_a_living_one_that_was_not_ridden_does_not_replace_it(self):
        self.gone(self.piste("Gone", (0, 1000), (0, 0)))
        self.piste("Longer", (0, 1000), (0, -1000))  # half of it is ridden

        self.assertEqual(self.both_days(*DOWN)[0], ["Gone"])

    def test_a_living_one_of_another_type_does_not_replace_it(self):
        self.gone(self.piste("Gone", (0, 1000), (0, 0)))
        self.piste("Link", (0, 1000), (0, 0), kind="connection", offset=5)

        self.assertEqual(sorted(self.both_days(*DOWN)[0]), ["Gone", "Link"])

    def test_it_is_found_180_days_after_it_was_last_seen_and_not_181(self):
        self.gone(self.piste("Gone", (0, 1000), (0, 0)))
        self.import_done()

        for days, expected in ((180, ["Gone"]), (181, [])):
            with self.subTest(days=days):
                day = self.parse(SEEN.date() + timedelta(days=days), *DOWN)
                self.assertEqual(self.pistes(day), expected)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class QueryCountTests(HistoryTestCase):
    def test_a_day_without_gone_lifts_nearby_takes_one_query_more(self):
        self.lift("lift")
        self.piste("Run", (0, 1000), (0, 0))
        self.gone(self.lift("gone far away", bottom=(95_000, 0), top=(95_000, 500)))

        def count_day():
            cache.clear()
            topology.bump()
            history.cutoff()  # read once per import of the map, and cached
            with CaptureQueriesContext(connection) as context:
                activity = self.parse(OLD_DAY, *UP_AND_DOWN)
            rides = self.lifts(activity), self.pistes(activity)
            activity.delete()
            return len(context.captured_queries), rides

        # The first parse of a user runs queries of its own
        self.parse(OLD_DAY, *UP_AND_DOWN).delete()
        self.import_done()
        with_history = count_day()
        Aerialway.objects.update(verified_on=None)
        without_history = count_day()

        self.assertEqual(with_history[1], (["lift"], ["Run"]))
        self.assertEqual(without_history[1], with_history[1])
        self.assertEqual(with_history[0], without_history[0] + 1)
