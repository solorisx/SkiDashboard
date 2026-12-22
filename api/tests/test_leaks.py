"""More endpoints that leak on purpose; the walk, the ban list or the scope must catch each."""

import inspect
import textwrap

from django.contrib.auth.models import User
from django.db.models import Count, F, Q
from django.http import HttpRequest
from django.test import SimpleTestCase, TestCase, override_settings
from ninja import Header, Schema
from ninja.errors import ConfigError

from activities.models import Activity, ActivityBadge, Lap, StravaSyncSettings, UploadedFile
from api.base import Scope, per_user_paths
from api.testing import ID_NAME, Case, banned_names, cross_user_problems, request_fields, reverse_accessors
from core.models import UserProfile
from cost.models import SeasonPass
from osm.models import Aerialway, SkiArea

from .support import Num, build, make_activity, make_area


def found(source):
    """Banned names in the source of a function or class defined here."""
    return {name for _line, name in banned_names(textwrap.dedent(inspect.getsource(source)))}


def owned_activity(name):
    def make(owner, shared):
        return {name: make_activity(owner).pk}

    return make


@override_settings(ROOT_URLCONF="api.tests.support")
class WalkCatches(TestCase):
    def setUp(self):
        self.a, self.b = User.objects.create_user("a"), User.objects.create_user("b")

    def run_walk(self, endpoint, case):
        api = build(endpoint)
        return cross_user_problems(api, {(endpoint[0].upper(), "/api/v1" + endpoint[1]): case}, self.a, self.b)

    def assertCaught(self, text, endpoint, case):
        problems = self.run_walk(endpoint, case)
        self.assertTrue(any(text in problem for problem in problems), problems)

    def test_optional_owned_id_on_a_read(self):
        def good(request, activity_id: int | None = None):
            if activity_id is not None:
                request.scope.get(Activity, pk=activity_id)
            return {"n": request.scope.mine(Activity).count()}

        def leak(request, activity_id: int | None = None):
            if activity_id is not None:
                request.scope.get(Activity, pk=activity_id)
                return {"n": 1}
            return {"n": Activity.objects.count()}

        case = Case(make=owned_activity("query.activity_id"), owned=frozenset({"query.activity_id"}))
        self.assertEqual(self.run_walk(("get", "/o", Num, good), case), [])
        self.assertCaught("without query.activity_id", ("get", "/o", Num, leak), case)

    def test_optional_owned_id_on_a_write(self):
        class Body(Schema):
            activity_id: int | None = None

        def good(request, body: Body):
            if body.activity_id is not None:
                request.scope.get(Activity, pk=body.activity_id).delete()
            return {"n": 1}

        def leak(request, body: Body):
            if body.activity_id is not None:
                request.scope.get(Activity, pk=body.activity_id).delete()
            else:
                Activity.objects.update(name="new")
            return {"n": 1}

        case = Case(make=owned_activity("body.activity_id"), owned=frozenset({"body.activity_id"}))
        self.assertEqual(self.run_walk(("post", "/w", Num, good), case), [])
        self.assertCaught("B changed A's rows", ("post", "/w", Num, leak), case)

    def test_other_spellings_of_an_id_cannot_be_plain(self):
        def leak(request, activity_pk: int, activityId: int, activity_uuid: int):
            return {"n": Activity.objects.filter(pk=activity_pk).count()}

        plain = {"query.activity_pk": 1, "query.activityId": 1, "query.activity_uuid": 1}
        problems = self.run_walk(("get", "/p", Num, leak), Case(plain=plain))
        self.assertEqual(sum("an id cannot be plain" in problem for problem in problems), 3, problems)

    def test_writes_to_rows_outside_owners(self):
        def make(owner, shared):
            UserProfile.objects.get_or_create(user=owner)
            make_activity(owner)
            UploadedFile.objects.create(
                user=owner,
                sha256=str(UploadedFile.objects.count()),
                original_name="f",
                data=b"",
                size_bytes=0,
                compressed_bytes=0,
            )
            return {}

        def profiles(request):
            UserProfile.objects.update(timezone="Europe/Zurich")
            return {"n": 1}

        def uploads(request):
            UploadedFile.objects.all().delete()
            return {"n": 1}

        def global_settings(request):
            StravaSyncSettings.objects.create()
            return {"n": 1}

        for leak in (profiles, uploads, global_settings):
            with self.subTest(leak.__name__):
                self.assertCaught("B changed A's rows", ("post", "/w", Num, leak), Case(make=make))
            UserProfile.objects.all().delete()

    def test_header_parameters_are_reported(self):
        def header(request, x_thing: str = Header("")):
            return {"n": 1}

        api = build(("get", "/h", Num, header))
        _fields, problems = request_fields(api.schema()["paths"]["/api/v1/h"]["get"], api.schema())
        self.assertEqual(problems, ["header.x_thing: the walk only sends path, query and body"])


