"""Listed prices: offers, ranges of day tickets and comparison rates, their admin and "Prices to check"."""

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from djmoney.money import Money

from api.tests.support import make_activity
from cost.models import ComparisonRate, PassOffer, TicketPrice
from cost.price_check import prices_to_check
from osm.models import SkiArea, SkiAreaNetwork

# In the season 2025/26, whose 1 February is in 2026
TODAY = date(2025, 12, 15)
FIRST, LAST = date(2025, 7, 1), date(2026, 6, 30)


def area(number, name):
    return SkiArea.objects.create(osm_id=number, name=name)


def chf(amount):
    return Money(amount, "CHF")


class Constraints(TestCase):
    """Each rule with its own text in forms (``full_clean``) and in the database."""

    def setUp(self):
        self.area = area(1, "Fictive Alps")
        self.network = SkiAreaNetwork.objects.create(name="Fictive Card")
        self.user = User.objects.create_user("u")

    def ticket(self, **fields):
        return TicketPrice(
            **{"skiarea": self.area, "price": chf(50), "valid_from": FIRST, "valid_until": LAST, **fields}
        )

    def offer(self, **fields):
        return PassOffer(
            **{"skiarea": self.area, "price": chf(500), "valid_from": FIRST, "valid_until": LAST, **fields}
        )

    def rate(self, **fields):
        return ComparisonRate(**{"currency": "EUR", "valid_from": FIRST, "chf": Decimal("0.95"), **fields})

    def refused(self, row, constraint, text):
        with self.subTest(constraint=constraint):
            with self.assertRaisesMessage(ValidationError, text):
                row.full_clean()
            with self.assertRaisesMessage(IntegrityError, constraint), transaction.atomic():
                row.save()

    def test_day_ticket_ranges(self):
        low = "The highest price must not be below the price."
        self.refused(self.ticket(price_high=Decimal("49.99")), "cost_ticket_price_high_not_below", low)
        general = "Only a general price can have a highest price."
        self.refused(self.ticket(price_high=60, user=self.user), "cost_ticket_price_high_general_only", general)
        for row in (self.ticket(price_high=50), self.ticket(user=self.user, valid_from=date(2027, 1, 1))):
            row.valid_until = max(row.valid_until, row.valid_from)
            row.full_clean()
            row.save()

    def test_offers(self):
        refused = self.refused
        target = "Choose either a ski area or a ski area network."
        refused(self.offer(skiarea=None), "cost_offer_one_target", target)
        refused(self.offer(skiarea_network=self.network), "cost_offer_one_target", target)
        order = "Valid until must not be before valid from."
        refused(self.offer(valid_until=date(2025, 6, 30)), "cost_offer_dates_in_order", order)
        refused(self.offer(price=chf(-1)), "cost_offer_price_not_negative", "The price must not be negative.")
        early = {"presale_until": date(2025, 10, 31)}
        negative = "The pre-sale price must not be negative."
        refused(self.offer(presale_price=-1, **early), "cost_offer_presale_not_negative", negative)
        both = "Fill in both the pre-sale price and its last day, or neither."
        refused(self.offer(presale_price=400), "cost_offer_presale_complete", both)
        refused(self.offer(**early), "cost_offer_presale_complete", both)
        above = "The pre-sale price must not be above the price."
        refused(self.offer(presale_price=501, **early), "cost_offer_presale_not_above", above)

        for covered in ({}, {"skiarea": None, "skiarea_network": self.network}):
            row = self.offer(presale_price=500, **early, **covered)
            row.full_clean()
            row.save()
        refused(self.offer(), "cost_offer_one_per_area_and_start", "This ski area already has an offer from this day.")
        refused(
            self.offer(skiarea=None, skiarea_network=self.network),
            "cost_offer_one_per_network_and_start",
            "This network already has an offer from this day.",
        )

    def test_overlapping_offers_are_refused_by_the_form_only(self):
        self.offer(valid_until=date(2026, 4, 30)).save()
        overlapping = self.offer(valid_from=date(2026, 4, 30))
        with self.assertRaisesMessage(ValidationError, "covers some of these days"):
            overlapping.full_clean()
        self.offer(valid_from=date(2026, 5, 1)).full_clean()
        self.offer(skiarea=area(2, "Other Alps")).full_clean()
        overlapping.save()

    def test_rates(self):
        self.refused(self.rate(chf=0), "cost_rate_positive", "The value must be more than 0.")
        self.refused(self.rate(currency="CHF"), "cost_rate_not_chf", "CHF needs no rate.")
        self.rate(currency="JPY", chf=Decimal("0.005512")).save()
        self.assertEqual(ComparisonRate.objects.get().chf, Decimal("0.005512"))
        self.rate().save()
        same = "This currency already has a rate from this day."
        self.refused(self.rate(), "cost_rate_one_per_currency_and_start", same)

    def test_offers_go_with_their_area_or_network(self):
        self.offer().save()
        self.offer(skiarea=None, skiarea_network=self.network).save()
        self.network.delete()
        self.area.delete()
        self.assertFalse(PassOffer.objects.exists())


