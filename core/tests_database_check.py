"""The daily database check (core/database_check.py): what it finds, how often it reports it and what it says."""

import json
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from celery import current_app
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings

from core import database_check, error_reports
from core.tasks import check_database, send_error_report

SORTING = "DatabaseSortingVersionChanged"
POSTGIS = "PostgisVersionChanged"
FAILED = "DatabaseCheckFailed"
DAY_ONE = datetime(2030, 3, 1, 6, 20, tzinfo=timezone.utc)
BROKEN_SQL = "SELECT secret_column FROM missing_table"


def change_sorting_version(value="2.30"):
    """Rolled back with the test's transaction."""
    with connection.cursor() as cursor:
        cursor.execute("UPDATE pg_database SET datcollversion = %s WHERE datname = current_database()", [value])


def change_postgis_version(value="0.1"):
    with connection.cursor() as cursor:
        cursor.execute("UPDATE pg_extension SET extversion = %s WHERE extname = 'postgis'", [value])


def recorded_sorting_version():
    with connection.cursor() as cursor:
        cursor.execute("SELECT datcollversion FROM pg_database WHERE datname = current_database()")
        return cursor.fetchone()[0]


@override_settings(
    ERROR_REPORT_EMAIL="owner@example.com", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
)
class CheckTestCase(TestCase):
    def setUp(self):
        cache.clear()
        error_reports.reset()
        self.addCleanup(error_reports.reset)

    def run_on(self, day):
        """Run the check on day ``day`` (1 is the first); returns [(level, class name or None, message)]."""
        with patch("django.utils.timezone.now", return_value=DAY_ONE + timedelta(days=day - 1)):
            with self.assertLogs("core.database_check", "INFO") as logs:
                database_check.run()
        return [(r.levelname, r.exc_info[0].__name__ if r.exc_info else None, r.getMessage()) for r in logs.records]

    def level_on(self, day, finding=SORTING):
        [level] = [level for level, name, _ in self.run_on(day) if name == finding]
        return level


class FindingTests(CheckTestCase):
    def test_nothing_to_report(self):
        self.assertEqual(self.run_on(1), [("INFO", None, "Database check: ok")])

    def test_no_recorded_sorting_version(self):
        change_sorting_version(None)
        self.assertEqual(self.run_on(1), [("INFO", None, "Database check: ok")])

    def test_sorting_version_differs(self):
        actual = recorded_sorting_version()
        change_sorting_version()
        self.assertEqual(
            self.run_on(1),
            [
                ("ERROR", SORTING, f"Database check: sorting version 2.30 recorded, {actual} provided"),
                ("INFO", None, "Database check: 1 findings"),
            ],
        )

    def test_both_versions_differ(self):
        change_sorting_version()
        change_postgis_version()
        records = self.run_on(1)
        self.assertEqual([(level, name) for level, name, _ in records][:2], [("ERROR", SORTING), ("ERROR", POSTGIS)])
        self.assertRegex(records[1][2], r"^Database check: PostGIS 0\.1 installed, 3\.\S+ available$")
        self.assertEqual(records[2], ("INFO", None, "Database check: 2 findings"))

    def test_failing_query_leaves_the_other_and_its_own_memory(self):
        change_sorting_version()
        change_postgis_version()
        self.run_on(1)
        with patch.object(database_check, "SORTING_SQL", BROKEN_SQL):
            records = self.run_on(2)
        self.assertEqual(
            [(level, name) for level, name, _ in records], [("ERROR", POSTGIS), ("ERROR", FAILED), ("INFO", None)]
        )
        self.assertEqual(records[1][2], "Database check: the query failed for: sorting")
        self.assertIsNotNone(cache.get(f"zz-database-check:{SORTING}"))
        # Its memory is as before the failure: the second report is still due
        self.assertEqual(self.level_on(3), "ERROR")

    def test_both_queries_failing_are_one_finding(self):
        with patch.object(database_check, "SORTING_SQL", BROKEN_SQL):
            with patch.object(database_check, "POSTGIS_SQL", BROKEN_SQL):
                records = self.run_on(1)
        self.assertEqual(
            records[0], ("ERROR", FAILED, "Database check: the query failed for: sorting, PostGIS"), records
        )
        self.assertEqual(records[1:], [("INFO", None, "Database check: 1 findings")])

    def test_failed_check_is_forgotten_only_when_both_queries_work(self):
        key = f"zz-database-check:{FAILED}"
        with patch.object(database_check, "POSTGIS_SQL", BROKEN_SQL):
            self.run_on(1)
        self.assertIsNotNone(cache.get(key))
        self.run_on(2)
        self.assertIsNone(cache.get(key))


