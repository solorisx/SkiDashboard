"""Several periods of a ski area in a network: verdicts and pages, the database, the forms and the migration."""

from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse

from api.tests.support import make_activity
from api.tests.test_areas import AreasTestCase, at, make_covered_area, make_lift, make_pass
from core.core.skiarea_manager import init_networks
from cost.models import TicketPrice
from osm.models import OVERLAPPING_PERIODS, SkiAreaNetwork, SkiAreaNetworkMember

BACKWARDS = "The last day must not be before the first day."


def period(network, area, first=None, last=None, days=365):
    return SkiAreaNetworkMember.objects.create(
        ski_area_network=network, member=area, valid_from=first, valid_to=last, max_days=days
    )


def check_now():
    """The constraint is checked at commit, which a ``TestCase`` never reaches."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


class Verdicts(AreasTestCase):
    def setUp(self):
        super().setUp()
        self.area = make_covered_area("Fictive Alps")
        make_lift(self.area)
        self.network = SkiAreaNetwork.objects.create(name="Fictive Card")
        TicketPrice.objects.create(
            skiarea=self.area, price=60, valid_from=date(2020, 1, 1), valid_until=date(2030, 1, 1)
        )

    def season(self, year):
        return make_pass(self.user, date(year, 11, 1), date(year + 1, 4, 30), skiarea_network=self.network)

    def ski(self, *days):
        for day in days:
            make_activity(self.user, ski_area_id=self.area.pk, start_time=at(day.year, day.month, day.day))

    def judged(self, season_pass):
        """(days counted on the pass, the days its page lists); ``/passes`` and the page have to agree."""
        [row] = [found for found in self.get("/api/v1/passes") if found["id"] == season_pass.pk]
        page = self.get(f"/api/v1/passes/{season_pass.pk}")
        self.assertEqual(row["verdict"], page["verdict"])
        return row["verdict"]["days"], sorted(date.fromisoformat(d["date"]) for d in page["days"])

    def limits_on(self, day):
        found = self.get("/api/v1/areas/next", date=day.isoformat(), season="")
        return [(p["name"], p["max_days"]) for area in found["areas"] for p in area["passes"]]

    def test_an_area_that_leaves_for_a_season_and_comes_back_with_another_limit(self):
        period(self.network, self.area, date(2023, 11, 1), date(2024, 4, 30), days=3)
        period(self.network, self.area, date(2025, 11, 1), date(2026, 4, 30), days=5)
        passes = [self.season(year) for year in (2023, 2024, 2025)]
        for year in (2024, 2025, 2026):
            self.ski(*(date(year, 1, day) for day in range(10, 17)))

        with mock.patch("django.utils.timezone.now", return_value=at(2026, 3, 1)):
            for season_pass, year, limit in zip(passes, (2024, 2025, 2026), (3, 0, 5)):
                with self.subTest(year=year):
                    days = [date(year, 1, 10 + number) for number in range(limit)]
                    self.assertEqual(self.judged(season_pass), (limit, days))
                    self.assertEqual(self.limits_on(date(year, 1, 20))[:1], [("Fictive Card", limit)] if limit else [])

    def test_days_count_over_the_whole_pass_and_the_limit_of_the_day_applies(self):
        row = period(self.network, self.area, days=3)
        season_pass = self.season(2025)
        self.ski(date(2025, 12, 29), date(2025, 12, 30), date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 4))
        self.ski(date(2026, 1, 5), date(2026, 1, 6))
        three = [date(2025, 12, 29), date(2025, 12, 30), date(2026, 1, 2)]
        self.assertEqual(self.judged(season_pass), (3, three))

        # Split at new year with the same limit: nothing changes
        SkiAreaNetworkMember.objects.filter(pk=row.pk).update(valid_to=date(2025, 12, 31))
        second = period(self.network, self.area, date(2026, 1, 1), days=3)
        self.assertEqual(self.judged(season_pass), (3, three))

        # A higher limit from new year: five days in all, not three and five
        SkiAreaNetworkMember.objects.filter(pk=second.pk).update(max_days=5)
        self.assertEqual(self.judged(season_pass), (5, three + [date(2026, 1, 3), date(2026, 1, 4)]))
        self.assertEqual(self.limits_on(date(2025, 12, 31)), [("Fictive Card", 3)])
        self.assertEqual(self.limits_on(date(2026, 1, 1)), [("Fictive Card", 5)])

    def test_the_networks_list_counts_an_area_once(self):
        period(self.network, self.area, last=date(2099, 4, 30))
        period(self.network, self.area, date(2099, 11, 1))
        [found] = self.get("/api/v1/networks")
        self.assertEqual(found["areas"], 1)


class Periods(TestCase):
    def setUp(self):
        self.area, self.other = make_covered_area("Fictive Alps"), make_covered_area("Other Alps")
        self.network = SkiAreaNetwork.objects.create(name="Fictive Card")

    def refused_by_database(self, *periods):
        with self.assertRaisesMessage(IntegrityError, "osm_network_member_periods"):
            with transaction.atomic():
                for first, last in periods:
                    period(self.network, self.area, first, last)
                check_now()

    def test_the_database_refuses_overlapping_periods(self):
        day = date(2026, 1, 10)
        self.refused_by_database((None, day), (day, None))  # the same last and first day
        self.refused_by_database((None, None), (day, day))

    def test_the_database_accepts_periods_that_only_follow_each_other(self):
        period(self.network, self.area, None, date(2026, 1, 9))
        period(self.network, self.area, date(2026, 1, 10), date(2026, 1, 10))
        period(self.network, self.area, date(2026, 1, 11), None)
        period(self.network, self.other)
        period(SkiAreaNetwork.objects.create(name="Second Card"), self.area)
        period(self.network, self.area, date(2026, 3, 1), date(2026, 2, 1))  # ends before it starts: holds no day
        check_now()

    def test_the_model_form_check(self):
        period(self.network, self.area, date(2026, 1, 1), date(2026, 1, 31))
        period(self.network, self.area, date(2026, 3, 1), date(2026, 2, 1))  # a stored row that ends early
        fields = {"ski_area_network": self.network, "member": self.area}
        with self.assertRaisesMessage(ValidationError, OVERLAPPING_PERIODS):
            SkiAreaNetworkMember(**fields, valid_from=date(2026, 1, 31)).full_clean()
        SkiAreaNetworkMember(**fields, valid_from=date(2026, 2, 1)).full_clean()
        with self.assertRaises(ValidationError) as raised:
            SkiAreaNetworkMember(**fields, valid_from=date(2026, 5, 2), valid_to=date(2026, 5, 1)).full_clean()
        self.assertEqual(raised.exception.message_dict, {"valid_to": [BACKWARDS]})
        # The stored one is left as it is
        SkiAreaNetworkMember.objects.get(valid_to=date(2026, 2, 1)).full_clean()


class Admin(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("staff", "staff@example.com", "x"))
        self.area, self.other = make_covered_area("Fictive Alps"), make_covered_area("Other Alps")
        self.network = SkiAreaNetwork.objects.create(name="Fictive Card", season_pass_price=None)
        self.url = reverse("admin:osm_skiareanetwork_change", args=[self.network.pk])

    def stored(self):
        return list(
            SkiAreaNetworkMember.objects.order_by("member__name", F("valid_from").asc(nulls_first=True)).values_list(
                "member", "valid_from", "valid_to"
            )
        )

    def save(self, *rows, delete=()):
        """Post the network page: ``rows`` are (stored row or None, area, first day, last day)."""
        rows = sorted(rows, key=lambda row: row[0] is None)
        data = {
            "name": self.network.name,
            "season_pass_price_0": "",
            "season_pass_price_1": "CHF",
            "members-TOTAL_FORMS": str(len(rows)),
            "members-INITIAL_FORMS": str(sum(row[0] is not None for row in rows)),
            "members-MIN_NUM_FORMS": "0",
            "members-MAX_NUM_FORMS": "1000",
        }
        for number, (row, area, first, last) in enumerate(rows):
            values = {
                "id": row.pk if row else "",
                "ski_area_network": self.network.pk,
                "member": area.pk,
                "valid_from": first or "",
                "valid_to": last or "",
                "max_days": 365,
                "valid_during": "all",
            }
            if row and row in delete:
                values["DELETE"] = "on"
            data.update({f"members-{number}-{key}": value for key, value in values.items()})
        response = self.client.post(self.url, data)
        if response.status_code == 302:
            check_now()
        return response

    def assertRefused(self, response, message):
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, message)

    def test_an_open_ended_member_and_a_network_without_a_price_save_unchanged(self):
        row = period(self.network, self.area)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.save((row, self.area, None, None)).status_code, 302)
        self.network.refresh_from_db()
        self.assertIsNone(self.network.season_pass_price)
        self.assertEqual(self.stored(), [(self.area.pk, None, None)])

    def test_two_new_rows_that_overlap_are_refused(self):
        response = self.save(
            (None, self.area, "2026-01-01", "2026-01-31"), (None, self.area, "2026-01-31", "2026-02-28")
        )
        self.assertRefused(response, f"Fictive Alps: {OVERLAPPING_PERIODS}")
        self.assertEqual(self.stored(), [])

    def test_a_new_row_that_overlaps_a_stored_one_is_refused(self):
        row = period(self.network, self.area)
        response = self.save((row, self.area, None, None), (None, self.area, "2026-01-01", None))
        self.assertRefused(response, OVERLAPPING_PERIODS)

    def test_end_a_period_and_add_the_next_in_one_save(self):
        row = period(self.network, self.area)
        response = self.save((row, self.area, None, "2025-04-30"), (None, self.area, "2025-05-01", None))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.stored(), [(self.area.pk, None, date(2025, 4, 30)), (self.area.pk, date(2025, 5, 1), None)]
        )

    def test_move_the_boundary_between_two_periods_in_one_save(self):
        first = period(self.network, self.area, last=date(2025, 4, 30))
        second = period(self.network, self.area, first=date(2025, 5, 1))
        # Later: the first row, saved first, would overlap the second as it still is
        response = self.save((first, self.area, None, "2025-10-31"), (second, self.area, "2025-11-01", None))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.stored(), [(self.area.pk, None, date(2025, 10, 31)), (self.area.pk, date(2025, 11, 1), None)]
        )

    def test_a_deleted_row_does_not_count(self):
        row = period(self.network, self.area)
        response = self.save((row, self.area, None, None), (None, self.area, "2026-01-01", None), delete=[row])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.stored(), [(self.area.pk, date(2026, 1, 1), None)])

    def test_a_row_that_ends_before_it_starts(self):
        response = self.save((None, self.area, "2026-02-01", "2026-01-01"))
        self.assertRefused(response, BACKWARDS)
        # A stored one blocks neither the rest of the network nor a period beside it
        row = period(self.network, self.area, date(2026, 2, 1), date(2026, 1, 1))
        response = self.save((row, self.area, "2026-02-01", "2026-01-01"), (None, self.area, None, None))
        self.assertEqual(response.status_code, 302)

    def test_rows_are_listed_by_area_and_start_and_no_area_list_is_loaded(self):
        make_covered_area("Unrelated Peak")
        late = period(self.network, self.area, date(2026, 1, 1))
        early = period(self.network, self.area, last=date(2025, 1, 1))
        last = period(self.network, self.other)
        response = self.client.get(self.url)
        [inline] = response.context["inline_admin_formsets"]
        self.assertEqual([form.instance for form in inline.formset.initial_forms], [early, late, last])
        self.assertNotContains(response, "Unrelated Peak")

    def test_areas_are_found_by_typing(self):
        response = self.client.get(
            reverse("admin:autocomplete"),
            {"term": "other", "app_label": "osm", "model_name": "skiareanetworkmember", "field_name": "member"},
        )
        self.assertEqual([found["text"] for found in response.json()["results"]], ["Other Alps"])

    def test_the_single_row_page_refuses_an_overlap(self):
        period(self.network, self.area)
        response = self.client.post(
            reverse("admin:osm_skiareanetworkmember_add"),
            {
                "ski_area_network": self.network.pk,
                "member": self.area.pk,
                "valid_from": "2026-01-01",
                "max_days": 4,
                "valid_during": "all",
            },
        )
        self.assertRefused(response, OVERLAPPING_PERIODS)

    def test_the_assign_form_answers_an_overlap_with_a_message(self):
        lift_area = make_covered_area("Assigned Alps", way=make_lift(self.area).way)
        post = {"skiarea_network": self.network.pk, "skiarea": lift_area.pk}
        for name, value in (("valid_from", date(2026, 1, 1)), ("valid_until", date(2026, 1, 31))):
            post.update({f"{name}_year": value.year, f"{name}_month": value.month, f"{name}_day": value.day})

        def assign(**changed):
            response = self.client.post(reverse("assign_network"), {**post, **changed})
            self.assertEqual(response.status_code, 302)
            return [str(message) for message in response.wsgi_request._messages][-1]

        self.assertIn("Successfully assigned", assign())
        self.assertIn("already assigned", assign())
        self.assertIn(OVERLAPPING_PERIODS, assign(valid_from_day=31))
        self.assertIn(BACKWARDS, assign(valid_from_month=3))
        self.assertIn("Successfully assigned", assign(valid_from_month=3, valid_until_month=3))
        self.assertEqual(SkiAreaNetworkMember.objects.count(), 2)


class InitNetworks(TestCase):
    @mock.patch("osm.network_files.refusal", return_value=None)  # as before both networks were kept in files
    def test_a_network_that_exists_is_left_alone(self, refusal):
        area = make_covered_area("Laax")
        # There already: its list of areas is a file that isn't in the repository
        SkiAreaNetwork.objects.create(name="Tirol Snowcard", season_pass_price=900)
        request = RequestFactory().post("/init_networks/")
        request.user = User(is_staff=True)
        init_networks(request)
        SkiAreaNetworkMember.objects.filter(member=area, ski_area_network__name="Topcard").update(
            valid_to=date(2026, 4, 30), max_days=3
        )
        SkiAreaNetwork.objects.filter(name="Topcard").update(season_pass_price=1450)
        before = list(SkiAreaNetworkMember.objects.order_by("pk").values())
        networks = list(SkiAreaNetwork.objects.order_by("pk").values())
        self.assertEqual(
            {n["name"]: n["season_pass_price"] for n in networks}, {"Tirol Snowcard": 900, "Topcard": 1450}
        )

        init_networks(request)
        self.assertEqual(list(SkiAreaNetworkMember.objects.order_by("pk").values()), before)
        self.assertEqual(list(SkiAreaNetwork.objects.order_by("pk").values()), networks)


class MigrationForwardsAndBack(TransactionTestCase):
    BEFORE = [("osm", "0024_date_undated_lifts_and_pistes")]
    AFTER = [("osm", "0025_network_periods")]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return MigrationExecutor(connection).loader.project_state(targets).apps

    def restore(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def rows(self, apps):
        return list(apps.get_model("osm", "SkiAreaNetworkMember").objects.order_by("pk").values())

    def test_no_row_changes_with_a_backward_row_forwards_and_back(self):
        self.addCleanup(self.restore)
        apps = self.migrate(self.BEFORE)
        area = apps.get_model("osm", "SkiArea").objects.create(osm_id=1, name="Fictive Alps")
        network = apps.get_model("osm", "SkiAreaNetwork").objects.create(name="Fictive Card")
        second = apps.get_model("osm", "SkiAreaNetwork").objects.create(name="Second Card")
        Member = apps.get_model("osm", "SkiAreaNetworkMember")
        Member.objects.create(ski_area_network=network, member=area)
        Member.objects.create(
            ski_area_network=second, member=area, valid_from=date(2026, 3, 1), valid_to=date(2026, 2, 1)
        )
        before = self.rows(apps)

        self.assertEqual(self.rows(self.migrate(self.AFTER)), before)
        apps = self.migrate(self.BEFORE)
        self.assertEqual(self.rows(apps), before)
        with self.assertRaises(IntegrityError):  # the old rule is back
            apps.get_model("osm", "SkiAreaNetworkMember").objects.create(
                ski_area_network_id=network.pk, member_id=area.pk
            )
