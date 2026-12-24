"""Completeness and badges when lifts and pistes are gone from OSM: totals follow the map, no badge is taken away."""

from datetime import timedelta
from itertools import permutations

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase

from activities import ride_edits
from activities.badges import assign_badges, reassign_all_badges, refresh_badges
from activities.models import Activity, ActivityBadge, LiftRide, PisteRide
from activities.utils import completeness
from api.tests.test_areas import at, make_covered_area, make_lift, make_piste, ride
from api.tests.test_gone import LAST_SEEN, import_without
from core.models import UserProfile
from osm.models import Aerialway, Piste

KINDS = ("COMPLETENESS_", "DAILY_COMPLETENESS_", "LIFT_VARIETY_")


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

    def held(self):
        """The completeness and variety badges of the user, whichever day holds them."""
        keys = ActivityBadge.objects.filter(activity__user=self.user).values_list("badge__natural_key", flat=True)
        return {key for key in keys if key.startswith(KINDS)}

    def of(self, activity):
        keys = ActivityBadge.objects.filter(activity=activity).values_list("badge__natural_key", flat=True)
        return {key for key in keys if key.startswith(KINDS)}

    def assign(self, *days):
        for activity in days:
            assign_badges(Activity.objects.get(pk=activity.pk))


class Badges(GoneBadgeTestCase):
    def test_a_ridden_gone_lift_keeps_the_fifty_percent(self):
        lifts = self.lifts(10)
        activity = self.day(at(2026, 1, 10), lifts[:5])
        self.assign(activity)
        before = self.of(activity)
        self.assertLessEqual({"COMPLETENESS_50", "DAILY_COMPLETENESS_50", "LIFT_VARIETY_5"}, before)
        import_without(lifts[0])
        self.assign(activity)
        self.assertEqual(self.of(activity), before)
        reassign_all_badges(self.user)
        self.assertEqual(self.of(activity), before)

    def reparse(self, activity):
        """As a re-parse does: the rides are stored anew, then the badges are assigned."""
        lap = activity.laps.get()
        lift_ids = list(LiftRide.objects.filter(lap=lap).values_list("aerialway", flat=True))
        LiftRide.objects.filter(lap=lap).delete()
        for lift_id in lift_ids:
            LiftRide.objects.create(lap=lap, aerialway_id=lift_id, timestamp=activity.start_time)
        self.assign(activity)

    def test_in_every_order_of_import_new_day_reparse_and_correction(self):
        lifts = self.lifts(5)
        gone = lifts[4]
        old = (self.day(at(2026, 1, 10), lifts[:2]), self.day(at(2026, 1, 11), [gone]))
        for order in permutations(("import", "new day", "reparse", "correction")):
            with self.subTest(order=order):
                ActivityBadge.objects.all().delete()
                Activity.objects.filter(start_time__gte=at(2026, 12, 1)).delete()
                Aerialway.objects.update(verified_on=None)
                import_without()
                self.assign(*old)
                before = self.held()
                for step in order:
                    if step == "import":
                        import_without(gone)
                    elif step == "new day":
                        self.assign(self.day(at(2026, 12, 5), lifts[2:3]))
                    elif step == "reparse":
                        for activity in old:
                            self.reparse(activity)
                    else:  # a correction of the ride on the lift that the import removes
                        ride_edits.edit_lift_ride(
                            self.user, old[1].pk, LiftRide.objects.get(lap__activity=old[1]).pk, uphill=False
                        )
                    self.assertLessEqual(before, self.held(), step)
                    refresh_badges(self.user.pk, [[old[0].start_time.isoformat(), "", [self.area.pk]]])
                    self.assertLessEqual(before, self.held(), step)
                    reassign_all_badges(self.user)
                    self.assertLessEqual(before, self.held(), step)

    def test_a_daily_badge_survives_an_older_day_on_a_gone_lift(self):
        lifts = self.lifts(5)
        gone = lifts[4]
        import_without(gone)
        # Two of four: nobody rode the gone one yet
        activity = self.day(at(2026, 1, 11), lifts[:2])
        self.assign(activity)
        self.assertIn("DAILY_COMPLETENESS_50", self.of(activity))
        older = self.day(at(2026, 1, 10), [gone])
        for _ in range(2):
            self.assign(older, activity)
            self.assertIn("DAILY_COMPLETENESS_50", self.of(activity))
        reassign_all_badges(self.user)
        self.assertIn("DAILY_COMPLETENESS_50", self.of(activity))
        # A correction that leaves too few still takes it
        ride_edits.delete_lift_ride(self.user, activity.pk, LiftRide.objects.filter(lap__activity=activity).first().pk)
        self.assertNotIn("DAILY_COMPLETENESS_50", self.of(activity))

    def test_reparse_and_correction_keep_the_badges(self):
        lifts = self.lifts(5)
        gone = lifts[0]
        activity = self.day(at(2026, 1, 10), lifts[:3])
        self.assign(activity)
        before = self.held()
        import_without(gone)
        # A re-parse stores the rides anew
        LiftRide.objects.filter(lap__activity=activity).delete()
        lap = activity.laps.get()
        for lift in lifts[:3]:
            LiftRide.objects.create(lap=lap, aerialway=lift, timestamp=activity.start_time)
        self.assign(activity)
        self.assertEqual(self.held(), before)
        ride_edits.add_lift_ride(self.user, activity.pk, lap.pk, lifts[3], lap.start_time.time(), True)
        # Four of five now: a higher daily badge takes the place of the lower one
        self.assertLessEqual(before - {"DAILY_COMPLETENESS_50"}, self.held())
        self.assertIn("DAILY_COMPLETENESS_75", self.of(activity))

    def test_the_variety_badge_follows_a_correction(self):
        lifts = self.lifts(5)
        activity = self.day(at(2026, 1, 10), lifts)
        import_without(lifts[0])
        self.assign(activity)
        self.assertIn("LIFT_VARIETY_5", self.of(activity))

        ride_edits.delete_lift_ride(self.user, activity.pk, LiftRide.objects.get(aerialway=lifts[0]).pk)

        self.assertNotIn("LIFT_VARIETY_5", self.of(activity))

    def test_the_badge_total(self):
        lifts = self.lifts(10)
        activity = self.day(at(2026, 1, 10), lifts[:5])
        # One gone lift that was ridden and one that was not: 5 of 9
        import_without(lifts[0], lifts[9])
        self.assign(activity)
        self.assertLessEqual({"COMPLETENESS_50", "DAILY_COMPLETENESS_50"}, self.of(activity))
        self.assertNotIn("COMPLETENESS_75", self.of(activity))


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
