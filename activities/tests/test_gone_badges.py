"""Completeness when lifts and pistes are gone from OSM: totals follow the map (badges: ``test_area_badges``)."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase

from activities.models import Activity, PisteRide
from activities.utils import completeness
from api.tests.test_areas import at, make_covered_area, make_lift, make_piste, ride
from api.tests.test_gone import LAST_SEEN, import_without
from core.models import UserProfile
from osm.models import Aerialway, Piste


class GoneBadgeTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("u")
        UserProfile.objects.create(user=self.user)
        self.area = make_covered_area()

    def lifts(self, number):
        return [make_lift(self.area) for _ in range(number)]

    def day(self, when, lifts):
        activity = ride(self.user, self.area, lifts, when)
        activity.set_num_lift_rides()
        return activity


class Completeness(GoneBadgeTestCase):
    def setUp(self):
        super().setUp()
        self.all_lifts = self.lifts(10)
        self.pistes = [make_piste(self.area) for _ in range(10)]
        self.old = self.day(at(2026, 1, 10), [*self.all_lifts[:2], *self.pistes[:2]])
        self.new = self.day(at(2026, 12, 5), [self.all_lifts[2], self.pistes[2]])

    def results(self):
        cache.clear()
        area = completeness.calculate_ski_area_completeness(self.user, self.area)
        pistes = completeness.calculate_ski_area_piste_completeness(self.user, self.area)
        activities = list(Activity.objects.filter(user=self.user).order_by("start_time"))
        batch = completeness.calculate_batch_activity_completeness(activities, self.user)
        single = {str(a.pk): completeness.calculate_activity_completeness(a) for a in activities}
        self.assertEqual(batch, single)
        # The pistes are all as long as each other, so the database may list them in any order
        for found, keys in (
            (area, ("lifts_ridden", "lifts_not_ridden")),
            (pistes, ("pistes_ridden", "pistes_not_ridden")),
        ):
            found.update({key: sorted(found[key], key=lambda line: line["id"]) for key in keys})
        return area, pistes, single, [completeness.calculate_activity_piste_completeness(a) for a in activities]

    def test_area_and_day_totals(self):
        area, pistes, days, day_pistes = before = self.results()
        import_without()
        self.assertEqual(self.results(), before)
        import_without(self.all_lifts[0], self.all_lifts[9], self.pistes[0], self.pistes[9])
        area, pistes, days, day_pistes = self.results()
        self.assertEqual((area["total_ridden"], area["total_available"]), (2, 8))
        self.assertEqual((len(pistes["pistes_ridden"]), pistes["total_pistes_available"]), (2, 8))
        # The old day keeps what it rode in both numbers; the new day has the living ones only
        old, new = days[str(self.old.pk)], days[str(self.new.pk)]
        self.assertEqual((old["lifts_used_today"], old["total_lifts_available"]), (2, 9))
        self.assertEqual((new["lifts_used_today"], new["total_lifts_available"]), (1, 8))
        self.assertEqual(day_pistes[0]["distance_skied_today"], before[3][0]["distance_skied_today"])
        lengths = {piste.pk: piste.length for piste in Piste.objects.all()}
        living = sum(lengths[piste.pk] for piste in self.pistes[1:9])
        self.assertAlmostEqual(day_pistes[0]["total_distance_available"], living + lengths[self.pistes[0].pk], 0)
        self.assertAlmostEqual(day_pistes[1]["total_distance_available"], living, 0)

    def test_cached_piste_ids_follow_an_import(self):
        ids = lambda: {piste.pk for piste in completeness.get_available_pistes_in_ski_area(self.area, self.user)}
        import_without()
        self.assertEqual(len(ids()), 10)
        import_without(self.pistes[0])
        self.assertEqual(len(ids()), 9)

    def test_a_row_without_a_date_is_not_gone(self):
        import_without(self.all_lifts[0], self.pistes[0], seen=LAST_SEEN - timedelta(days=400))
        Aerialway.objects.filter(pk=self.all_lifts[3].pk).update(verified_on=None)
        Piste.objects.filter(pk=self.pistes[3].pk).update(verified_on=None)
        self.assertEqual(completeness.get_available_lifts_in_ski_area(self.area, self.user).count(), 9)
        self.assertEqual(completeness.get_available_pistes_in_ski_area(self.area, self.user).count(), 9)
        self.assertEqual(PisteRide.objects.count(), 3)
