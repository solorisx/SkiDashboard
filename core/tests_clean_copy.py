"""``manage.py clean_copy``: what it refuses, what it removes and what the parser comparisons still find."""

import io
import re
from datetime import date, timedelta
from fnmatch import fnmatch
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from allauth.account.models import EmailAddress, EmailConfirmation
from allauth.mfa.models import Authenticator
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from activities.models import Activity, IgnoredSource, PolarConnection, StoredTrack, StravaSyncSettings, UploadedFile
from activities.models import RideCorrection, Trip
from core.management.commands.clean_copy import CLEAN, EMPTY, KEEP, SUFFIX, all_columns, unlisted
from core.models import DataDownload, DataDownloadPart, UserProfile
from core.tests_compare_parse import CompareParseTestCase
from cost.models import SeasonPass, TicketPrice
from osm.models import SkiArea

MARK = "zebra"


def sql(statement, params=None):
    with connection.cursor() as cursor:
        cursor.execute(statement, params)
        return cursor.fetchall() if cursor.description else None


def tables():
    with connection.cursor() as cursor:
        return all_columns(cursor)


def rows():
    """Every row of every table."""
    return {table: sql(f"SELECT t::text FROM {table} t ORDER BY 1") for table in tables()}


def marked():
    """Every column of the database that holds a mark, whatever its type."""
    found = set()
    for table, columns in tables().items():
        for column in columns:
            text = f'"{column}"::text'
            hexed = MARK.encode().hex()
            if sql(f"SELECT 1 FROM {table} WHERE {text} ILIKE '%{MARK}%' OR {text} LIKE '%{hexed}%' LIMIT 1"):
                found.add(f"{table}.{column}")
    return found


def cleaned_columns():
    """The text, JSON and binary columns the command empties or rewrites."""
    return {
        f"{table}.{column}"
        for table, columns in tables().items()
        for column, to_list in columns.items()
        if to_list and (table in EMPTY or column in CLEAN.get(table, {}))
    }


def clean(*args):
    # The test's own rows still have foreign keys to check at the commit; TRUNCATE wants that done
    sql("SET CONSTRAINTS ALL IMMEDIATE")
    sql("SET CONSTRAINTS ALL DEFERRED")
    out = io.StringIO()
    call_command("clean_copy", *args, stdout=out)
    return out.getvalue()


