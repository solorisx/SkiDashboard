"""Database error texts, which can quote the failing row, never reach the log."""

import io
import json
import logging
import logging.config
import sys
from unittest import mock

import psycopg
from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import ProtectedError, RestrictedError
from django.test import SimpleTestCase, TestCase

from activities.celery import app, config_loggers
from core.logging_filters import RedactSecretsFilter, describe_database_error, without_database_message

PROBE = "constraint_probe_name"
CONSTRAINT = "auth_user_username_key"
SUMMARY = "IntegrityError (SQL state 23505)"


def insert_duplicate():
    """Violate a unique constraint. Postgres quotes the value in the message."""
    with transaction.atomic():
        User.objects.create(username=PROBE)


@app.task(name="core.tests_logging_filters.duplicate")
def duplicate_task():
    insert_duplicate()


def handlers_for_every_formatter():
    """One handler with the filter for each formatter in the settings."""
    configurator = logging.config.DictConfigurator(settings.LOGGING)
    handlers = {}
    for name, config in settings.LOGGING["formatters"].items():
        handler = logging.StreamHandler(io.StringIO())
        handler.setFormatter(configurator.configure_formatter(dict(config)))
        handler.addFilter(RedactSecretsFilter())
        handlers[name] = handler
    return handlers


class DatabaseErrorLogTests(TestCase):
    def setUp(self):
        User.objects.create(username=PROBE)
        self.logger = logging.getLogger("tests.database_errors")
        self.logger.propagate = False
        self.handlers = handlers_for_every_formatter()
        for handler in self.handlers.values():
            self.logger.addHandler(handler)
            self.addCleanup(self.logger.removeHandler, handler)

    def output(self):
        """What each formatter wrote since the last call."""
        written = {name: handler.stream.getvalue() for name, handler in self.handlers.items()}
        for handler in self.handlers.values():
            handler.setStream(io.StringIO())
        return written

    def assert_redacted(self, output, traceback=False):
        for name, text in output.items():
            with self.subTest(formatter=name):
                self.assertNotIn(PROBE, text)
                self.assertTrue(text)
                if traceback:
                    self.assertIn(f"{SUMMARY} constraint {CONSTRAINT}", text)
                    self.assertIn("insert_duplicate", text)

    def test_the_database_quotes_the_row(self):
        with self.assertRaises(IntegrityError) as raised:
            insert_duplicate()
        self.assertIn(PROBE, str(raised.exception))

    def test_exc_info_and_exception(self):
        for log in (
            lambda e: self.logger.error("Failed", exc_info=True),
            lambda e: self.logger.error("Failed", exc_info=e),
            lambda e: self.logger.exception("Failed: %s", e),
        ):
            try:
                insert_duplicate()
            except IntegrityError as error:
                log(error)
            self.assert_redacted(self.output(), traceback=True)

    def test_error_in_the_message(self):
        for log in (
            lambda e: self.logger.error(f"Failed: {e}"),
            lambda e: self.logger.error(f"Failed: {e!r}"),
            lambda e: self.logger.error("Failed: %s", e),
            lambda e: self.logger.error("Failed: %r", e),
            lambda e: self.logger.error("Failed: %s %r", e.__cause__, e.__cause__),
        ):
            try:
                insert_duplicate()
            except IntegrityError as error:
                log(error)
            output = self.output()
            self.assert_redacted(output)
            self.assertIn("(SQL state 23505)", output["simple"])
            self.assertTrue(output["simple"].startswith("ERROR Failed: "))

    def test_wrapped_in_another_error(self):
        def chained(error):
            raise RuntimeError(f"import failed: {error}") from error

        def implicit(error):
            raise RuntimeError(f"import failed: {error!r}")

        def holding(error):
            raise RuntimeError(error, "while importing")

        def silent(error):
            raise RuntimeError("import failed")

        for wrap in (chained, implicit, holding, silent):
            for message in ("%s", "%r", None):
                with self.subTest(wrap=wrap.__name__, message=message):
                    try:
                        try:
                            insert_duplicate()
                        except IntegrityError as error:
                            wrap(error)
                    except RuntimeError as wrapper:
                        if message:
                            self.logger.error(message, wrapper)
                        else:
                            self.logger.exception("Failed")
                    output = self.output()
                    self.assert_redacted(output, traceback=message is None)
                    if message is None:
                        self.assertIn("RuntimeError", output["simple"])
                        self.assertIn(wrap.__name__, output["simple"])

    def test_other_exceptions_are_logged_as_today(self):
        try:
            raise ValueError(PROBE)
        except ValueError as error:
            self.logger.exception("Failed: %r", error)
            expected = logging.Formatter().formatException(sys.exc_info())
        output = self.output()
        self.assertIn(f"Failed: ValueError('{PROBE}')\n{expected}", output["simple"])
        self.assertEqual(json.loads(output["json"])["exc_info"], expected)

    def test_exc_info_is_unchanged_and_an_earlier_text_is_replaced(self):
        try:
            insert_duplicate()
        except IntegrityError:
            exc_info = sys.exc_info()
        record = logging.LogRecord("tests", logging.ERROR, __file__, 1, "Failed", None, exc_info)
        logging.Formatter().format(record)  # a handler without the filter has cached the full text
        self.assertIn(PROBE, record.exc_text)
        RedactSecretsFilter().filter(record)
        self.assertIs(record.exc_info, exc_info)
        self.assertNotIn(PROBE, record.exc_text)

    def test_without_exc_info_no_traceback_is_added(self):
        try:
            insert_duplicate()
        except IntegrityError as error:
            self.logger.error("Failed: %s", error)
        output = self.output()
        self.assert_redacted(output)
        for name, text in output.items():
            with self.subTest(formatter=name):
                self.assertNotIn("Traceback", text)

    def test_an_error_that_is_only_the_cause(self):
        try:
            insert_duplicate()
        except IntegrityError as error:
            database_error = error
        try:
            # Raised after the except block: only __cause__ leads to the database error
            raise RuntimeError(f"import failed: {database_error}") from database_error
        except RuntimeError:
            self.logger.exception("Failed")
            self.logger.error("Failed: %s", sys.exc_info()[1])
        self.assert_redacted(self.output())

    def test_an_error_of_the_driver_itself(self):
        try:
            with transaction.atomic(), connection.connection.cursor() as cursor:
                cursor.execute("SELECT %s::integer", [PROBE])
        except psycopg.Error as error:
            self.assertIn(PROBE, str(error))
            self.logger.exception("Failed: %s", error)
        self.assert_redacted(self.output())

    def test_the_longer_text_is_replaced_first(self):
        outer = IntegrityError("duplicate key")
        outer.__cause__ = DatabaseError(f"duplicate key ({PROBE})")
        self.logger.error("Failed: %s, because %s", outer, outer.__cause__, exc_info=outer)
        self.assert_redacted(self.output())

    def test_the_traceback_starts_with_the_innermost_error_and_keeps_the_logged_frames(self):
        try:
            try:
                insert_duplicate()
            except IntegrityError as error:
                raise RuntimeError("import failed") from error
        except RuntimeError:
            exc_info = sys.exc_info()
        # As for Celery's errors after a time limit: the traceback is in exc_info, no longer on the exception
        exc_info[1].__traceback__ = None
        self.logger.error("Failed", exc_info=exc_info)
        text = self.output()["simple"]
        self.assertLess(text.index(SUMMARY), text.index("RuntimeError"))
        outer = text.split("which led to:")[-1]
        self.assertIn("test_the_traceback_starts_with", outer)

    def test_exceptions_that_lead_back_to_each_other(self):
        first, second = IntegrityError(""), ValueError("kept")
        first.__context__, second.__context__ = second, first
        self.logger.error("Failed: %s", second, exc_info=first)
        self.assertEqual(self.output()["simple"].splitlines()[0], "ERROR Failed: kept")

    def test_failure_inside_the_filter_keeps_the_line(self):
        for target, expected in (
            ("core.logging_filters._without_database_text", "Message left out"),
            ("core.logging_filters._traceback_without_messages", "Traceback left out"),
            ("core.logging_filters._chain", "Failed"),
        ):
            with self.subTest(target=target), mock.patch(target, side_effect=RuntimeError("bug")):
                try:
                    insert_duplicate()
                except IntegrityError:
                    self.logger.exception("Failed")
                for name, text in self.output().items():
                    self.assertIn(expected, text, name)

    def test_celery_raised_unexpected_line(self):
        logger = logging.getLogger("celery")
        for handler in self.handlers.values():
            logger.addHandler(handler)
            self.addCleanup(logger.removeHandler, handler)
        result = duplicate_task.apply()
        self.assertIsInstance(result.result, IntegrityError)
        output = self.output()
        self.assert_redacted(output, traceback=True)
        for name, text in output.items():
            with self.subTest(formatter=name):
                self.assertIn(f"raised unexpected: {SUMMARY}", text)

    def test_worker_handler(self):
        names = ("celery.worker", "celery.task", "celery.redirected")
        for name in names:
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            self.addCleanup(setattr, logger, "handlers", logger.handlers)
        with mock.patch("logging.config.dictConfig"):
            config_loggers()
        for name in names:
            with self.subTest(logger=name):
                (handler,) = logging.getLogger(name).handlers
                handler.setStream(stream := io.StringIO())
                with mock.patch.object(logging.getLogger("celery"), "handlers", []):
                    try:
                        insert_duplicate()
                    except IntegrityError as error:
                        logging.getLogger(name).error("Failed: %s", error, exc_info=True)
                line = json.loads(stream.getvalue())
                self.assertEqual(line["message"].split("\\n")[0], f"Failed: {SUMMARY}")
                self.assertNotIn(PROBE, stream.getvalue())

    def test_describe_names_the_constraint(self):
        try:
            insert_duplicate()
        except IntegrityError as error:
            described = describe_database_error(error)
        self.assertTrue(described.startswith(f"{SUMMARY} constraint {CONSTRAINT}\n"))
        self.assertNotIn(PROBE, described)


class WithoutDatabaseMessageTests(SimpleTestCase):
    def test_errors_that_need_a_second_argument(self):
        for error in (ProtectedError(PROBE, {PROBE}), RestrictedError(PROBE, {PROBE})):
            with self.subTest(error=type(error).__name__):
                redacted = without_database_message(error)
                self.assertIs(type(redacted), IntegrityError)
                self.assertNotIn(PROBE, f"{redacted} {redacted!r}")