class AdminTestCase(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("staff", "staff@example.com", "x"))
        self.area = area(1, "Fictive Alps")
        area(2, "Unrelated Peak")

    def submit(self, model, data, row=None, **extra):
        url = reverse(f"admin:cost_{model}_change", args=[row.pk]) if row else reverse(f"admin:cost_{model}_add")
        return self.client.post(url, {**data, **extra})


class Entering(AdminTestCase):
    def test_an_offer_is_entered_changed_and_copied(self):
        data = {
            "skiarea": self.area.pk,
            "price_0": "500",
            "price_1": "EUR",
            "valid_from": "2025-07-01",
            "valid_until": "2026-06-30",
            "presale_price": "450",
            "presale_until": "2025-10-31",
            "source_url": "https://example.com/prices",
        }
        self.assertEqual(self.submit("passoffer", data).status_code, 302)
        offer = PassOffer.objects.get()
        self.assertEqual(self.submit("passoffer", data, offer, price_0="520").status_code, 302)
        copy = {"valid_from": "2026-07-01", "valid_until": "2027-06-30", "_saveasnew": "1"}
        response = self.submit("passoffer", data, offer, **copy)
        self.assertContains(response, "already has this pre-sale day")
        self.assertEqual(PassOffer.objects.count(), 1)
        response = self.submit("passoffer", data, offer, presale_until="2026-10-31", **copy)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(PassOffer.objects.order_by("valid_from").values_list("price", "valid_from")),
            [(Decimal(520), date(2025, 7, 1)), (Decimal(500), date(2026, 7, 1))],
        )
        response = self.submit("passoffer", data, valid_from="2026-06-30", valid_until="2027-06-30")
        self.assertContains(response, "covers some of these days")

        listed = reverse("admin:cost_passoffer_changelist")
        response = self.client.get(listed)
        self.assertContains(response, "2025/26")
        self.assertContains(response, "2026/27")
        response = self.client.get(listed, {"season": "2026"})
        self.assertEqual([o.valid_from for o in response.context["cl"].result_list], [date(2026, 7, 1)])
        self.assertEqual(self.client.get(listed, {"season": "x"}).status_code, 200)

    def test_the_season_of_an_offer_that_starts_before_july(self):
        june = PassOffer.objects.create(
            skiarea=self.area, price=500, valid_from=date(2025, 6, 1), valid_until=date(2026, 5, 31)
        )
        listed = reverse("admin:cost_passoffer_changelist")
        response = self.client.get(listed)
        self.assertContains(response, "2025/26")
        self.assertNotContains(response, "2024/25")
        found = self.client.get(listed, {"season": "2025"}).context["cl"].result_list
        self.assertEqual(list(found), [june])
        self.assertEqual(list(self.client.get(listed, {"season": "2024"}).context["cl"].result_list), [])
        for value in ("\u00b2", "9" * 5000, "0", ""):
            with self.subTest(season=value[:5]):
                self.assertEqual(self.client.get(listed, {"season": value}).status_code, 200)

    def test_a_pre_sale_day_belongs_to_one_offer_of_a_target(self):
        network = SkiAreaNetwork.objects.create(name="Fictive Card")
        early = {"price": 500, "presale_price": 450, "presale_until": date(2025, 10, 15)}
        first = PassOffer.objects.create(skiarea=self.area, valid_from=FIRST, valid_until=LAST, **early)
        later = {"valid_from": date(2026, 11, 1), "valid_until": date(2027, 4, 30), **early}
        with self.assertRaises(ValidationError) as raised:
            PassOffer(skiarea=self.area, **later).full_clean()
        self.assertEqual(list(raised.exception.message_dict), ["presale_until"])
        PassOffer(skiarea_network=network, **later).full_clean()
        first.full_clean()

    def test_a_new_offer_starts_with_the_dates_of_the_last_one(self):
        add = reverse("admin:cost_passoffer_add")

        def dates(**params):
            form = self.client.get(add, params).context["adminform"].form
            return form["valid_from"].value(), form["valid_until"].value()

        self.assertEqual(dates(), (None, None))
        network = SkiAreaNetwork.objects.create(name="Fictive Card")
        PassOffer.objects.create(
            skiarea=self.area, price=1, valid_from=date(2026, 11, 1), valid_until=date(2027, 4, 30)
        )
        PassOffer.objects.create(
            skiarea_network=network, price=1, valid_from=date(2026, 10, 1), valid_until=date(2027, 5, 31)
        )
        self.assertEqual(dates(), (date(2026, 10, 1), date(2027, 5, 31)))
        self.assertEqual(dates(valid_from="2028-01-01"), ("2028-01-01", date(2027, 5, 31)))
        self.assertIsNone(self.client.get(add).context["adminform"].form["presale_until"].value())

    def test_the_forms_say_what_to_fill_in(self):
        add = reverse("admin:cost_passoffer_add")
        response = self.client.get(add)
        self.assertContains(response, "Ski area network:")
        self.assertContains(response, "Fill in this or the network, not both.")
        self.assertContains(response, "Fill in this or the ski area, not both.")
        for model, field in (
            ("passoffer", "valid_from"),
            ("ticketprice", "valid_until"),
            ("comparisonrate", "valid_from"),
        ):
            with self.subTest(model=model):
                response = self.submit(model, {field: "1.11.26x"})
                self.assertContains(response, "for example 2026-11-01")

    def test_a_range_is_entered_changed_and_copied(self):
        data = {
            "skiarea": self.area.pk,
            "price_0": "50",
            "price_1": "CHF",
            "price_high": "80",
            "valid_from": "2025-07-01",
            "valid_until": "2026-06-30",
        }
        response = self.submit("ticketprice", data, price_high="40")
        self.assertContains(response, "The highest price must not be below the price.")
        self.assertEqual(self.submit("ticketprice", data).status_code, 302)
        row = TicketPrice.objects.get()
        self.assertEqual(self.submit("ticketprice", data, row, price_high="85").status_code, 302)
        response = self.submit(
            "ticketprice", data, row, valid_from="2026-07-01", valid_until="2027-06-30", _saveasnew="1"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(TicketPrice.objects.order_by("valid_from").values_list("price", "price_high", "user")),
            [(Decimal(50), Decimal(85), None), (Decimal(50), Decimal(80), None)],
        )

    def test_a_rate_is_entered_changed_and_copied(self):
        data = {"currency": "EUR", "valid_from": "2025-07-01", "chf": "0.95"}
        self.assertContains(self.submit("comparisonrate", data, currency="CHF"), "CHF needs no rate.")
        self.assertEqual(self.submit("comparisonrate", data).status_code, 302)
        row = ComparisonRate.objects.get()
        self.assertEqual(self.submit("comparisonrate", data, row, chf="0.94").status_code, 302)
        response = self.submit("comparisonrate", data, row, valid_from="2026-07-01", _saveasnew="1")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ComparisonRate.objects.count(), 2)
        self.assertContains(self.client.get(reverse("admin:cost_comparisonrate_changelist")), "0.940000")

    def test_each_stored_row_offers_a_copy(self):
        fields = {"valid_from": FIRST}
        rows = (
            PassOffer.objects.create(skiarea=self.area, price=500, valid_until=LAST, **fields),
            TicketPrice.objects.create(skiarea=self.area, price=50, price_high=80, valid_until=LAST, **fields),
            ComparisonRate.objects.create(currency="EUR", chf=1, **fields),
        )
        for row in rows:
            with self.subTest(model=row._meta.model_name):
                url = reverse(f"admin:cost_{row._meta.model_name}_change", args=[row.pk])
                self.assertContains(self.client.get(url), 'name="_saveasnew"')

    def test_areas_are_found_by_typing(self):
        for model in ("ticketprice", "passoffer", "seasonpass"):
            with self.subTest(model=model):
                response = self.client.get(reverse(f"admin:cost_{model}_add"))
                self.assertContains(response, "admin-autocomplete")
                self.assertNotContains(response, "Unrelated Peak")
                found = self.client.get(
                    reverse("admin:autocomplete"),
                    {"term": "fictive", "app_label": "cost", "model_name": model, "field_name": "skiarea"},
                )
                self.assertEqual([row["text"] for row in found.json()["results"]], ["Fictive Alps"])

    def test_a_users_own_price_is_neither_listed_nor_editable(self):
        user = User.objects.create_user("skier")
        fields = {"skiarea": self.area, "valid_from": FIRST, "valid_until": LAST}
        own = TicketPrice.objects.create(price=33, name="paid by a skier", user=user, **fields)
        general = TicketPrice.objects.create(price=60, name="general", **fields)
        listed = self.client.get(reverse("admin:cost_ticketprice_changelist"))
        self.assertEqual(list(listed.context["cl"].result_list), [general])
        self.assertNotContains(listed, "paid by a skier")
        data = {"skiarea": self.area.pk, "price_0": "1", "price_1": "CHF", "valid_from": "2025-07-01"}
        for url in ("change", "delete", "history"):
            response = self.client.get(reverse(f"admin:cost_ticketprice_{url}", args=[own.pk]))
            self.assertRedirects(response, reverse("admin:index"), msg_prefix=url)
        self.submit("ticketprice", {**data, "valid_until": "2026-06-30"}, own)
        self.client.post(
            reverse("admin:cost_ticketprice_changelist"),
            {"action": "delete_selected", "_selected_action": [own.pk], "post": "yes"},
        )
        own.refresh_from_db()
        self.assertEqual(own.price, chf(33))
        # The form has no user: a new row is general
        self.assertNotIn(
            "user", self.client.get(reverse("admin:cost_ticketprice_add")).context["adminform"].form.fields
        )