class CopyTestCase(CompareParseTestCase):
    """Two users with a day each (and one without) and a row in every table that is cleaned."""

    def setUp(self):
        super().setUp()
        self.name = connection.settings_dict["NAME"]
        any_name = patch("core.management.commands.clean_copy.SUFFIX", "")  # the test database has its own name
        any_name.start()
        self.addCleanup(any_name.stop)
        self.other = self.user.__class__.objects.create_user("someone", "someone@example.com")
        UserProfile.objects.create(user=self.other, premium_granted_by=self.user)
        UserProfile.objects.filter(user=self.user).update(
            is_premium=True, premium_granted_by=self.other, opt_in_newsletter=True, opt_in_strava_write=True
        )
        now = timezone.now()
        self.user.__class__.objects.update(last_login=now)
        UserProfile.objects.update(
            premium_granted_at=now, premium_expires_at=now + timedelta(days=9), last_strava_sync=now
        )
        self.day = self.import_day()
        self.other_day = self.import_day("tbar_laps", days=1, user=self.other)
        area = SkiArea.objects.first()
        dates = {"valid_from": date(2025, 1, 1), "valid_until": date(2025, 12, 31)}
        TicketPrice.objects.create(skiarea=area, price=70, name="Adult", **dates)
        app = SocialApp.objects.create(provider="strava")
        for user, activity in ((self.user, self.day), (self.other, self.other_day)):
            Activity.objects.filter(pk=activity.pk).update(
                trip=Trip.objects.create(
                    user=user, auto_name="Area", start_date=date(2025, 1, 1), end_date=date(2025, 1, 1)
                )
            )
            RideCorrection.objects.create(activity=activity, kind="lift_add", ride_id=1, activity_version=1)
            source = activity.sources.get()
            StoredTrack.objects.get_or_create(source=source, defaults={"data": b"track"})
            TicketPrice.objects.create(skiarea=area, price=60, user=user, **dates)
            SeasonPass.objects.create(skiarea=area, price=600, user=user, **dates)
            email = EmailAddress.objects.create(user=user, email=user.email)
            EmailConfirmation.objects.create(email_address=email, key=f"key{user.pk}")
            account = SocialAccount.objects.create(user=user, provider="strava", uid=str(user.pk))
            SocialToken.objects.create(account=account, app=app)
            Authenticator.objects.create(user=user, type="totp", data={})
            LogEntry.objects.create(user=user, action_flag=1)
            IgnoredSource.objects.create(user=user, provider="strava", external_id=str(user.pk))
            PolarConnection.objects.create(user=user, connected_on=now, expires_at=now)
            download = DataDownload.objects.create(user=user, requested_on=now)
            DataDownloadPart.objects.create(download=download, number=1, data=b"", size_bytes=0)
        StravaSyncSettings.objects.create(enable_scheduled_sync=True, enable_webhook_sync=True)
        sql("INSERT INTO django_session VALUES ('key', '', now())")
        sql("DELETE FROM django_cache_table")
        sql("INSERT INTO django_cache_table VALUES ('key', '', now())")

    def plant(self):
        """A mark in every text, JSON and binary column that is cleaned."""
        for name in sorted(cleaned_columns()):
            table, column = name.split(".")
            kind = sql(
                "SELECT format_type(atttypid, NULL) FROM pg_attribute WHERE attrelid = %s::regclass AND attname = %s",
                [table, column],
            )[0][0]
            own = "" if table in ("django_session", "django_cache_table") else " || id"  # some have to differ
            value = {"jsonb": f"'\"{MARK}\"'::jsonb", "bytea": f"'{MARK}'::bytea"}.get(kind, f"'{MARK}'{own}")
            where = " WHERE user_id IS NOT NULL" if table == "cost_ticketprice" else ""
            sql(f"UPDATE {table} SET {column} = {value}{where}")
        self.assertEqual(marked(), cleaned_columns())


class ListTests(TestCase):
    def test_every_table_and_column_is_listed(self):
        self.assertEqual(unlisted(tables()), [])

    def test_every_listed_name_exists(self):
        existing = tables()
        self.assertEqual(set(existing), {*EMPTY, *KEEP})
        self.assertLessEqual(set(CLEAN), set(KEEP))
        for table, columns in KEEP.items():
            with self.subTest(table):
                self.assertLessEqual({*columns.split(), *CLEAN.get(table, ())}, set(existing[table]))
                self.assertFalse(set(columns.split()) & set(CLEAN.get(table, ())))

    def test_a_new_column_about_a_person_is_looked_at(self):
        # Of any type, also a date or a number: decide whether it says who somebody is, then list or add it here
        plain = {
            "auth_user": "id is_active is_staff is_superuser",
            "core_userprofile": "id user_id beta_tester dark_mode max_strava_sync metric_units premium_expiry_30d_notified "
            "premium_expiry_7d_notified profile_confirmed season_start_day season_start_month strava_read_private",
        }
        existing = tables()
        for table, columns in plain.items():
            with self.subTest(table):
                listed = {*KEEP[table].split(), *CLEAN.get(table, ())}
                self.assertEqual(set(existing[table]) - listed, set(columns.split()))

    def test_the_dev_guide_leaves_the_same_tables_out_of_a_dump(self):
        guide = (Path(settings.BASE_DIR) / "docs" / "dev-guide.md").read_text(encoding="utf-8")
        section = guide.split("#### Running it on a copy of the production database")[1].split("\n###")[0]
        patterns = re.findall(r"--exclude-table-data='([^']+)'", section)
        left_out = {table for table in tables() if any(fnmatch(table, pattern) for pattern in patterns)}
        self.assertEqual(left_out, set(EMPTY))