class RepeatTests(CheckTestCase):
    def setUp(self):
        super().setUp()
        change_sorting_version()

    def test_error_on_days_1_2_9_16(self):
        errors = [day for day in range(1, 24) if self.level_on(day) == "ERROR"]
        self.assertEqual(errors, [1, 2, 9, 16, 23])

    def test_second_run_of_a_day_is_a_warning(self):
        self.assertEqual([self.level_on(1), self.level_on(1)], ["ERROR", "WARNING"])

    def test_missed_second_day_is_made_up(self):
        self.assertEqual([self.level_on(day) for day in (1, 4, 5, 11)], ["ERROR", "ERROR", "WARNING", "ERROR"])

    def test_gone_and_back_is_new(self):
        actual = recorded_sorting_version()
        for day, level in ((1, "ERROR"), (2, "ERROR"), (3, "WARNING")):
            self.assertEqual(self.level_on(day), level)
        change_sorting_version(None)
        self.run_on(4)
        change_sorting_version(actual)
        self.assertEqual(self.level_on(5), "ERROR")

    def test_cleared_cache_reports_again(self):
        self.level_on(1)
        cache.clear()
        self.assertEqual(self.level_on(1), "ERROR")

    def test_broken_cache_reports_every_day(self):
        for method in ("add", "get", "set"):
            with self.subTest(method):
                cache.clear()
                self.level_on(1)
                with patch.object(cache, method, side_effect=DatabaseError("cache is away")):
                    self.assertEqual([self.level_on(day) for day in (2, 3)], ["ERROR", "ERROR"])

    def test_cache_that_stores_nothing_reports_every_day(self):
        with patch.object(cache, "add", return_value=False):
            self.assertEqual([self.level_on(day) for day in (1, 2, 3)], ["ERROR"] * 3)

    def test_cache_that_cannot_delete_does_not_stop_the_check(self):
        with patch.object(cache, "delete", side_effect=DatabaseError("cache is away")):
            self.assertEqual(self.run_on(1)[-1], ("INFO", None, "Database check: 1 findings"))

    @override_settings(ERROR_REPORT_EMAIL="")
    def test_without_mails_an_error_every_day_and_nothing_stored(self):
        self.assertEqual([self.level_on(day) for day in (1, 1, 2, 3)], ["ERROR"] * 4)
        self.assertIsNone(cache.get(f"zz-database-check:{SORTING}"))


class MailTests(CheckTestCase):
    """The whole way: the log record, the report and the mail. Only the broker is left out."""

    def setUp(self):
        super().setUp()
        patcher = patch.object(
            error_reports, "_publish", side_effect=lambda payload: send_error_report(json.loads(json.dumps(payload)))
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_check(self, day=1):
        error_reports.reset()  # a new day: the process has queued nothing within the hour
        with patch("django.utils.timezone.now", return_value=DAY_ONE + timedelta(days=day - 1)):
            database_check.run()

    def test_one_mail_for_each_finding_without_names_addresses_or_errors(self):
        change_sorting_version()
        change_postgis_version()
        self.run_check()
        self.run_check()
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn(f"core.database_check.{SORTING}", mail.outbox[0].subject)
        self.assertIn(f"core.database_check.{POSTGIS}", mail.outbox[1].subject)
        for sent in mail.outbox:
            self.assertNotIn(connection.settings_dict["NAME"], sent.subject + sent.body)
            self.assertNotIn("2.30", sent.body)

    def test_failed_query_mails_without_the_text_of_the_error(self):
        console = next(h for h in logging.getLogger("core").handlers if type(h) is logging.StreamHandler)
        lines = []
        with patch.object(console, "emit", side_effect=lambda record: lines.append(console.format(record))):
            with patch.object(database_check, "SORTING_SQL", BROKEN_SQL):
                self.run_check()
        [sent] = mail.outbox
        self.assertIn(FAILED, sent.subject)
        everything = sent.subject + sent.body + "".join(lines)
        self.assertIn("the query failed for: sorting", everything)
        for part in ("missing_table", "secret_column", "does not exist", connection.settings_dict["NAME"]):
            self.assertNotIn(part, everything)

    def test_lost_first_mail_goes_out_on_day_two(self):
        change_sorting_version()
        with patch("django.core.mail.send_mail", side_effect=OSError("mail server away")):
            self.run_check(day=1)
        self.assertEqual(mail.outbox, [])
        self.run_check(day=2)
        self.assertEqual(len(mail.outbox), 1)


class ScheduleTests(TestCase):
    def test_runs_daily_at_0620_utc(self):
        entry = settings.CELERY_BEAT_SCHEDULE["database-check"]
        self.assertEqual(entry["task"], check_database.name)
        self.assertIn(entry["task"], current_app.tasks)
        self.assertEqual((entry["schedule"].hour, entry["schedule"].minute), ({6}, {20}))
        self.assertEqual(entry["schedule"].day_of_week, set(range(7)))
        self.assertTrue(check_database.ignore_result)

    def test_task_runs_the_check(self):
        with patch.object(database_check, "run") as run:
            check_database()
        run.assert_called_once_with()