class IdNames(SimpleTestCase):
    def test_names(self):
        ids = "path.id body.ids[] body.items[].id query.pk body.lift_pks[] query.activityId body.userID path.day_id"
        for name in [*ids.split(), "query.uuid", "body.activityUuid", "body.sessionuuids[]"]:
            self.assertRegex(name, ID_NAME)
        for name in "query.paid body.width query.valid body.apk body.PAID body.note".split():
            self.assertNotRegex(name, ID_NAME)


class BanList(SimpleTestCase):
    def test_other_ways_to_read_the_request_or_the_scope(self):
        def leak(request: HttpRequest):
            return (request.headers, request.META, request.COOKIES, request.session, request.scope._user)

        self.assertLessEqual({"headers", "META", "COOKIES", "session", "_user"}, found(leak))

    def test_reverse_accessors_come_from_the_models(self):
        expected = {"activity_set", "season_passes", "season_passes_network", "lap_set", "liftride_set", "trip_set"}
        self.assertLessEqual(expected | {"pisteride_set", "ticketprice_set", "uploadedfile_set"}, reverse_accessors())
        self.assertNotIn("laps", reverse_accessors())  # starts at an owned model

    def test_reverse_accessors_are_banned(self):
        def attribute(request, area):
            return area.activity_set.count(), area.season_passes.all()

        def lookup(request, queryset):
            return queryset.prefetch_related("activity_set"), queryset.filter(season_passes__id=1)

        class Field(Schema):
            activity_set: list[int]

        self.assertLessEqual({"activity_set", "season_passes"}, found(attribute))
        self.assertLessEqual({"activity_set", "season_passes"}, found(lookup))
        self.assertIn("activity_set", found(Field))


class Lookups(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a")
        self.scope = Scope(self.user)

    def test_per_user_models(self):
        paths = per_user_paths()
        for model in (ActivityBadge, Lap, SeasonPass, UserProfile, UploadedFile):
            self.assertIn(model, paths)
        for model in (SkiArea, Aerialway):
            self.assertNotIn(model, paths)

    def test_a_shared_queryset_cannot_reach_users_rows(self):
        areas = self.scope.shared(SkiArea)
        for leak in (
            lambda: list(areas.annotate(n=Count("activity"))),
            lambda: list(areas.filter(activity__name="x")),
            lambda: list(areas.exclude(activity__name="x")),
            lambda: list(areas.order_by("activity__name")),
            lambda: list(areas.values_list("season_passes__price")),
            lambda: list(areas.annotate(n=F("activity__name"))),
            lambda: areas.aggregate(n=Count("activity")),
            lambda: areas.filter(Q(activity__user=self.user)).count(),
            lambda: list(self.scope.shared(Aerialway).filter(liftride__lap__activity__user=self.user)),
            lambda: list(self.scope.mine(Activity).annotate(n=Count("ski_area__activity"))),
        ):
            with self.assertRaises(ConfigError):
                leak()

    def test_lookups_that_stay_in_scope(self):
        area = make_area()
        make_activity(self.user, ski_area=area)
        mine = self.scope.mine(Activity)
        self.assertEqual(mine.filter(ski_area__name=area.name, user__username="a").count(), 1)
        self.assertEqual(self.scope.mine(Lap).filter(activity__ski_area=area).count(), 0)
        self.assertEqual(list(self.scope.shared(SkiArea).filter(pk__in=mine.values("ski_area_id"))), [area])
        self.assertEqual(list(mine.annotate(n=Count("laps")).values_list("n", flat=True)), [0])