class RefusalTests(CopyTestCase):
    def assert_refused(self, reason, *args):
        before = rows()
        with self.assertRaisesRegex(CommandError, reason):
            clean(*(args or (self.name, "--keep-user", str(self.user.pk))))
        self.assertEqual(rows(), before)

    @override_settings(ON_CLOUD=True)
    def test_the_cloud(self):
        self.assert_refused("cloud")

    def test_a_host_that_is_not_local(self):
        for host in ("db.example.com", "10.0.0.5", "localhost,db.example.com"):
            with self.subTest(host), patch.dict(connection.settings_dict, {"HOST": host}):
                self.assert_refused("not local")

    def test_a_connection_that_leads_elsewhere(self):
        for host, address in (("", "8.8.8.8"), ("localhost", "10.0.0.5"), ("db", "8.8.8.8")):
            info = SimpleNamespace(hostaddr=address)
            with (
                self.subTest(host),
                patch.dict(connection.settings_dict, {"HOST": host}),
                patch("psycopg.Connection.info", info),
            ):
                self.assert_refused("not local")

    def test_another_database(self):
        self.assert_refused("another database", "other", "--keep-all-days")
        with patch.dict(connection.settings_dict, {"NAME": "other"}):
            self.assert_refused("connected to another database", "other", "--keep-all-days")

    def test_a_name_that_is_not_a_copys(self):
        with patch("core.management.commands.clean_copy.SUFFIX", SUFFIX):
            self.assert_refused("must end in _copy", self.name, "--keep-all-days")
            # The server's own answer counts, not the settings
            with patch.dict(connection.settings_dict, {"NAME": "ski_copy"}):
                self.assert_refused("must end in _copy", "ski_copy", "--keep-all-days")

    def test_an_unknown_user(self):
        self.assert_refused("no user", self.name, "--keep-user", "0")

    def test_neither_or_both_modes(self):
        self.assert_refused("required", self.name)
        self.assert_refused("not allowed", self.name, "--keep-all-days", "--keep-user", str(self.user.pk))

    def test_a_new_table(self):
        sql("CREATE TABLE core_letter (id int)")
        self.assert_refused(r"not known in clean_copy.py: core_letter\. .* drop it .* list it")

    def test_a_table_of_another_schema(self):
        sql("CREATE SCHEMA extra")
        sql("CREATE TABLE extra.auth_user (id int)")
        self.assert_refused(r": extra.auth_user\.")

    def test_a_new_column(self):
        for kind in ("text", "jsonb", "bytea", "varchar(5)", "text[]", "inet", "bigint", "date", "geometry"):
            with self.subTest(kind):
                sql("SET CONSTRAINTS ALL IMMEDIATE")
                sql(f"ALTER TABLE auth_user ADD phone {kind}")
                self.assert_refused(r": auth_user.phone\. .* drop it .* list it")
                sql("ALTER TABLE auth_user DROP phone")

    def test_rows_of_a_deleted_user_that_would_be_left(self):
        for table, column in (("cost_seasonpass", "user_id"), ("activities_lap", "activity_id")):
            with self.subTest(table):
                sql("SET CONSTRAINTS ALL IMMEDIATE")
                key = sql(
                    """SELECT conname FROM pg_constraint
                    JOIN pg_attribute a ON attrelid = conrelid AND attnum = conkey[1]
                    WHERE contype = 'f' AND conrelid = %s::regclass AND attname = %s""",
                    [table, column],
                )[0][0]
                sql(f"ALTER TABLE {table} DROP CONSTRAINT {key}")
                self.assert_refused(f"would be left: .*{table}.{column}")


