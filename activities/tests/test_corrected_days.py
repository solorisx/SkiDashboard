"""The reprocess campaign matches the pistes of manually corrected days again and leaves the rest alone."""

from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point
from django.core import mail
from django.test import TransactionTestCase
from django.utils import timezone as django_timezone

from activities import corrected_days, ride_edits
from activities.activity_parser import ActivityParser
from activities.models import Activity, Lap, LiftRide, PisteRide, RideCorrection
from osm.models import Piste, Way
from core.tests_account_deletion import Worker, after, blocked_backends

from .regression.resort import lonlat
from .test_map_history import HistoryTestCase, IMPORT, SEEN
from .test_piste_matching import along

START = datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc)
PARSED = datetime(2026, 2, 1, tzinfo=timezone.utc)
MARKER = datetime(2026, 6, 1, tzinfo=timezone.utc)
Kind = RideCorrection.Kind


class DayMixin:
    """A corrected day of stored runs, made by hand."""

    def day(self, **fields):
        self.numbers = count(1)
        return Activity.objects.create(
            user=self.user,
            name="Day",
            timestamp=START,
            start_time=START,
            timezone="UTC",
            total_elapsed_time=timedelta(hours=2),
            total_timer_time=timedelta(hours=2),
            total_distance=1000,
            start_position=Point(*lonlat(0, 1000), srid=4326),
            processed_on=PARSED,
            **{"manually_modified": True, **fields},
        )

    def run_(self, activity, start=(0, 1000), end=(0, 0), stored=True, climbs=False):
        """A lap from ``start`` to ``end``, which takes 100 s; its stored line stops one sample short."""
        number = next(self.numbers)
        points = [lonlat(*point) for point in along(start, end)]
        began = START + timedelta(minutes=10 * number)
        return Lap.objects.create(
            activity=activity,
            lap_index=number,
            geom=LineString(points[:-1], srid=4326) if stored else None,
            timestamp=began,
            start_time=began,
            total_elapsed_time=timedelta(seconds=100),
            total_timer_time=timedelta(seconds=100),
            total_distance=1000,
            total_ascent=300.0 if climbs else 0.0,
            total_descent=0.0 if climbs else 300.0,
            start_position=Point(*points[0], srid=4326),
            end_position=Point(*points[-1], srid=4326),
        )

    def ridden(self, lap, piste, seconds=7):
        return PisteRide.objects.create(lap=lap, piste=piste, timestamp=lap.start_time + timedelta(seconds=seconds))

    def rides(self, lap):
        rows = PisteRide.objects.filter(lap=lap).order_by("timestamp", "id")
        return [ride.piste.name for ride in rows]

    def correction(self, activity, kind, before=None, after_=None, version=None):
        def state(lap):
            return None if lap is None else {"piste": 1, "lap_index": lap.lap_index}

        return RideCorrection.objects.create(
            activity=activity,
            kind=kind,
            ride_id=1,
            before=state(before),
            after=state(after_),
            activity_version=activity.version if version is None else version,
        )

    def reprocess(self, activity):
        with patch("activities.tasks.refresh_badges_task.delay"), self.captureOnCommit():
            return corrected_days.reprocess(activity.pk, MARKER)


