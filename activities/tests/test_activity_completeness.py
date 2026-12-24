"""The batch path (activity list) and the single path (activity page) must agree, and never exceed 100 %."""

import random
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Lap, LiftRide, PisteRide
from activities.tests.helpers import make_activity, make_lift_ride
from activities.utils import completeness
from osm.models import Aerialway, Piste, SkiArea, Way

WHEN = datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc)
DAY = timedelta(days=1)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "activity-completeness"}}


@override_settings(CACHES=LOCMEM)
class ActivityCompletenessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        ways = [Way.objects.create(osm_id=100 + n) for n in range(5)]
        self.area.ways.add(*ways)
        self.l1, self.l2, self.l3 = (
            Aerialway.objects.create(aerialway=kind, name=name, way=way)
            for (kind, name), way in zip((("chair_lift", "L1"), ("gondola", "L2"), ("magic_carpet", "L3")), ways)
        )
        self.inside = Piste.objects.create(piste_type="downhill", name="Inside", way=ways[3])
        self.outside = Piste.objects.create(piste_type="downhill", name="Outside", way=ways[4])
        Piste.objects.filter(pk__in=[self.inside.pk, self.outside.pk]).update(length=500)

        for name, value in (
            ("get_available_lifts_in_ski_area", Aerialway.objects.filter(pk__in=[self.l1.pk, self.l2.pk])),
            ("get_available_pistes_in_ski_area", Piste.objects.filter(pk=self.inside.pk)),
        ):
            patcher = mock.patch.object(completeness, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.strava_id = 0

    def _activity(self, day, lifts=()):
        self.strava_id += 1
        activity = make_activity(self.user, WHEN + day * DAY, self.strava_id)
        activity.ski_area = self.area
        activity.save()
        for lift in lifts:
            make_lift_ride(activity, lift, activity.start_time)
        return activity

    def _single(self, activity):
        cache.clear()
        return completeness.calculate_activity_completeness(activity)

    def _batch(self, *activities):
        cache.clear()
        return completeness.calculate_batch_activity_completeness(list(activities), self.user)

    def test_single_and_batch_agree(self):
        a = self._activity(0, [self.l1])
        b = self._activity(1, [self.l1, self.l2, self.l3])

        single_a, single_b = self._single(a), self._single(b)

        self.assertEqual(self._batch(a, b), {str(a.id): single_a, str(b.id): single_b})
        self.assertEqual(self._batch(b, a), {str(a.id): single_a, str(b.id): single_b})
        self.assertEqual(self._batch(b), {str(b.id): single_b})

    def test_only_available_lifts_count(self):
        self._activity(0, [self.l1])
        b = self._activity(1, [self.l1, self.l2, self.l3])

        for result in (self._single(b), self._batch(b)[str(b.id)]):
            self.assertEqual(result["lifts_used_today"], 2)
            self.assertEqual(result["new_lifts_discovered"], 1)
            self.assertEqual(result["daily_completion_percentage"], 100.0)

    def test_lift_ridden_on_an_earlier_card_of_the_page_is_not_new(self):
        a = self._activity(0, [self.l1])
        b = self._activity(1, [self.l1])

        results = self._batch(a, b)

        self.assertEqual(results[str(a.id)]["new_lifts_discovered"], 1)
        self.assertEqual(results[str(b.id)]["new_lifts_discovered"], 0)

    def test_batch_matches_single_for_random_rides(self):
        lifts = [self.l1, self.l2, self.l3]
        activities = [self._activity(day) for day in range(3)]
        rng = random.Random(157)
        for round_number in range(8):
            LiftRide.objects.all().delete()
            Lap.objects.all().delete()
            for activity in activities:
                for lift in rng.sample(lifts, rng.randint(0, len(lifts))):
                    make_lift_ride(activity, lift, activity.start_time)

            expected = {str(activity.id): self._single(activity) for activity in activities}

            with self.subTest(round=round_number):
                self.assertEqual(self._batch(*activities), expected)

    def test_batch_query_count_does_not_grow_with_activities(self):
        activities = [self._activity(day, [self.l1]) for day in range(5)]
        with CaptureQueriesContext(connection) as one_activity:
            self._batch(activities[0])

        with self.assertNumQueries(len(one_activity)):
            self._batch(*activities)

    def test_piste_outside_the_area_does_not_count(self):
        activity = self._activity(0, [self.l1])
        lap = Lap.objects.get(activity=activity)
        for piste in (self.inside, self.outside):
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=activity.start_time)

        result = completeness.calculate_activity_piste_completeness(activity)

        self.assertEqual(result["distance_skied_today"], 500)
        self.assertEqual(result["new_distance_discovered"], 500)
        self.assertEqual(result["daily_completion_percentage"], 100.0)

    def test_new_pistes_count_only_available_pistes(self):
        activity = self._activity(0, [self.l1])
        lap = Lap.objects.get(activity=activity)
        for piste in (self.inside, self.outside):
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=activity.start_time)

        result = completeness.calculate_activity_piste_completeness(activity)

        self.assertEqual(result["new_pistes_discovered"], 1)

    def test_pistes_without_a_name_or_number_are_never_new(self):
        activity = self._activity(0, [self.l1])
        lap = Lap.objects.get(activity=activity)
        for piste in (self.inside, self.outside):
            PisteRide.objects.create(lap=lap, piste=piste, timestamp=activity.start_time)
        both = Piste.objects.filter(pk__in=[self.inside.pk, self.outside.pk])

        for name, ref, new in ((None, None, 1), ("  ", " ", 1), (None, "7", 2), ("Named", None, 2)):
            with self.subTest(name=name, ref=ref):
                cache.clear()
                Piste.objects.filter(pk=self.outside.pk).update(name=name, ref=ref)
                completeness.get_available_pistes_in_ski_area.return_value = both.all()  # a queryset keeps its rows
                result = completeness.calculate_activity_piste_completeness(activity)
                self.assertEqual((result["new_pistes_discovered"], result["new_distance_discovered"]), (new, 500 * new))
                self.assertEqual(result["distance_skied_today"], 1000)
                self.assertEqual(result["daily_completion_percentage"], 100.0)

    def test_piste_total_comes_from_the_current_piste_set(self):
        """After a re-import the total and the distance skied must come from the same pistes."""
        first = self._activity(0, [self.l1])
        completeness.calculate_activity_piste_completeness(first)
        second = self._activity(1, [self.l1])
        for piste in (self.inside, self.outside):
            PisteRide.objects.create(lap=Lap.objects.get(activity=second), piste=piste, timestamp=second.start_time)
        completeness.get_available_pistes_in_ski_area.return_value = Piste.objects.filter(
            pk__in=[self.inside.pk, self.outside.pk]
        )

        result = completeness.calculate_activity_piste_completeness(second)

        self.assertEqual(result["total_distance_available"], 1000)
        self.assertEqual(result["daily_completion_percentage"], 100.0)
