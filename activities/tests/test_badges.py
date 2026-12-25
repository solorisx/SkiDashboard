"""Badges sit on the activity that earned them and go away when it no longer qualifies."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from io import BytesIO
from unittest import mock
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import OperationalError, connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from activities import badges, ride_edits, tasks
from activities.activity_parser import ActivityParser
from activities.badges import (
    BADGE_CONFIGS,
    assign_badges,
    get_or_create_badge_by_natural_key,
    is_retired,
    reassign_all_badges,
)
from activities.models import Activity, ActivityBadge, Badge, LiftRide
from activities.tests.helpers import make_activity, make_lift_ride
from core import export
from core.premium import get_current_season_label
from activities.utils import completeness
from core.models import UserProfile
from osm.models import Aerialway, LiftFilterConfig, SkiArea, Way

WHEN = datetime(2026, 2, 1, 10, tzinfo=dt_timezone.utc)
DAY = timedelta(days=1)
QUERIES_PER_ASSIGN = 20
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "badges"}}


@override_settings(CACHES=LOCMEM)
class BadgeTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("skier", "skier@example.com", "pw")
        self.area = SkiArea.objects.create(osm_id=1, name="Test Area")
        self.lifts = []
        for n in range(4):
            way = Way.objects.create(osm_id=100 + n)
            self.lifts.append(Aerialway.objects.create(aerialway="chair_lift", name=f"L{n}", way=way))
        self.strava_id = 0

    def _map_lifts(self):
        patcher = mock.patch.object(
            completeness,
            "get_available_lifts_in_ski_area",
            return_value=Aerialway.objects.filter(pk__in=[lift.pk for lift in self.lifts]),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _activity(self, when=WHEN, lifts=(), area=True, **fields):
        self.strava_id += 1
        activity = make_activity(self.user, when, self.strava_id)
        activity.ski_area = self.area if area else None
        for name, value in fields.items():
            setattr(activity, name, value)
        activity.save()
        for lift in lifts:
            make_lift_ride(activity, lift, activity.start_time)
        return activity

    def _keys(self, activity, prefix=""):
        return set(
            ActivityBadge.objects.filter(activity=activity, badge__natural_key__startswith=prefix).values_list(
                "badge__natural_key", flat=True
            )
        )


class CompletenessBadgeTests(BadgeTestCase):
    def setUp(self):
        super().setUp()
        self._map_lifts()
        self.a = self._activity(WHEN, self.lifts[:1])
        self.b = self._activity(WHEN + 7 * DAY, self.lifts[1:3])
        self.c = self._activity(WHEN + 14 * DAY, self.lifts[3:])

    def _assert_thresholds(self):
        self.assertEqual(self._keys(self.a, "COMPLETENESS_"), {"COMPLETENESS_25"})
        self.assertEqual(self._keys(self.b, "COMPLETENESS_"), {"COMPLETENESS_50", "COMPLETENESS_75"})
        self.assertEqual(self._keys(self.c, "COMPLETENESS_"), {"COMPLETENESS_100"})

    def test_threshold_goes_to_the_activity_that_crossed_it(self):
        for activity in (self.a, self.b, self.c):
            assign_badges(activity)
        self._assert_thresholds()

        reassign_all_badges(self.user)
        self._assert_thresholds()

    def test_import_order_does_not_matter(self):
        for activity in (self.c, self.a, self.b):
            assign_badges(activity)
        self._assert_thresholds()

    def test_one_import_settles_the_whole_area(self):
        assign_badges(self.a)
        self._assert_thresholds()

    def test_activity_moved_out_of_the_area_loses_the_badge(self):
        reassign_all_badges(self.user)
        self.c.ski_area = None
        self.c.save()

        assign_badges(self.c)

        self.assertEqual(self._keys(self.c, "COMPLETENESS_"), set())

    def test_query_count_is_bounded(self):
        """Neither later activities nor a long run of earlier days may add queries."""

        def queries():
            with CaptureQueriesContext(connection) as context:
                assign_badges(self.c)
            return len(context)

        def add_days(first, last):
            for offset in range(first, last):
                self._activity(self.c.start_time - offset * DAY, self.lifts[:1])
                self._activity(self.c.start_time + offset * DAY, self.lifts)

        add_days(1, 11)
        assign_badges(self.c)  # creates the badge rows
        assign_badges(self.c)
        with_n_days = queries()
        add_days(11, 31)
        assign_badges(self.c)  # the thresholds have moved
        with_3n_days = queries()

        # 29 before the volume badges were retired
        self.assertEqual(with_n_days, QUERIES_PER_ASSIGN)
        self.assertEqual(with_3n_days, QUERIES_PER_ASSIGN)


class FailedLookupTests(BadgeTestCase):
    def _assert_badges_survive(self, lifts_to_map):
        with mock.patch.object(completeness, "get_available_lifts_in_ski_area", return_value=lifts_to_map):
            activity = self._activity(WHEN, self.lifts)
            assign_badges(activity)
        before = self._keys(activity)
        self.assertIn("COMPLETENESS_100", before)

        # The test area's lifts aren't mapped, so the real lookup reaches the lift type filter
        with mock.patch.object(LiftFilterConfig, "filter_lifts_queryset", side_effect=OperationalError("timeout")):
            assign_badges(activity)
            reassign_all_badges(self.user)

        self.assertEqual(self._keys(activity), before)

    def test_badges_survive_a_failed_lookup(self):
        self._assert_badges_survive(Aerialway.objects.filter(pk__in=[lift.pk for lift in self.lifts]))

    def test_only_badge_callers_see_the_error(self):
        with mock.patch.object(LiftFilterConfig, "filter_lifts_queryset", side_effect=OperationalError("timeout")):
            self.assertFalse(completeness.get_available_lifts_in_ski_area(self.area).exists())
            with self.assertRaises(OperationalError):
                completeness.get_available_lifts_in_ski_area(self.area, raise_errors=True)


class UnmappedAreaTests(BadgeTestCase):
    def test_no_completeness_badges_without_mapped_lifts(self):
        activity = self._activity(WHEN, self.lifts)
        self.assertTrue(completeness.get_available_lifts_in_ski_area(self.area, user=self.user).exists())

        assign_badges(activity)

        self.assertEqual(self._keys(activity, "COMPLETENESS_"), set())

    def test_fallback_can_be_switched_off(self):
        self._activity(WHEN, self.lifts)

        lifts = completeness.get_available_lifts_in_ski_area(self.area, self.user, include_ridden_fallback=False)

        self.assertFalse(lifts.exists())


def retired_rows():
    """The stored rows of retired badges, as they are."""
    rows = ActivityBadge.objects.exclude(badges.shown()).order_by("pk")
    return list(rows.values_list("pk", "activity", "badge__natural_key", "achieved_on", "modified_on"))


RETIRED = (
    "LIFTS_5_DAY",
    "ELEVATION_10K_DAY",
    "LIFT_VARIETY_30",
    "DAILY_COMPLETENESS_100",
    "STREAK_GENERAL_3D",
    "SEASON_BEST_LIFTS",
    "OVERALL_BEST_DISTANCE",
    "NOBODY_KNOWS_IT",
)


def hold(activity, *keys):
    """Give the activity rows of these keys, as an earlier version of the code did."""
    for key in keys:
        badge, _ = Badge.objects.get_or_create(natural_key=key, defaults={"name": key, "rarity": "gold"})
        ActivityBadge.objects.create(activity=activity, badge=badge, achieved_on=activity.start_time)


class RetiredBadgeTests(BadgeTestCase):
    def setUp(self):
        super().setUp()
        self._map_lifts()

    def test_volume_is_not_awarded(self):
        self.lifts += [
            Aerialway.objects.create(aerialway="chair_lift", name=f"M{n}", way=Way.objects.create(osm_id=500 + n))
            for n in range(26)
        ]
        self._activity(WHEN - DAY)
        activity = self._activity(WHEN, self.lifts, total_descent=20000, total_distance=90000)
        activity.set_num_lift_rides()
        self.assertEqual(activity.num_lift_rides, 30)

        assign_badges(activity)

        self.assertEqual(self._keys(activity), set(badges.COMPLETENESS_KEYS))

    def test_the_two_kept_names(self):
        for key in badges.BADGE_CONFIGS:
            self.assertEqual(is_retired(key), not key.startswith(("COMPLETENESS_", "FIRST_SKI_AREA")), key)
        for key in RETIRED:
            self.assertTrue(is_retired(key), key)

    def test_retired_rows_stay_through_reassign_correction_and_reread(self):
        activity = self._activity(WHEN, self.lifts)
        later = self._activity(WHEN + DAY, self.lifts[:1])
        hold(activity, *RETIRED)
        hold(later, "STREAK_GENERAL_2D", "LIFTS_5_DAY")
        before = retired_rows()
        self.assertEqual(len(before), len(RETIRED) + 2)

        reassign_all_badges(self.user)
        self.assertEqual(retired_rows(), before)
        ride_edits.delete_lift_ride(self.user, activity.pk, LiftRide.objects.filter(lap__activity=activity).first().pk)
        self.assertEqual(retired_rows(), before)
        # A re-read stores the laps and rides anew, then assigns
        activity.laps.all().delete()
        assign_badges(activity)
        badges.refresh_badges(self.user.pk, [[WHEN.isoformat(), None, [self.area.pk]]])
        self.assertEqual(retired_rows(), before)

    def test_deleting_a_day_deletes_its_retired_rows(self):
        activity = self._activity(WHEN, self.lifts)
        hold(activity, *RETIRED)

        activity.delete()

        self.assertEqual(retired_rows(), [])

    def test_the_export_holds_all_rows(self):
        activity = self._activity(WHEN, self.lifts)
        hold(activity, *RETIRED)
        assign_badges(activity)

        days = [export._activity(day) for day in export._activities(self.user)]

        keys = {badge["natural_key"] for day in days for badge in day["badges"]}
        self.assertEqual(keys, {*RETIRED, *badges.COMPLETENESS_KEYS, "FIRST_SKI_AREA"})

    def test_pages_show_and_count_kept_badges_only(self):
        UserProfile.objects.create(user=self.user)
        activity = self._activity(timezone.now() - DAY, self.lifts)
        hold(activity, *RETIRED)
        assign_badges(activity)
        kept = {*badges.COMPLETENESS_KEYS, "FIRST_SKI_AREA"}
        self.client.force_login(self.user)

        listed = self.client.get(reverse("activity_list")).context["page_obj"][0]
        self.assertEqual({row.badge.natural_key for row in listed.badges.all()}, kept)
        self.assertEqual(listed.badge_count, 5)
        page = self.client.get(reverse("activity_detail", args=[activity.pk]))
        self.assertEqual({row.badge.natural_key for row in page.context["badges"]}, kept)
        insights = self.client.get(reverse("activity_insights")).context
        self.assertEqual(insights["total_badges_count"], 5)
        self.assertEqual({row["badge__natural_key"] for row in insights["unique_badges"]}, kept)
        with mock.patch(
            "activities.utils.image_generator.generate_season_share_image_bytes", return_value=BytesIO(b"png")
        ) as picture:
            season = get_current_season_label(self.user)
            self.client.get(reverse("generate_season_share_image", args=[season]))
        self.assertEqual(picture.call_args.kwargs["total_badge_count"], 5)
        self.assertEqual(sum(picture.call_args.kwargs["badges_by_rarity"].values()), 5)


class KeptBadgeTests(BadgeTestCase):
    """Badges from before the migration stay when the area's lift total grows."""

    def setUp(self):
        super().setUp()
        self.mapped = self.lifts[:2]
        patcher = mock.patch.object(
            completeness,
            "get_available_lifts_in_ski_area",
            side_effect=lambda *args, **kwargs: Aerialway.objects.filter(pk__in=[lift.pk for lift in self.mapped]),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # a: 50% on its own and crosses 25 and 50. b: crosses 75 and 100
        self.a = self._activity(WHEN, self.lifts[:1])
        self.b = self._activity(WHEN + 7 * DAY, self.lifts[1:2])
        reassign_all_badges(self.user)

    def _make_old(self):
        applied = MigrationRecorder(connection).migration_qs.get(app="activities", name=badges.KEEP_BADGES_MIGRATION)
        ActivityBadge.objects.update(created_on=applied.applied - DAY)

    def _grow(self):
        self.mapped = list(self.lifts)

    def _completeness(self, activity):
        return self._keys(activity, "COMPLETENESS_")

    def _assert_kept(self):
        self.assertEqual(self._completeness(self.a), {"COMPLETENESS_25", "COMPLETENESS_50"})
        self.assertEqual(self._completeness(self.b), {"COMPLETENESS_75", "COMPLETENESS_100"})

    def test_old_badges_survive_every_way_of_judging_them_again(self):
        self._assert_kept()
        self._make_old()
        rows = set(ActivityBadge.objects.values_list("pk", flat=True))
        self._grow()

        for activity in (self.a, self.b):
            assign_badges(activity)
        self._assert_kept()
        badges.refresh_badges(self.user.id, [[WHEN.isoformat(), None, [self.area.pk]]])
        self._assert_kept()
        reassign_all_badges(self.user)
        reassign_all_badges(self.user)
        self._assert_kept()

        # A reprocess replaces the laps and rides, then assigns
        self.a.laps.all().delete()
        make_lift_ride(self.a, self.lifts[0], self.a.start_time)
        assign_badges(self.a)
        self._assert_kept()
        kept = ActivityBadge.objects.filter(badge__natural_key__contains="COMPLETENESS")
        self.assertLessEqual(set(kept.values_list("pk", flat=True)), rows)

    def test_new_badges_are_revoked_when_the_total_grows(self):
        self._grow()

        reassign_all_badges(self.user)

        self.assertEqual(self._completeness(self.a), {"COMPLETENESS_25"})
        self.assertEqual(self._completeness(self.b), {"COMPLETENESS_50"})

    def test_old_badges_go_when_the_activity_leaves_the_area(self):
        self._make_old()
        self.b.ski_area = None
        self.b.save()

        assign_badges(self.b)

        self.assertEqual(self._completeness(self.b), set())

    def test_old_badges_go_when_the_activity_loses_its_rides(self):
        self._make_old()
        self.b.laps.all().delete()

        assign_badges(self.b)

        self.assertEqual(self._completeness(self.b), set())

    def test_a_deleted_or_higher_threshold_is_earned_at_the_real_crossing(self):
        self._make_old()
        self._grow()
        self.b.laps.all().delete()
        assign_badges(self.b)
        c = self._activity(WHEN + 14 * DAY, self.lifts[1:4])

        assign_badges(c)

        self.assertEqual(self._keys(self.a, "COMPLETENESS_"), {"COMPLETENESS_25", "COMPLETENESS_50"})
        self.assertEqual(self._keys(c, "COMPLETENESS_"), {"COMPLETENESS_75", "COMPLETENESS_100"})

    def test_an_earlier_activity_crossing_the_threshold_takes_the_badge(self):
        self._make_old()
        earlier = self._activity(WHEN - 7 * DAY, self.lifts[:2])

        assign_badges(earlier)

        self.assertEqual(self._keys(earlier, "COMPLETENESS_"), set(badges.COMPLETENESS_KEYS))
        self.assertEqual(self._keys(self.a, "COMPLETENESS_"), set())
        self.assertEqual(self._keys(self.b, "COMPLETENESS_"), set())


class RefreshTestCase(BadgeTestCase):
    """Changes queue a refresh on commit; here the task runs inline."""

    def setUp(self):
        super().setUp()
        self._map_lifts()
        self.other_area = SkiArea.objects.create(osm_id=2, name="Other Area")
        patcher = mock.patch.object(
            tasks.refresh_badges_task, "delay", side_effect=lambda *args: tasks.refresh_badges_task(*args)
        )
        self.delay = patcher.start()
        self.addCleanup(patcher.stop)

    def _finalize(self, activity, final=True):
        """What the end of an import does for badges."""
        parser = ActivityParser()
        with (
            self.captureOnCommitCallbacks(execute=True),
            mock.patch.multiple(
                parser,
                calc_vertical_activity=mock.DEFAULT,
                calc_line_geom=mock.DEFAULT,
                calc_ridden_segments=mock.DEFAULT,
                _process_piste_rides=mock.DEFAULT,
                assign_cost=mock.DEFAULT,
                _calculate_completeness=mock.DEFAULT,
                send_activity_summary_email=mock.DEFAULT,
            ),
        ):
            streams = {"altitude": mock.Mock(), "latlng": mock.Mock()}
            parser._finalize_activity_processing(activity, streams, final=final, write_back=False)

    def _delete(self, *activities):
        with self.captureOnCommitCallbacks(execute=True):
            Activity.objects.filter(pk__in=[activity.pk for activity in activities]).delete()

    def _all_badges(self):
        return set(ActivityBadge.objects.values_list("activity_id", "badge__natural_key"))

    def _assert_settled(self):
        before = self._all_badges()
        reassign_all_badges(self.user)
        self.assertEqual(self._all_badges(), before)


class AreaRefreshTests(RefreshTestCase):
    def setUp(self):
        super().setUp()
        self.a = self._activity(WHEN, self.lifts[:2])
        self.b = self._activity(WHEN + 7 * DAY, self.lifts[1:3])
        self.c = self._activity(WHEN + 14 * DAY, self.lifts)
        reassign_all_badges(self.user)

    def _assert_taken_over(self):
        self.assertEqual(self._keys(self.b, "COMPLETENESS_"), {"COMPLETENESS_25", "COMPLETENESS_50"})
        self.assertEqual(self._keys(self.c, "COMPLETENESS_"), {"COMPLETENESS_75", "COMPLETENESS_100"})
        self.assertIn("FIRST_SKI_AREA", self._keys(self.b))
        self._assert_settled()

    def test_deleting_the_first_activity(self):
        self._delete(self.a)

        self._assert_taken_over()

    def test_moving_an_activity_out_of_the_area(self):
        moved = Activity.objects.get(pk=self.a.pk)
        moved.ski_area = self.other_area

        self._finalize(moved)

        self.assertEqual(self._keys(moved, "COMPLETENESS_"), {"COMPLETENESS_25", "COMPLETENESS_50"})
        self.assertEqual(self._keys(self.b, "COMPLETENESS_"), {"COMPLETENESS_25", "COMPLETENESS_50"})
        self.assertEqual(self._keys(self.c, "COMPLETENESS_"), {"COMPLETENESS_75", "COMPLETENESS_100"})
        self.assertIn("FIRST_SKI_AREA", self._keys(self.b))
        self._assert_settled()


class FirstVisitTests(RefreshTestCase):
    def setUp(self):
        super().setUp()
        self.earlier = self._activity(WHEN, area=False)
        self.earlier.ski_area = self.other_area
        self.earlier.save()
        self.moved = self._activity(WHEN + 7 * DAY)
        self.later = self._activity(WHEN + 14 * DAY)
        reassign_all_badges(self.user)
        self.assertIn("FIRST_SKI_AREA", self._keys(self.moved))

    def _move_to(self, area):
        moved = Activity.objects.get(pk=self.moved.pk)
        moved.ski_area = area
        self._finalize(moved)

        self.assertNotIn("FIRST_SKI_AREA", self._keys(self.moved))
        self.assertIn("FIRST_SKI_AREA", self._keys(self.later))
        self._assert_settled()

    def test_moving_to_an_area_already_visited_drops_the_badge(self):
        self._move_to(self.other_area)

    def test_losing_the_area_drops_the_badge(self):
        self._move_to(None)


class RefreshSchedulingTests(RefreshTestCase):
    def test_bulk_delete_queues_one_task_on_commit(self):
        activities = [self._activity(WHEN + n * DAY) for n in range(20)]
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            Activity.objects.filter(pk__in=[activity.pk for activity in activities]).delete()
            self.delay.assert_not_called()

        self.assertEqual(len([callback for callback in callbacks if callback is badges._flush_changes]), 1)
        self.delay.assert_called_once()

    def test_unfinished_track_queues_nothing(self):
        self._finalize(self._activity(), final=False)

        self.delay.assert_not_called()

    def test_deleting_the_user(self):
        self._activity(WHEN)
        self._activity(WHEN + DAY)

        with self.captureOnCommitCallbacks(execute=True):
            self.user.delete()

        self.delay.assert_called_once_with(mock.ANY, [])

    def test_deleting_users_in_bulk_buffers_no_changes(self):
        self._activity(WHEN)
        user_id = self.user.id

        with self.captureOnCommitCallbacks(execute=True):
            User.objects.filter(pk=user_id).delete()

        self.delay.assert_called_once_with(user_id, [])

    def test_reassign_task_for_a_missing_user_does_nothing(self):
        with mock.patch.object(badges, "reassign_all_badges") as reassign:
            tasks.reassign_badges_task(999999)

        reassign.assert_not_called()

    def test_missing_user_is_a_no_op(self):
        with mock.patch.object(badges, "assign_badges") as assign:
            tasks.refresh_badges_task(999999, [[WHEN.isoformat(), None, [self.area.pk]]])

        assign.assert_not_called()


class LookupCountTests(RefreshTestCase):
    def test_the_area_is_looked_up_once_per_run(self):
        for n in range(3):
            self._activity(WHEN + n * DAY, self.lifts)

        def lookup(area, user=None, raise_errors=False, include_ridden_fallback=True, keep_gone=None):
            ids = [lift.pk for lift in self.lifts] if include_ridden_fallback else []
            return Aerialway.objects.filter(pk__in=ids)

        with mock.patch.object(completeness, "get_available_lifts_in_ski_area", side_effect=lookup) as lifts:
            reassign_all_badges(self.user)

        self.assertEqual(lifts.call_count, 1)


class ProfileChangeTests(BadgeTestCase):
    def test_time_zone_change_queues_a_full_reassign_on_commit(self):
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)
        data = {
            "username": self.user.username,
            "timezone": "Asia/Tokyo",
            "season_start_month": profile.season_start_month,
            "season_start_day": profile.season_start_day,
        }
        with (
            mock.patch.object(tasks.reassign_badges_task, "delay") as delay,
            mock.patch("cost.tasks.recompute_activity_costs.delay"),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("profile_management"), data)
                delay.assert_not_called()

        delay.assert_called_once_with(self.user.id)


