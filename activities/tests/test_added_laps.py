"""A lift that the user added for after a recording's end, and the other recordings of the day (planning #617)."""

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from activities import ride_edits
from activities.added_laps import lap_keys
from activities.models import Activity, Lap, LiftRide, RideCorrection
from osm.models import Aerialway

from .test_day_edges import AWAY, SUMMIT, VALLEY, EdgeTestCase
from .test_lift_fallbacks import START


class LapKeyTests(SimpleTestCase):
    def test_rides_of_one_minute_outside_the_run_with_an_added_piste(self):
        def at(minute, second=0):
            return datetime(2026, 1, 15, 9, minute, second, tzinfo=timezone.utc)

        def ride(timestamp, lap=1, end=at(10)):
            return lap, at(5), end, timedelta(minutes=5), timestamp

        lifts = [ride(at(3)), ride(at(3, 20)), ride(at(4)), ride(at(7)), ride(at(12)), ride(at(3), lap=2)]
        pistes = [(*ride(at(3, 40)), True), (*ride(at(5)), True), (*ride(at(10)), True)]
        pistes += [(*ride(at(12, 30), end=None), True), (*ride(at(3), lap=2), False)]

        keys = lap_keys(lifts, pistes)

        self.assertEqual(keys[0], [(1, at(3)), (1, at(3)), 1, 1, (1, at(12)), 2])
        self.assertEqual(keys[1], [(1, at(3)), 1, 1, (1, at(12)), 2])

    def test_a_minute_that_the_run_takes_part_of_is_the_runs(self):
        def at(minute, second=0):
            return datetime(2026, 1, 15, 9, minute, second, tzinfo=timezone.utc)

        def ride(timestamp):
            return 1, at(5, 30), at(10, 30), timedelta(minutes=5), timestamp, True

        pistes = [ride(at(5, 10)), ride(at(10, 40)), ride(at(4, 59)), ride(at(11))]

        self.assertEqual(lap_keys((), pistes)[1], [1, 1, (1, at(4)), (1, at(11))])


class AddedLiftAfterTheEndTests(EdgeTestCase):
    """An earlier recording, from 06:00 to 06:30 with a run to 06:10. The one parsed begins at the top at 08:00."""

    def setUp(self):
        super().setUp()
        self.lift("lift")
        self.lift("elsewhere", bottom=(900, 0), top=(900, 1000))

    def earlier(self, recorded=None, stamped=timedelta(minutes=10)):
        """``recorded``: the lift that the recording holds, ``stamped`` after its start."""
        start = START - timedelta(hours=2)
        activity = Activity.objects.create(
            user=self.user,
            name="Earlier",
            timestamp=start,
            start_time=start,
            timezone="UTC",
            total_elapsed_time=timedelta(minutes=30),
            total_timer_time=timedelta(minutes=30),
            total_distance=0,
            start_position="SRID=4326;POINT(7.5 46.5)",
            geom="SRID=4326;LINESTRING(7.5 46.5, 7.5 46.5)",
            processed_on=START,
            sport_profile_name="AlpineSki",
        )
        Activity.objects.filter(pk=activity.pk).update(geom=self.line_to_the_top())
        lap = Lap.objects.create(
            activity=activity,
            lap_index=1,
            timestamp=start,
            start_time=start,
            end_time=start + timedelta(minutes=10),
            start_position="SRID=4326;POINT(7.5 46.5)",
            end_position="SRID=4326;POINT(7.5 46.5)",
            total_elapsed_time=timedelta(minutes=10),
            total_timer_time=timedelta(minutes=10),
            total_distance=0,
        )
        if recorded:
            lift = Aerialway.objects.get(name=recorded)
            LiftRide.objects.create(lap=lap, aerialway=lift, uphill=True, timestamp=start + stamped)
        return activity

    def line_to_the_top(self):
        from django.contrib.gis.geos import LineString

        from .regression.resort import lonlat

        return LineString(lonlat(0, 0), lonlat(0, 1000), srid=4326)

    def add_by_hand(self, activity, name):
        """A lift for 07:40, after the recording's end, as ``POST /days/{id}/laps`` stores it."""
        lift = Aerialway.objects.get(name=name)
        time_of_day = (START - timedelta(minutes=20)).time()
        ride_edits.add_lap(self.user, activity.pk, [lift], [], time_of_day, ride_edits.revision(activity))

    def parsed(self):
        """The lifts of the last run of a day that starts at the top of "lift"."""
        return self.day_of(SUMMIT, VALLEY, AWAY)[-1]

    def test_the_same_lift_does_not_take_the_ride_of_the_later_recording(self):
        self.add_by_hand(self.earlier(), "lift")

        self.assertEqual(self.parsed(), ["lift"])
        self.assertEqual(LiftRide.objects.filter(lap__activity__name="Earlier").count(), 1)

    def test_another_lift_does_not_hide_the_recorded_one(self):
        self.add_by_hand(self.earlier(recorded="lift"), "elsewhere")

        self.assertEqual(self.parsed(), [])

    def test_a_recorded_ride_stamped_past_the_end_counts_as_before(self):
        self.earlier(recorded="lift", stamped=timedelta(minutes=30, seconds=642))

        self.assertEqual(self.parsed(), [])

    def test_a_lift_edited_to_after_the_end_counts_as_before(self):
        activity = self.earlier(recorded="lift", stamped=timedelta(minutes=45))
        ride = LiftRide.objects.get(lap__activity=activity)
        RideCorrection.objects.create(activity=activity, kind="lift_edit", ride_id=ride.pk, activity_version=1)

        self.assertEqual(self.parsed(), [])

    def test_a_lift_added_within_the_recording_counts_as_before(self):
        activity = self.earlier(recorded="lift", stamped=timedelta(minutes=10))
        ride = LiftRide.objects.get(lap__activity=activity)
        RideCorrection.objects.create(activity=activity, kind="lift_add", ride_id=ride.pk, activity_version=1)

        self.assertEqual(self.parsed(), [])

    def test_the_mirror_case_a_lift_added_before_the_start_of_the_later_recording(self):
        """The earlier recording is parsed second: its own ride after its last run stays."""
        start = START + timedelta(hours=2)
        later = self.earlier()
        Activity.objects.filter(pk=later.pk).update(timestamp=start, start_time=start)
        Lap.objects.filter(activity=later).update(start_time=start, end_time=start + timedelta(minutes=10))
        ride_edits.add_lap(
            self.user,
            later.pk,
            [Aerialway.objects.get(name="lift")],
            [],
            (start - timedelta(minutes=20)).time(),
            ride_edits.revision(Activity.objects.get(pk=later.pk)),
        )

        found = self.day_of(SUMMIT, VALLEY, SUMMIT)

        self.assertEqual(found[-1], ["lift", "lift"])
        self.assertEqual(LiftRide.objects.filter(lap__activity=later).count(), 1)