class PricesToCheck(AdminTestCase):
    url = "admin:cost_ticketprice_check"

    def setUp(self):
        super().setUp()
        now = mock.patch("django.utils.timezone.now", return_value=datetime(2025, 12, 15, 12, tzinfo=timezone.utc))
        now.start()
        self.addCleanup(now.stop)
        self.client.force_login(User.objects.get(username="staff"))
        self.skier = User.objects.create_user("invented-skier")
        self.never, self.older = self.area, area(3, "Old Price Valley")
        self.priced, self.long_ago = area(4, "Priced Ridge"), area(5, "Skied Long Ago")
        this_season, last_season = date(2025, 12, 1), date(2025, 1, 10)
        for skied, day in ((self.never, this_season), (self.older, last_season), (self.priced, this_season)):
            self.ski(skied, day)
        self.ski(self.long_ago, date(2024, 1, 10))
        self.price(self.older, date(2023, 7, 1), date(2024, 6, 30), 40)
        self.price(self.older, date(2024, 7, 1), date(2025, 10, 31), 45, price_high=70)
        self.price(self.priced, date(2026, 2, 1), date(2026, 2, 1), 55)
        self.price(self.never, FIRST, LAST, 20, user=self.skier)  # what a user paid is no general price

    def ski(self, where, day):
        noon = datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc)
        make_activity(self.skier, ski_area=where, start_time=noon)

    def price(self, where, first, last, amount, **fields):
        return TicketPrice.objects.create(skiarea=where, price=amount, valid_from=first, valid_until=last, **fields)

    def test_the_two_groups(self):
        check = prices_to_check(TODAY)
        self.assertEqual(check.day, date(2026, 2, 1))
        self.assertEqual([row.area.name for row in check.missing], ["Fictive Alps", "Old Price Valley"])
        never, older = check.missing
        self.assertEqual((never.older, never.valid_from, never.valid_until), (None, FIRST, LAST))
        self.assertEqual((older.older.price, older.valid_from, older.valid_until), (chf(45), date(2025, 11, 1), LAST))

    def test_the_first_and_last_day_of_the_two_seasons(self):
        inside, outside = area(6, "Edge In"), area(7, "Edge Out")
        self.ski(inside, date(2024, 7, 1))
        self.ski(outside, date(2024, 6, 30))
        names = [row.area.name for row in prices_to_check(TODAY).missing]
        self.assertIn("Edge In", names)
        self.assertNotIn("Edge Out", names)

    def test_a_later_price_ends_what_the_new_one_can_cover(self):
        self.price(self.never, date(2026, 3, 1), LAST, 30)
        [never, _] = prices_to_check(TODAY).missing
        self.assertEqual((never.older.price, never.valid_from, never.valid_until), (chf(30), FIRST, date(2026, 2, 28)))

    def test_the_page_links_to_the_filled_in_form(self):
        response = self.client.get(reverse(self.url))
        self.assertContains(response, "Never had one")
        self.assertContains(response, "Only an older one")
        self.assertContains(response, "1 February 2026")
        self.assertContains(response, "31 October 2025")
        self.assertNotContains(response, "Priced Ridge")
        self.assertNotContains(response, "Skied Long Ago")
        self.assertNotContains(response, "invented-skier")
        [(row, url)] = response.context["older"]
        self.assertContains(response, url.replace("&", "&amp;"))
        form = self.client.get(url).context["adminform"].form
        self.assertEqual(
            (form["skiarea"].value(), form["valid_from"].value(), form["valid_until"].value()),
            (str(self.older.pk), "2025-11-01", "2026-06-30"),
        )
        listed = self.client.get(reverse("admin:cost_ticketprice_changelist"))
        self.assertContains(listed, reverse(self.url))

    def test_staff_with_the_right_only(self):
        url = reverse(self.url)
        self.client.force_login(self.skier)
        self.assertRedirects(
            self.client.get(url), f"{reverse('admin:login')}?next={url}", fetch_redirect_response=False
        )
        staff = User.objects.create_user("helper", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(url).status_code, 403)
        staff.user_permissions.add(Permission.objects.get(codename="view_ticketprice"))
        self.assertEqual(self.client.get(url).status_code, 200)