class CleaningTests(CopyTestCase):
    def assert_clean(self):
        self.assertEqual(marked(), set())
        for table in EMPTY:
            self.assertEqual(sql(f"SELECT count(*) FROM {table}"), [(0,)], table)
        self.user.refresh_from_db()
        self.assertFalse(self.user.check_password(MARK) or self.user.has_usable_password())
        for profile in UserProfile.objects.all():
            switches = (profile.opt_in_summary_email, profile.opt_in_newsletter, profile.opt_in_strava_write)
            self.assertEqual(switches, (False, False, False))
            dates = (profile.premium_granted_at, profile.premium_expires_at, profile.last_strava_sync)
            self.assertEqual(dates, (None, None, None))
            self.assertEqual({profile.created_on.year, profile.modified_on.year, profile.user.date_joined.year}, {2000})
            self.assertIsNone(profile.user.last_login)
        self.assertEqual(TicketPrice.objects.get(user=None).name, "Adult")

    def test_one_user_is_kept(self):
        self.plant()
        kept = {
            table: sql(f"SELECT count(*) FROM {table} WHERE activity_id = %s", [self.day.pk])
            for table in KEEP
            if "activity_id" in tables()[table]
        }

        self.assertIn("1 users and 1 days", clean(self.name, "--keep-user", str(self.user.pk)))

        self.assert_clean()
        self.assertEqual(list(Activity.objects.values_list("pk", flat=True)), [self.day.pk])
        for table, count in kept.items():
            self.assertEqual(sql(f"SELECT count(*) FROM {table}"), count, table)
        for table, columns in tables().items():
            if "user_id" in columns:
                others = sql(f"SELECT count(*) FROM {table} WHERE user_id <> %s", [self.user.pk])
                self.assertEqual(others, [(0,)], table)
        for model in (UploadedFile, StoredTrack, Trip, SeasonPass):
            self.assertEqual(model.objects.count(), 1, model)
        # The other user's price has not become a general one
        self.assertEqual(TicketPrice.objects.count(), 2)

    def test_all_days_are_kept(self):
        self.plant()
        before = {table: len(found) for table, found in rows().items() if table not in EMPTY}
        sampled = """SELECT DISTINCT tablename FROM pg_stats
            WHERE concat(most_common_vals, histogram_bounds) LIKE %s AND tablename <> ALL(%s)"""
        sql(f"ANALYZE {', '.join(KEEP)}")
        self.assertIn(("auth_user",), sql(sampled, [f"%{MARK}%", EMPTY]))

        self.assertIn("3 users and 2 days", clean(self.name, "--keep-all-days"))

        self.assert_clean()
        self.assertEqual({table: len(found) for table, found in rows().items() if table not in EMPTY}, before)
        self.assertEqual(sql(sampled, [f"%{MARK}%", EMPTY]), [])

    def test_a_membership_granted_by_a_deleted_user_stays(self):
        clean(self.name, "--keep-user", str(self.user.pk))
        profile = UserProfile.objects.get()
        self.assertEqual((profile.user, profile.is_premium, profile.premium_granted_by), (self.user, True, None))

    def test_a_membership_that_is_over_does_not_come_back(self):
        UserProfile.objects.filter(user=self.user).update(premium_expires_at=timezone.now() - timedelta(days=1))
        clean(self.name, "--keep-all-days")
        self.assertFalse(UserProfile.objects.get(user=self.user).is_premium_active())

    def test_a_dump_without_the_excluded_tables(self):
        clean(self.name, "--keep-all-days")
        clean(self.name, "--keep-all-days")  # empty
        sql("SET CONSTRAINTS ALL IMMEDIATE")
        sql(f"DROP TABLE {', '.join(EMPTY)}")
        self.assertIn("1 users", clean(self.name, "--keep-user", str(self.user.pk)))

    def test_an_older_release_without_a_column(self):
        sql("SET CONSTRAINTS ALL IMMEDIATE")
        sql("ALTER TABLE activities_uploadedfile DROP title")
        self.assertIn("1 users", clean(self.name, "--keep-user", str(self.user.pk)))

    def test_compare_parse_gives_the_same_result(self):
        StoredTrack.objects.all().delete()  # invented; the imported file is parsed
        self.run_compare("before", user=self.user.pk)
        before = (self.directory / "before.csv").read_bytes()
        for mode in (["--keep-all-days"], ["--keep-user", str(self.user.pk)]):
            clean(self.name, *mode)
            rows, summary = self.run_compare("after", user=self.user.pk)
            self.assertEqual((list(rows), summary["status"]), ([self.day.pk], {"ok": 1}))
            self.assertGreater(int(rows[self.day.pk]["new_lift_rides"]), 0)
            self.assertEqual((self.directory / "after.csv").read_bytes(), before)
