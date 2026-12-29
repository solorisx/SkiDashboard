"""``GET /api/v1/passes`` over HTTP, on invented areas."""

import socket
from datetime import date, timedelta, timezone as dt_timezone
from unittest import mock

from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from activities.models import Activity
from core.models import UserProfile
from cost.models import SeasonPass, TicketPrice
from osm.models import SkiArea, SkiAreaNetwork, SkiAreaNetworkMember

from .support import make_activity
from .test_areas import AreasTestCase, at, make_covered_area, make_lift, make_pass, make_twin, ride


class Passes(AreasTestCase):
    def passes(self):
        return self.get("/api/v1/passes")

    def verdict(self):
        [found] = self.passes()
        return found["verdict"]

    def season_pass(self, area, price=200, user=None, valid_from=date(2025, 11, 1), valid_until=date(2026, 4, 30)):
        covered = {"skiarea_network" if isinstance(area, SkiAreaNetwork) else "skiarea": area}
        season_pass = make_pass(user or self.user, valid_from, valid_until, **covered)
        season_pass.price = price
        season_pass.save()
        return season_pass

    def network(self, name, *areas, **member):
        network = SkiAreaNetwork.objects.create(name=name)
        for area in areas:
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, **member)
        return network

    def ticket(self, area, amount, user=None, currency="CHF"):
        TicketPrice.objects.create(
            skiarea=area,
            price=amount,
            price_currency=currency,
            user=user,
            valid_from=date(2020, 1, 1),
            valid_until=date(2030, 1, 1),
        )

    def today(self, moment):
        return mock.patch("django.utils.timezone.now", return_value=moment)

    def test_empty(self):
        self.assertEqual(self.passes(), [])

    def test_the_response(self):
        area = make_covered_area("Fictive Alps")
        season_pass = self.season_pass(area, "100.00")
        self.ticket(area, 60)
        for day in (10, 11, 12):
            ride(self.user, area, [], at(2026, 1, day))
        chf = lambda amount: {"amount": amount, "currency": "CHF"}  # noqa: E731
        with self.today(at(2026, 2, 1)):
            self.assertEqual(
                self.passes(),
                [
                    {
                        "id": season_pass.pk,
                        "name": "Fictive Alps",
                        "area_id": area.pk,
                        "network_id": None,
                        "price": chf("100.00"),
                        "valid_from": "2025-11-01",
                        "valid_until": "2026-04-30",
                        "verdict": {
                            "state": "paid_off",
                            "days": 3,
                            "days_on_other_pass": 0,
                            "cost_per_day": chf("33.33"),
                            "tickets": chf("180.00"),
                            "saving": chf("80.00"),
                            "paid_off_on": "2026-01-11",
                            "paid_off_day": 2,
                            "at_latest": False,
                            "from_lowest": False,
                            "more_days": None,
                            "unpriced_days": 0,
                            "break_even_ticket": None,
                        },
                    }
                ],
            )

    def test_newest_first_with_network_names(self):
        area = make_covered_area("Home Hill")
        self.season_pass(area, valid_from=date(2024, 11, 1), valid_until=date(2025, 4, 30))
        self.season_pass(self.network("Lone Peak Pool", area))
        self.assertEqual([p["name"] for p in self.passes()], ["Lone Peak Pool", "Home Hill"])

    def test_two_activities_on_a_day_are_one_day(self):
        area = make_covered_area()
        self.season_pass(area)
        self.ticket(area, 60)
        ride(self.user, area, [], at(2026, 1, 10, 9))
        ride(self.user, area, [], at(2026, 1, 10, 14))
        found = self.verdict()
        self.assertEqual((found["days"], found["tickets"]["amount"]), (1, "60.00"))

    def test_the_local_date_counts(self):
        area = make_covered_area()
        self.season_pass(area, valid_from=date(2026, 1, 10), valid_until=date(2026, 1, 10))
        # The 9th in UTC, the 10th in Zurich
        ride(self.user, area, [], at(2026, 1, 9, 23, 30), timezone="Europe/Zurich")
        self.assertEqual(self.verdict()["days"], 1)
        # The 10th in UTC, the 11th in Zurich; and the 9th in both
        ride(self.user, area, [], at(2026, 1, 10, 23, 30), timezone="Europe/Zurich")
        ride(self.user, area, [], at(2026, 1, 9, 12), timezone="Europe/Zurich")
        self.assertEqual(self.verdict()["days"], 1)

    def test_an_evening_on_the_last_day_far_west(self):
        area = make_covered_area()
        self.season_pass(area, valid_from=date(2026, 1, 10), valid_until=date(2026, 1, 10))
        # The 11th in UTC
        ride(self.user, area, [], at(2026, 1, 11, 4), timezone="America/Los_Angeles")
        self.assertEqual(self.verdict()["days"], 1)

    def test_the_ends_of_the_calendar(self):
        area = make_covered_area()
        self.season_pass(area, valid_from=date.min, valid_until=date.max)
        ride(self.user, area, [])
        self.assertEqual(self.verdict()["days"], 1)

    def test_two_passes_on_a_day(self):
        area, other = make_covered_area("A"), make_covered_area("B")
        self.season_pass(self.network("Pool", area, other))
        self.season_pass(area, valid_from=date(2025, 12, 1))
        self.ticket(area, 60)
        ride(self.user, area, [], at(2026, 1, 10))
        single, network = self.passes()
        self.assertEqual((single["name"], single["verdict"]["days"]), ("A", 1))
        self.assertEqual(
            (network["name"], network["verdict"]["days"], network["verdict"]["days_on_other_pass"]), ("Pool", 0, 1)
        )

    def test_a_day_in_two_areas_takes_the_dearest_ticket(self):
        area, other = make_covered_area("A"), make_covered_area("B")
        self.season_pass(self.network("Pool", area, other))
        self.ticket(area, 60)
        self.ticket(other, 75)
        ride(self.user, area, [], at(2026, 1, 10, 9))
        ride(self.user, other, [], at(2026, 1, 10, 14))
        found = self.verdict()
        self.assertEqual((found["days"], found["tickets"]["amount"]), (1, "75.00"))

    def test_max_days_and_a_member_that_left(self):
        area, gone = make_covered_area("A"), make_covered_area("B")
        network = self.network("Pool", area, max_days=2)
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=gone, valid_to=date(2026, 1, 10))
        self.season_pass(network)
        for day in (10, 11, 12):
            ride(self.user, area, [], at(2026, 1, day))
        for day in (13, 14):
            ride(self.user, gone, [], at(2026, 1, day))
        self.assertEqual(self.verdict()["days"], 2)
        ride(self.user, gone, [], at(2026, 1, 9))
        self.assertEqual(self.verdict()["days"], 3)

    def test_first_and_last_day(self):
        area = make_covered_area()
        self.season_pass(area, valid_from=date(2026, 1, 10), valid_until=date(2026, 1, 12))
        for day in (9, 10, 12, 13):
            ride(self.user, area, [], at(2026, 1, day))
        self.assertEqual(self.verdict()["days"], 2)

    def test_a_missing_price_is_reported_and_never_a_default(self):
        area = make_covered_area()
        self.season_pass(area, 690)
        for day in range(1, 7):
            # A cost that the old app stored is not a ticket price
            ride(self.user, area, [], at(2026, 1, day), cost=75)
        found = self.verdict()
        self.assertEqual((found["state"], found["unpriced_days"], found["tickets"]), ("unpriced", 6, None))
        self.assertEqual(found["break_even_ticket"], {"amount": "115.00", "currency": "CHF"})

    def test_no_currency_conversion(self):
        area = make_covered_area()
        self.season_pass(area)
        self.ticket(area, 300, currency="EUR")
        ride(self.user, area, [])
        found = self.verdict()
        self.assertEqual((found["state"], found["unpriced_days"]), ("unpriced", 1))

    def test_another_users_price_and_days_never_show(self):
        area = make_covered_area()
        self.season_pass(area)
        self.season_pass(area, user=self.other)
        ride(self.user, area, [], at(2026, 1, 10))
        before = self.passes()
        self.ticket(area, 500, user=self.other)
        ride(self.other, area, [], at(2026, 1, 11))
        self.assertEqual(self.passes(), before)
        self.ticket(area, 40, user=self.user)
        self.assertEqual(self.verdict()["tickets"]["amount"], "40.00")

    def test_today_is_in_the_profile_time_zone(self):
        area = make_covered_area()
        self.season_pass(area)
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        with self.today(at(2026, 4, 30, 23, 30)):
            for zone, state in (("UTC", "no_days"), ("Europe/Zurich", "not_paid_off")):
                UserProfile.objects.filter(pk=profile.pk).update(timezone=zone)
                self.assertEqual(self.verdict()["state"], state, zone)

    def test_not_started(self):
        self.season_pass(make_covered_area())
        with self.today(at(2025, 10, 1)):
            self.assertEqual(self.verdict()["state"], "not_started")

    @override_settings(PREMIUM_ENABLED=True)
    def test_no_premium_check(self):
        area = make_covered_area()
        self.season_pass(area, valid_from=date(2019, 11, 1), valid_until=date(2020, 4, 30))
        ride(self.user, area, [], at(2020, 1, 10))
        self.assertEqual(self.verdict()["days"], 1)

    def test_no_request_to_other_hosts(self):
        area = make_covered_area()
        self.season_pass(area)
        ride(self.user, area, [])
        refused = mock.Mock(side_effect=AssertionError("no network"))
        with mock.patch.object(socket.socket, "connect", refused), mock.patch.object(socket, "getaddrinfo", refused):
            self.assertEqual(self.verdict()["state"], "unpriced")

    def queries(self):
        with CaptureQueriesContext(connection) as context:
            self.passes()
        return len(context.captured_queries)

    def test_constant_query_count(self):
        area = make_covered_area("A")
        self.season_pass(self.network("Pool 0", area))
        self.ticket(area, 60)
        ride(self.user, area, [], at(2026, 1, 1))
        one = self.queries()

        areas = [area, *(make_covered_area(f"A{n}") for n in range(8))]
        for n, other in enumerate(areas[1:], 1):
            covered = self.network(f"Pool {n}", other) if n % 2 else other
            self.season_pass(covered, valid_from=date(2020, 1, 1), valid_until=date(2026, 4, 30))
            self.ticket(other, 60)
        self.season_pass(area, valid_from=date(2020, 1, 1))
        template = make_activity(self.user, ski_area=area)
        fields = {f.attname: getattr(template, f.attname) for f in Activity._meta.concrete_fields if not f.primary_key}
        start = at(2023, 1, 1).astimezone(dt_timezone.utc)
        Activity.objects.bulk_create(
            Activity(**{**fields, "start_time": start + timedelta(days=n), "ski_area_id": areas[n % len(areas)].pk})
            for n in range(999)
        )
        self.assertEqual(sum(p["verdict"]["days"] for p in self.passes()), 1001)
        self.assertEqual(len(self.passes()), 10)
        self.assertEqual(self.queries(), one)