class MigrationForwardsAndBack(TransactionTestCase):
    BEFORE = [("cost", "0004_alter_seasonpass_price_currency_and_more")]
    AFTER = [("cost", "0005_listed_prices")]

    def migrate(self, targets):
        MigrationExecutor(connection).migrate(targets)
        return MigrationExecutor(connection).loader.project_state(targets).apps

    def restore(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def rows(self, apps, *fields):
        return list(apps.get_model("cost", "TicketPrice").objects.order_by("pk").values(*fields))

    def test_no_row_changes_forwards_and_back(self):
        self.addCleanup(self.restore)
        apps = self.migrate(self.BEFORE)
        where = apps.get_model("osm", "SkiArea").objects.create(osm_id=1, name="Fictive Alps")
        apps.get_model("cost", "TicketPrice").objects.create(
            skiarea=where, price=50, valid_from=FIRST, valid_until=LAST
        )
        fields = [field.attname for field in apps.get_model("cost", "TicketPrice")._meta.concrete_fields]
        before = self.rows(apps, *fields)

        after = self.migrate(self.AFTER)
        self.assertEqual(self.rows(after, *fields), before)
        self.assertEqual(self.rows(after, "price_high"), [{"price_high": None}])
        self.assertEqual(self.rows(self.migrate(self.BEFORE), *fields), before)
        tables = connection.introspection.table_names()
        self.assertNotIn("cost_passoffer", tables)
        self.assertNotIn("cost_comparisonrate", tables)