class BadgeRowTests(TestCase):
    """All users share the badge rows, so an analysis writes one only when it is missing or out of date."""

    KEY = "COMPLETENESS_25"

    def setUp(self):
        Badge.objects.filter(natural_key=self.KEY).delete()
        self.badge, created = get_or_create_badge_by_natural_key(self.KEY)
        self.assertTrue(created)

    def test_an_up_to_date_badge_is_only_read(self):
        keys = [self.KEY, "NOT_IN_THE_CODE"]
        other = {"name": "Other", "description": "d", "rarity": "gold"}
        get_or_create_badge_by_natural_key(keys[1], **other)
        before = list(Badge.objects.values().order_by("pk"))

        with CaptureQueriesContext(connection) as captured:
            self.assertFalse(get_or_create_badge_by_natural_key(keys[0])[1])
            self.assertFalse(get_or_create_badge_by_natural_key(keys[1], **other)[1])

        statements = [query["sql"] for query in captured.captured_queries]
        self.assertEqual(len(statements), 2, statements)
        for sql in statements:
            self.assertTrue(sql.startswith("SELECT"), sql)
            self.assertNotIn("FOR UPDATE", sql)
        self.assertEqual(list(Badge.objects.values().order_by("pk")), before)

    def test_changed_texts_arrive(self):
        changed = {**BADGE_CONFIGS[self.KEY], "name": "Five", "rarity": "gold"}
        with patch.dict(BADGE_CONFIGS, {self.KEY: changed}):
            badge, created = get_or_create_badge_by_natural_key(self.KEY)

        self.assertFalse(created)
        stored = Badge.objects.get(natural_key=self.KEY)
        self.assertEqual((stored.pk, stored.name, stored.rarity), (self.badge.pk, "Five", "gold"))
        self.assertEqual((badge.name, badge.rarity), ("Five", "gold"))
        self.assertGreater(stored.modified_on, self.badge.modified_on)
        self.assertEqual(stored.created_on, self.badge.created_on)

    def test_changed_texts_of_a_badge_not_in_the_code_arrive(self):
        config = {"name": "Other", "description": "Old", "rarity": "gold"}
        get_or_create_badge_by_natural_key("NOT_IN_THE_CODE", **config)

        get_or_create_badge_by_natural_key("NOT_IN_THE_CODE", **{**config, "description": "New"})

        self.assertEqual(Badge.objects.get(natural_key="NOT_IN_THE_CODE").description, "New")