class UsersDay(AreasTestCase):
    """A pass is valid through the date in the user's time zone."""

    # Each moment with the date it is there; the UTC date differs
    ZONES = (
        ("Pacific/Auckland", at(2026, 6, 30, 13), date(2026, 7, 1)),
        ("Pacific/Honolulu", at(2026, 7, 1, 5), date(2026, 6, 30)),
    )

    def test_on_pass_the_verdict_and_is_active_agree(self):
        area = make_covered_area("Fictive Alps")
        make_lift(area)
        ride(self.user, area, [], at(2026, 5, 1))  # listed also without a pass
        # One cheap ticket, so that a pass is judged by whether it has ended
        TicketPrice.objects.create(skiarea=area, price=1, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1))
        UserProfile.objects.get_or_create(user=self.user)
        for zone, now, today in self.ZONES:
            UserProfile.objects.filter(user=self.user).update(timezone=zone)
            for last_day, valid in ((today - timedelta(days=1), False), (today, True)):
                with self.subTest(zone=zone, valid_until=last_day):
                    season_pass = make_pass(self.user, date(2026, 4, 1), last_day, skiarea=area)
                    with mock.patch("django.utils.timezone.now", return_value=now):
                        [listed] = self.areas()
                        [judged] = self.get("/api/v1/passes")
                        is_active = SeasonPass.objects.get(pk=season_pass.pk).is_active

                    self.assertEqual(listed["on_pass"], valid)
                    self.assertEqual(judged["verdict"]["state"] != "not_paid_off", valid)
                    self.assertEqual(is_active, valid)
                    season_pass.delete()

    def test_networks_count_an_area_and_its_outline_once(self):
        outline = make_covered_area("Fictive Alps")
        twins = [make_twin(outline), make_twin(outline)]
        for name, members in (("Both", [outline, *twins]), ("Twins", twins), ("Empty", [])):
            network = SkiAreaNetwork.objects.create(name=name)
            for area in members:
                SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)

        found = {network["name"]: network["areas"] for network in self.get("/api/v1/networks")}

        self.assertEqual(found, {"Both": 1, "Empty": 0, "Twins": 1})

    def test_networks_count_a_joint_relation_and_its_parts_once(self):
        place = make_covered_area("Fictive Alps")
        joint, part = make_twin(place), SkiArea.objects.create(osm_id=1, name="Part")
        part.ways.add(joint.ways.first())
        SkiArea.objects.filter(pk=place.pk).delete()
        network = SkiAreaNetwork.objects.create(name="Fictive Card")
        for area in (joint, part):
            SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area)

        [found] = self.get("/api/v1/networks")

        self.assertEqual(found, {"id": network.pk, "name": "Fictive Card", "areas": 1})

    def test_networks_count_members_of_the_users_day(self):
        area = make_covered_area("Fictive Alps")
        network = SkiAreaNetwork.objects.create(name="Fictive Card")
        SkiAreaNetworkMember.objects.create(ski_area_network=network, member=area, valid_to=date(2026, 6, 30))
        UserProfile.objects.get_or_create(user=self.user)
        for zone, now, today in self.ZONES:
            with self.subTest(zone=zone):
                UserProfile.objects.filter(user=self.user).update(timezone=zone)
                with mock.patch("django.utils.timezone.now", return_value=now):
                    [found] = self.get("/api/v1/networks")

                self.assertEqual(found["areas"], 1 if today <= date(2026, 6, 30) else 0)
