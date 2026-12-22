"""request.scope: ownership paths, single objects and seasons."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.http import Http404
from django.test import TestCase, override_settings
from django.utils import timezone
from ninja.errors import ConfigError

from activities.models import Activity, Record, Trip
from api.base import OWNERS, SHARED_MODELS, Scope
from api.errors import ApiError
from core.models import UserProfile
from core.premium import get_current_season_label
from osm.models import SkiArea

from .support import make_activity, make_area, trip_dates


class Ownership(TestCase):
    def setUp(self):
        self.a, self.b = User.objects.create_user("a"), User.objects.create_user("b")

    def test_every_owner_path_ends_at_the_user(self):
        for model, lookup in OWNERS.items():
            with self.subTest(model=model.__name__):
                target = model
                for name in lookup.split("__"):
                    target = target._meta.get_field(name).related_model
                self.assertIs(target, User)
                self.assertEqual(list(Scope(self.a).mine(model)), [])

    def test_mine_and_get(self):
        mine, theirs = make_activity(self.a), make_activity(self.b)
        Trip.objects.create(user=self.b, name="t", **trip_dates())
        scope = Scope(self.a)
        self.assertEqual(list(scope.mine(Activity)), [mine])
        self.assertEqual(list(scope.mine(Trip)), [])
        self.assertEqual(scope.get(Activity, pk=mine.pk), mine)
        for pk in (theirs.pk, 10**9, 10**30):
            with self.subTest(pk=pk), self.assertRaises(Http404):
                scope.get(Activity, pk=pk)

    def test_shared_models(self):
        area = make_area()
        for user in (self.a, None):
            self.assertEqual(Scope(user).get(SkiArea, pk=area.pk), area)
        for model in SHARED_MODELS:
            self.assertNotIn(model, OWNERS)

    def test_unlisted_models_and_shared_operations_raise(self):
        for call in (
            lambda: Scope(self.a).mine(SkiArea),
            lambda: Scope(self.a).shared(Activity),
            lambda: Scope(self.a).get(Record, pk=1),
            lambda: Scope(None).mine(Activity),
            lambda: Scope(None).get(Activity, pk=1),
            lambda: Scope(None).season("2025-2026"),
        ):
            with self.assertRaises(ConfigError):
                call()


class Season(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("s")

    def test_bounds_of_the_current_season(self):
        UserProfile.objects.create(user=self.user, season_start_month=9, season_start_day=15, timezone="Europe/Zurich")
        label = get_current_season_label(self.user)
        start, end = Scope(self.user).season(label)
        self.assertIsNotNone(start.utcoffset())
        self.assertIsNotNone(end.utcoffset())
        self.assertEqual((start.year, start.month, start.day, start.hour), (int(label[:4]), 9, 15, 0))
        self.assertEqual(str(start.tzinfo), "Europe/Zurich")
        self.assertEqual(end, start.replace(year=start.year + 1) - timedelta(microseconds=1))

    def test_malformed_is_404(self):
        arabic_digits = "\u0662\u0660\u0662\u0665-\u0662\u0660\u0662\u0666"
        for label in ("0000-0001", "2025-2027", "x", "", "9999-10000", "2025-2026\n", arabic_digits):
            with self.subTest(label=label), self.assertRaises(Http404):
                Scope(self.user).season(label)

    @override_settings(PREMIUM_ENABLED=False)
    def test_no_plan_limit_without_premium(self):
        self.assertEqual(Scope(self.user).season("2001-2002")[0].year, 2001)

    @override_settings(PREMIUM_ENABLED=True)
    def test_plan_limit(self):
        with self.assertRaises(ApiError) as caught:
            Scope(self.user).season("2001-2002")
        self.assertEqual((caught.exception.status, caught.exception.code), (403, "plan_limit"))
        UserProfile.objects.create(user=self.user, is_premium=True, premium_expires_at=timezone.now() + timedelta(1))
        user = User.objects.get(pk=self.user.pk)
        self.assertEqual(Scope(user).season("2001-2002")[0].year, 2001)