class CorrectedDayTests(DayMixin, HistoryTestCase):
    def captureOnCommit(self):
        return self.captureOnCommitCallbacks(execute=True)

    def test_pistes_are_matched_again(self):
        top = self.piste("Top", (0, 1000), (0, 600))
        self.piste("Bottom", (0, 500), (0, 0))
        far = self.piste("Far", (300, 1000), (300, 0))
        self.import_done()
        activity = self.day()
        lap = self.run_(activity)
        held = self.ridden(lap, top)
        self.ridden(lap, far)

        self.assertTrue(self.reprocess(activity))

        self.assertEqual(self.rides(lap), ["Top", "Bottom"])
        kept, added = PisteRide.objects.filter(lap=lap).order_by("timestamp")
        self.assertEqual((kept.pk, kept.timestamp), (held.pk, held.timestamp))
        # The run is within 50 m of Bottom from 45 % of its way on
        self.assertAlmostEqual((added.timestamp - lap.start_time).total_seconds(), 45, delta=3)

    def short_line(self, activity, stops_at=60):
        """A run from y = 200 to 0 whose stored line ends ``stops_at`` m before its last sample."""
        lap = self.run_(activity, start=(0, 200))
        line = LineString([lonlat(0, y) for y in range(200, stops_at - 1, -20)], srid=4326)
        Lap.objects.filter(pk=lap.pk).update(geom=line)
        lap.refresh_from_db()
        return lap

    def test_the_end_of_the_run_counts_for_following_a_piste(self):
        # The stored line covers 90 % of it but goes along only 40 %
        self.piste("End", (0, 100), (0, 0))
        self.import_done()
        activity = self.day()
        lap = self.short_line(activity)
        self.reprocess(activity)
        self.assertEqual(self.rides(lap), ["End"])

    def test_the_result_is_that_of_a_fresh_parse(self):
        self.piste("End", (0, 100), (0, 0))
        # The stored line covers only 75 % of it, the whole run all of it
        self.piste("Last", (0, 40), (0, 0))
        self.import_done()
        activity = self.day()
        lap = self.short_line(activity)
        points = along((0, 200), (0, 0))
        Lap.objects.filter(pk=lap.pk).update(start_index_stream=0, end_index_stream=len(points) - 1)
        streams = {
            "time": SimpleNamespace(data=[2 * i for i in range(len(points))]),
            "latlng": SimpleNamespace(data=[list(reversed(lonlat(*point))) for point in points]),
        }
        ActivityParser()._process_piste_rides(activity, streams)
        fresh = self.rides(lap)
        PisteRide.objects.all().delete()

        self.reprocess(activity)

        self.assertEqual((fresh, self.rides(lap)), (["End"], ["End"]))

    def test_a_run_on_which_a_person_changed_a_piste_stays_as_it_is(self):
        self.piste("Blue", (0, 1000), (0, 0))
        far = self.piste("Far", (300, 1000), (300, 0))
        self.import_done()
        for kind, before, after_ in (
            (Kind.PISTE_DELETE, True, False),
            (Kind.PISTE_ADD, False, True),
            (Kind.PISTE_EDIT, True, True),
        ):
            with self.subTest(kind=kind):
                activity = self.day()
                touched, other = self.run_(activity), self.run_(activity)
                for lap in (touched, other):
                    self.ridden(lap, far)
                self.correction(activity, kind, touched if before else None, touched if after_ else None)
                rows = list(PisteRide.objects.filter(lap=touched).values())

                self.reprocess(activity)

                self.assertEqual(list(PisteRide.objects.filter(lap=touched).values()), rows)
                self.assertEqual(self.rides(other), ["Blue"])

    def test_other_corrections_and_those_of_an_older_parse_protect_nothing(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.import_done()
        activity = self.day(version=2)
        first, second = self.run_(activity), self.run_(activity)
        self.correction(activity, Kind.LIFT_EDIT, first, first)
        self.correction(activity, Kind.PISTE_DELETE, before=second, version=1)

        self.reprocess(activity)

        self.assertEqual((self.rides(first), self.rides(second)), (["Blue"], ["Blue"]))

    def test_runs_lifts_version_and_log_stay(self):
        self.piste("Blue", (0, 1000), (0, 0))
        lift = self.lift("Chair")
        self.import_done()
        activity = self.day(version=3, num_lift_rides=1)
        lap = self.run_(activity)
        LiftRide.objects.create(
            lap=self.run_(activity, (0, 0), (0, 1000), climbs=True), aerialway=lift, timestamp=START
        )
        self.correction(activity, Kind.LIFT_ADD, after_=lap)

        def stored():
            return [list(model.objects.order_by("pk").values()) for model in (Lap, LiftRide, RideCorrection)]

        before = stored()
        self.reprocess(activity)

        self.assertEqual(stored(), before)
        activity.refresh_from_db()
        self.assertEqual((activity.version, activity.manually_modified, activity.num_lift_rides), (3, True, 1))
        self.assertGreater(activity.processed_on, MARKER)
        self.assertEqual(self.rides(lap), ["Blue"])

    def redrawn(self, kind="chair_lift", top=(10, 1000)):
        """A day with a ride on a gone lift, beside which a newer one was drawn."""
        old = self.gone(self.lift("Old", bottom=(0, 0), top=(0, 1000)))
        new = self.stored(self.lift("New", kind=kind, bottom=(10, 0), top=top), SEEN + timedelta(days=200))
        self.import_done()
        activity = self.day()
        lap = self.run_(activity, (0, 0), (0, 1000), climbs=True)
        ride = LiftRide.objects.create(lap=lap, aerialway=old, uphill=True, timestamp=START)
        return activity, ride, old, new

    def test_a_ride_on_a_redrawn_lift_moves(self):
        activity, ride, _, new = self.redrawn()
        self.reprocess(activity)
        moved = LiftRide.objects.get()
        self.assertEqual((moved.pk, moved.aerialway, moved.timestamp, moved.uphill), (ride.pk, new, START, True))

    def test_another_type_or_an_end_150_m_away_is_no_redrawing(self):
        for name, case in (("type", {"kind": "gondola"}), ("end", {"top": (150, 1000)})):
            with self.subTest(name):
                activity, _, old, new = self.redrawn(**case)
                self.reprocess(activity)
                self.assertEqual(LiftRide.objects.get(lap__activity=activity).aerialway, old)

    def test_of_several_new_lifts_the_one_with_the_same_name(self):
        for names, expected in ((("Other", "Old"), "Old"), (("Other", "Third"), None), (("Old", "Old"), None)):
            with self.subTest(names=names):
                LiftRide.objects.all().delete()
                activity, _, old, first = self.redrawn()
                type(first).objects.filter(pk=first.pk).update(name=names[0])
                second = self.stored(self.lift("x", bottom=(20, 0), top=(20, 1000)), SEEN + timedelta(days=200))
                type(second).objects.filter(pk=second.pk).update(name=names[1], verified_on=IMPORT)

                self.reprocess(activity)

                found = LiftRide.objects.get().aerialway
                self.assertEqual(found.name if found.pk != old.pk else None, expected)
                type(first).objects.filter(pk__in=[old.pk, first.pk, second.pk]).update(verified_on=None)
                LiftRide.objects.all().delete()
                type(first).objects.filter(pk__in=[old.pk, first.pk, second.pk]).delete()

    def test_a_run_without_a_line_keeps_its_rides(self):
        self.piste("Blue", (0, 1000), (0, 0))
        far = self.piste("Far", (300, 1000), (300, 0))
        self.import_done()
        activity = self.day()
        lap = self.run_(activity, stored=False)
        self.ridden(lap, far)
        self.reprocess(activity)
        self.assertEqual(self.rides(lap), ["Far"])

    def test_a_run_whose_stored_points_are_all_at_one_place_counts_as_without_a_line(self):
        self.piste("Blue", (0, 1000), (0, 0))
        far = self.piste("Far", (300, 1000), (300, 0))
        self.import_done()
        activity = self.day()
        still, other = self.run_(activity), self.run_(activity)
        place = lonlat(0, 1000)
        Lap.objects.filter(pk=still.pk).update(
            geom=LineString([place, place], srid=4326), end_position=Point(*place, srid=4326)
        )
        self.ridden(still, far)

        self.assertTrue(self.reprocess(activity))

        self.assertEqual((self.rides(still), self.rides(other)), (["Far"], ["Blue"]))

    def test_a_second_run_changes_nothing(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.import_done()
        activity = self.day()
        lap = self.run_(activity)
        self.assertTrue(self.reprocess(activity))
        rows = list(PisteRide.objects.values())

        self.assertFalse(self.reprocess(activity))  # processed after the marker
        Activity.objects.filter(pk=activity.pk).update(processed_on=PARSED)
        self.assertTrue(self.reprocess(activity))

        self.assertEqual(list(PisteRide.objects.values()), rows)
        self.assertEqual(self.rides(lap), ["Blue"])

    def test_a_day_that_is_not_corrected_or_gone_is_left_alone(self):
        activity = self.day(manually_modified=False)
        self.assertFalse(self.reprocess(activity))
        self.assertFalse(corrected_days.reprocess(10**9, MARKER))
        activity.refresh_from_db()
        self.assertEqual((activity.processed_on, activity.manually_modified), (PARSED, False))

    def test_no_call_to_strava_and_no_mail(self):
        self.piste("Blue", (0, 1000), (0, 0))
        self.import_done()
        activity = self.day(strava_id=5)
        self.run_(activity)
        with patch("activities.strava_interface.load_activity") as detail:
            with patch("activities.activity_parser.update_activity_description") as write:
                with patch("activities.tasks.send_activity_summary_email_task.delay") as summary:
                    self.reprocess(activity)
        for call in (detail, write, summary):
            call.assert_not_called()
        self.assertEqual(mail.outbox, [])


class CorrectionAtOnceTests(DayMixin, TransactionTestCase):
    def captureOnCommit(self):
        return patch("activities.tasks.recalculate_completeness_task.delay")  # autocommit: nothing to capture

    def setUp(self):
        self.user = User.objects.create_user("skier", "skier@example.com")
        points = [lonlat(0, y) for y in (1000, 0)]
        piste = Piste.objects.create(
            way=Way.objects.create(osm_id=1), name="Blue", piste_type="downhill", geom=LineString(points, srid=4326)
        )
        self.activity = self.day()
        self.lap = self.run_(self.activity)
        self.ride = self.ridden(self.lap, piste)
        patcher = patch("activities.tasks.refresh_badges_task.delay")
        patcher.start()
        self.addCleanup(patcher.stop)

    def person(self):
        ride_edits.delete_piste_ride(self.user, self.activity.pk, self.ride.pk)

    def campaign(self):
        corrected_days.reprocess(self.activity.pk, django_timezone.now())

    def overlap(self, first, second):
        """Run ``second`` while ``first`` pauses; returns whether it had to wait. The person's piste stays removed."""
        first.thread.start()
        try:
            self.assertTrue(first.paused.wait(15), f"never reached the pause: {first.error!r}")
            second.thread.start()
            second.thread.join(1)
            waited = second.thread.is_alive() and blocked_backends()
        finally:
            first.release.set()
        for worker in (first, second):
            worker.thread.join(40)
            self.assertFalse(worker.thread.is_alive(), "a thread hangs")
        self.assertEqual([first.error, second.error], [None, None])
        self.assertEqual(self.rides(self.lap), [])
        return waited

    def test_the_campaign_waits_for_a_correction(self):
        person = Worker(self.person, after('"activities_activity"', "FOR NO KEY UPDATE"))
        self.assertTrue(self.overlap(person, Worker(self.campaign)))

    def test_a_correction_waits_for_the_campaign(self):
        campaign = Worker(self.campaign, after('FROM "activities_ridecorrection"'))
        self.assertTrue(self.overlap(campaign, Worker(self.person)))
