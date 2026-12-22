"""One rule decides which activities a season pass covers; every page has to agree with it."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth.models import User
from django.contrib.gis.geos import Point
from django.db import connection
from django.db.models import Sum
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from djmoney.money import Money

from activities.models import Activity, Trip
from core.models import UserProfile
from core.premium import grant_premium
from cost.models import SeasonPass
from cost.seasonpass import has_seasonpass
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

ZURICH = ZoneInfo("Europe/Zurich")
TOKYO = ZoneInfo("Asia/Tokyo")

# Activities each pass covers in the shared fixture, by name
AREA_COVERED = {"first day", "last day", "same day"}
NETWORK_COVERED = {"member within", "tokyo morning"}
COVERED = AREA_COVERED | NETWORK_COVERED
NOT_COVERED = {"day after", "no area", "member before", "member after"}


class SeasonPassCoverageBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("skier", "skier@example.com", "pw")
        UserProfile.objects.create(user=cls.user, profile_confirmed=True, timezone="Europe/Zurich")
        grant_premium(cls.user, "manual")

        cls.area = SkiArea.objects.create(osm_id=1, name="Home Area")
        cls.member = SkiArea.objects.create(osm_id=2, name="Member Area")
        cls.network = SkiAreaNetwork.objects.create(name="Network")
        SkiAreaNetworkMember.objects.create(
            ski_area_network=cls.network, member=cls.member, valid_from=date(2026, 1, 10), valid_to=date(2026, 2, 10)
        )

        cls.area_pass = SeasonPass.objects.create(
            user=cls.user,
            skiarea=cls.area,
            valid_from=date(2025, 12, 1),
            valid_until=date(2026, 3, 31),
            price=Money(300, "CHF"),
        )
        cls.network_pass = SeasonPass.objects.create(
            user=cls.user,
            skiarea_network=cls.network,
            valid_from=date(2026, 1, 5),
            valid_until=date(2026, 3, 31),
            price=Money(200, "CHF"),
        )

        cls.activities = {}
        cls.make_activity("first day", cls.area, datetime(2025, 12, 1, 9, 0, tzinfo=ZURICH))
        cls.make_activity("last day", cls.area, datetime(2026, 3, 31, 15, 0, tzinfo=ZURICH))
        cls.make_activity("same day", cls.area, datetime(2026, 3, 31, 16, 0, tzinfo=ZURICH))
        cls.make_activity("day after", cls.area, datetime(2026, 4, 1, 9, 0, tzinfo=ZURICH))
        cls.make_activity("no area", None, datetime(2026, 1, 20, 9, 0, tzinfo=ZURICH))
        cls.make_activity("member before", cls.member, datetime(2026, 1, 9, 9, 0, tzinfo=ZURICH))
        cls.make_activity("member within", cls.member, datetime(2026, 1, 20, 9, 0, tzinfo=ZURICH))
        cls.make_activity("member after", cls.member, datetime(2026, 2, 11, 9, 0, tzinfo=ZURICH))
        # 08:30 in Tokyo on the member's first day is still the day before in UTC
        cls.make_activity("tokyo morning", cls.member, datetime(2026, 1, 10, 8, 30, tzinfo=TOKYO), "Asia/Tokyo")
        # One trip holding everything, set after creation because saving an activity re-clusters trips
        cls.trip = Trip.objects.create(
            user=cls.user, name="Trip", start_date=date(2025, 12, 1), end_date=date(2026, 4, 1)
        )
        Activity.objects.filter(user=cls.user).update(trip=cls.trip)

    @classmethod
    def make_activity(cls, name, ski_area, when, tz="Europe/Zurich", user=None):
        activity = Activity.objects.create(
            user=user or cls.user,
            name=name,
            ski_area=ski_area,
            timestamp=when,
            start_time=when,
            timezone=tz,
            total_elapsed_time=timedelta(hours=5),
            total_timer_time=timedelta(hours=4),
            total_distance=30000,
            total_descent=4000,
            total_ascent=100,
            start_position=Point(8.5, 46.7, srid=4326),
            sport_profile_name="AlpineSki",
            cost=Money(10, "CHF"),
            value=Money(70, "CHF"),
        )
        cls.activities[name] = activity
        return activity

    def fresh(self, name):
        return Activity.objects.get(pk=self.activities[name].pk)

    def names(self, activities):
        return {a.name for a in activities}

    def flagged(self, activities):
        return {a.name for a in activities if a.has_season_pass}


class SeasonPassModelTests(SeasonPassCoverageBase):
    def test_covers(self):
        for name in COVERED | NOT_COVERED:
            with self.subTest(name):
                activity = self.fresh(name)
                self.assertEqual(self.area_pass.covers(activity), name in AREA_COVERED)
                self.assertEqual(self.network_pass.covers(activity), name in NETWORK_COVERED)

    def test_covered_activities(self):
        self.assertEqual(self.names(self.area_pass.covered_activities()), AREA_COVERED)
        self.assertEqual(self.names(self.network_pass.covered_activities()), NETWORK_COVERED)

    def test_covered_activities_stays_a_queryset(self):
        covered = self.area_pass.covered_activities().order_by("-timestamp")
        self.assertEqual(covered.first().name, "same day")
        self.assertEqual(covered.aggregate(Sum("cost"))["cost__sum"], 30)

    def test_covered_activities_date_window_is_local_and_inclusive(self):
        covered = self.network_pass.covered_activities(date(2026, 1, 10), date(2026, 1, 10))
        self.assertEqual(self.names(covered), {"tokyo morning"})

    def test_open_membership_dates(self):
        SkiAreaNetworkMember.objects.filter(member=self.member).update(valid_from=None, valid_to=None)
        pass_ = SeasonPass.objects.get(pk=self.network_pass.pk)
        self.assertEqual(
            self.names(pass_.covered_activities()),
            {"member before", "member within", "member after", "tokyo morning"},
        )

    def test_network_without_members_covers_nothing(self):
        SkiAreaNetworkMember.objects.all().delete()
        pass_ = SeasonPass.objects.get(pk=self.network_pass.pk)
        self.assertFalse(pass_.covered_activities().exists())

    def test_other_users_activities_are_not_covered(self):
        other = User.objects.create_user("other", "other@example.com", "pw")
        foreign = self.make_activity("foreign", self.area, datetime(2026, 1, 20, 9, 0, tzinfo=ZURICH), user=other)
        self.assertFalse(self.area_pass.covers(foreign))
        self.assertNotIn("foreign", self.names(self.area_pass.covered_activities()))

    def test_cost_per_day_divides_by_distinct_days(self):
        # Three activities on two days
        self.assertEqual(self.area_pass.covered_days(), 2)
        self.assertEqual(self.area_pass.cost_per_day, Money(150, "CHF"))

    def test_two_activities_on_one_day(self):
        Activity.objects.filter(name="first day").delete()
        self.assertEqual(self.area_pass.cost_per_day, Money(300, "CHF"))

    def test_cost_per_day_without_activities(self):
        Activity.objects.filter(user=self.user).delete()
        self.assertIsNone(self.area_pass.cost_per_day)

    def test_end_of_pass_is_the_local_day(self):
        # 18:00 in Denver on the last day is already the next day in UTC
        evening = datetime(2026, 3, 31, 18, 0, tzinfo=ZoneInfo("America/Denver"))
        self.make_activity("denver evening", self.area, evening, "America/Denver")
        self.make_activity("zurich night", self.area, datetime(2026, 4, 1, 0, 30, tzinfo=ZURICH))

        covered = self.names(self.area_pass.covered_activities())

        self.assertIn("denver evening", covered)
        self.assertNotIn("zurich night", covered)

    def test_usage_reads_the_activities_once(self):
        with CaptureQueriesContext(connection) as captured:
            usage = self.area_pass.usage()

        self.assertEqual(len(usage.activities), len(AREA_COVERED))
        self.assertEqual(usage.cost_per_day, Money(150, "CHF"))
        self.assertEqual(len(captured), 1)


class SeasonPassCallerTests(SeasonPassCoverageBase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_activity_methods(self):
        for name in COVERED | NOT_COVERED:
            with self.subTest(name):
                activity = self.fresh(name)
                self.assertEqual(activity.has_valid_season_pass(), name in COVERED)
                expected = (
                    self.area_pass if name in AREA_COVERED else self.network_pass if name in NETWORK_COVERED else None
                )
                self.assertEqual(activity.get_valid_season_pass(), expected)

    def test_has_seasonpass(self):
        from activities.utils.seasons import local_date

        for name in COVERED | NOT_COVERED:
            activity = self.fresh(name)
            if activity.ski_area is None:
                continue
            with self.subTest(name):
                self.assertEqual(has_seasonpass(self.user, activity.ski_area, local_date(activity)), name in COVERED)
        self.assertFalse(has_seasonpass(self.user, None, date(2026, 1, 20)))

    def test_activity_list(self):
        response = self.client.get(reverse("activity_list"), {"season": "2025-2026"})
        page = response.context["page_obj"].object_list
        self.assertEqual(self.names(page), COVERED | NOT_COVERED)
        self.assertEqual(self.flagged(page), COVERED)

    def test_activity_list_grouped(self):
        response = self.client.get(reverse("activity_list"), {"season": "2025-2026", "group_by": "ski_area"})
        activities = [a for group in response.context["grouped_activities"] for a in group["activities"]]
        self.assertEqual(self.names(activities), COVERED | NOT_COVERED)
        self.assertEqual(self.flagged(activities), COVERED)

    def test_activity_detail(self):
        for name in COVERED | NOT_COVERED:
            with self.subTest(name):
                response = self.client.get(reverse("activity_detail", args=[self.activities[name].pk]))
                self.assertEqual(response.context["activity"].has_season_pass, name in COVERED)

    def test_trip_detail(self):
        response = self.client.get(reverse("trip_detail", args=[self.trip.pk]))
        self.assertEqual(self.flagged(response.context["activities"]), COVERED)

    def test_season_pass_detail(self):
        for pass_, covered in ((self.area_pass, AREA_COVERED), (self.network_pass, NETWORK_COVERED)):
            with self.subTest(pass_.pk):
                response = self.client.get(reverse("season_pass_detail", args=[pass_.pk]))
                self.assertEqual(self.names(response.context["activities"]), covered)
                self.assertEqual(response.context["sum_cost"], 10 * len(covered))
        response = self.client.get(reverse("season_pass_detail", args=[self.area_pass.pk]))
        self.assertEqual(response.context["cost_per_day"], Money(150, "CHF"))

    def test_cost_home(self):
        response = self.client.get(reverse("cost_home"))
        self.assertContains(response, "CHF 150.00")
        self.assertContains(response, "CHF 100.00")

    def test_dashboard_cost_per_day_spanning_two_seasons(self):
        # One ski day in the previous season, on the same pass as the two days of this one
        self.make_activity("earlier season", self.area, datetime(2025, 3, 1, 9, 0, tzinfo=ZURICH))
        SeasonPass.objects.filter(pk=self.area_pass.pk).update(valid_from=date(2025, 1, 1))
        SeasonPass.objects.filter(pk=self.network_pass.pk).delete()

        response = self.client.get(reverse("home"))

        stats = response.context["season_passes"]
        data = next(iter(stats.values()))
        self.assertEqual(data["activities"], len(AREA_COVERED))
        # 300 CHF over three days, as on the pass detail page
        self.assertEqual(data["cost_per_day"], {"amount": 100.0, "currency": "CHF"})
        self.assertEqual(response.context["avg_cost_per_day"], {"amount": 100.0, "currency": "CHF"})

    def test_dashboard(self):
        response = self.client.get(reverse("home"))
        stats = {sp.pk: data for sp, data in response.context["season_passes"].items()}
        self.assertEqual(stats[self.area_pass.pk]["activities"], len(AREA_COVERED))
        self.assertEqual(stats[self.network_pass.pk]["activities"], len(NETWORK_COVERED))
        self.assertEqual(stats[self.area_pass.pk]["cost_per_day"], {"amount": 150.0, "currency": "CHF"})
        self.assertEqual(stats[self.network_pass.pk]["cost_per_day"], {"amount": 100.0, "currency": "CHF"})
        # 500 CHF over four distinct ski days
        self.assertEqual(response.context["avg_cost_per_day"], {"amount": 125.0, "currency": "CHF"})
