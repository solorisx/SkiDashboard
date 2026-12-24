"""``cost.passes``: the writes of the user's own passes. Invented areas and users."""

from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from djmoney.money import Money

from activities.models import Activity, ActivityBadge, Badge, Lap, LiftRide, Trip
from api.tests.support import make_activity, make_area
from api.tests.test_areas import make_covered_area, make_lift, ride
from cost.models import SeasonPass
from cost.passes import add_pass, change_pass, delete_pass
from osm.models import SkiAreaNetwork


def values(area=None, network=None, price="500", currency="CHF", first=date(2025, 11, 1), last=date(2026, 4, 30)):
    return {
        "skiarea_id": area and area.pk,
        "skiarea_network_id": network and network.pk,
        "price": Money(price, currency),
        "valid_from": first,
        "valid_until": last,
    }


class Writes(TestCase):
    def setUp(self):
        self.user, self.other = User.objects.create_user("u"), User.objects.create_user("o")
        self.area = make_area("Fictive Alps")
        self.network = SkiAreaNetwork.objects.create(name="Fictive Card")
        queue = mock.patch("cost.signals.recompute_activity_costs.delay")
        self.queued = queue.start()
        self.addCleanup(queue.stop)

    def queued_by(self, call):
        self.queued.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            result = call()
        return result, self.queued.call_args_list

    def test_adding_the_same_pass_again_returns_it(self):
        (first, created), queued = self.queued_by(lambda: add_pass(self.user, values(self.area)))
        self.assertEqual((created, queued), (True, [mock.call(self.user.pk)]))
        (again, created), queued = self.queued_by(lambda: add_pass(self.user, values(self.area, price="500.00")))
        self.assertEqual((again, created, queued), (first, False, []))

    def test_a_pass_that_differs_in_anything_is_another_one(self):
        add_pass(self.user, values(self.area))
        for change in (
            {"price": "501"},
            {"currency": "EUR"},
            {"first": date(2025, 11, 2)},
            {"last": date(2026, 4, 29)},
        ):
            with self.subTest(change):
                self.assertTrue(add_pass(self.user, values(self.area, **change))[1])
        self.assertTrue(add_pass(self.user, values(network=self.network))[1])
        self.assertTrue(add_pass(self.other, values(self.area))[1])
        self.assertEqual(SeasonPass.objects.count(), 7)

    def test_change_saves_only_what_differs(self):
        season_pass, _ = add_pass(self.user, values(self.area))
        found, queued = self.queued_by(
            lambda: change_pass(self.user, season_pass.pk, values(self.area, price="500.00"))
        )
        self.assertEqual((found, queued), (True, []))
        self.assertEqual(SeasonPass.objects.get().updated_at, season_pass.updated_at)
        _, queued = self.queued_by(lambda: change_pass(self.user, season_pass.pk, values(network=self.network)))
        self.assertEqual(queued, [mock.call(self.user.pk)])
        season_pass.refresh_from_db()
        self.assertEqual((season_pass.skiarea_id, season_pass.skiarea_network_id), (None, self.network.pk))
        _, queued = self.queued_by(
            lambda: change_pass(self.user, season_pass.pk, values(network=self.network, currency="EUR"))
        )
        self.assertEqual(queued, [mock.call(self.user.pk)])

    def test_only_the_own_pass_is_changed_or_deleted(self):
        theirs, _ = add_pass(self.other, values(self.area))
        before = list(SeasonPass.objects.values())
        for call in (
            lambda: change_pass(self.user, theirs.pk, values(self.area, price="1")),
            lambda: delete_pass(self.user, theirs.pk),
            lambda: change_pass(self.user, 10**30, values(self.area)),
            lambda: delete_pass(self.user, 10**30),
        ):
            self.assertEqual(self.queued_by(call), (False, []))
        self.assertEqual(list(SeasonPass.objects.values()), before)

    def test_delete(self):
        season_pass, _ = add_pass(self.user, values(self.area))
        self.assertEqual(
            self.queued_by(lambda: delete_pass(self.user, season_pass.pk)), (True, [mock.call(self.user.pk)])
        )
        self.assertEqual(self.queued_by(lambda: delete_pass(self.user, season_pass.pk)), (False, []))

    def test_the_models_own_rules_run(self):
        with mock.patch.object(SeasonPass, "clean", side_effect=RuntimeError("clean")):
            with self.assertRaises(RuntimeError):
                add_pass(self.user, values(self.area))
        season_pass, _ = add_pass(self.user, values(self.area))
        with mock.patch.object(SeasonPass, "clean", side_effect=RuntimeError("clean")):
            with self.assertRaises(RuntimeError):
                change_pass(self.user, season_pass.pk, values(self.area, price="1"))

    def test_no_day_ride_trip_or_badge_changes_and_nothing_else_is_queued(self):
        area = make_covered_area()
        activity = ride(self.user, area, [make_lift(area)])
        make_activity(self.user)
        Trip.objects.create(user=self.user, name="Trip", start_date=date(2026, 1, 10), end_date=date(2026, 1, 10))
        ActivityBadge.objects.create(activity=activity, badge=Badge.objects.create(natural_key="x", name="X"))

        def snapshot():
            return [list(m.objects.order_by("pk").values()) for m in (Activity, Lap, LiftRide, Trip, ActivityBadge)]

        before = snapshot()
        with mock.patch("celery.app.task.Task.apply_async") as other_tasks:
            with self.captureOnCommitCallbacks(execute=True):
                season_pass, _ = add_pass(self.user, values(area))
                change_pass(self.user, season_pass.pk, values(area, price="1"))
                delete_pass(self.user, season_pass.pk)
        self.assertEqual(snapshot(), before)
        self.assertEqual((mail.outbox, other_tasks.call_args_list), ([], []))
