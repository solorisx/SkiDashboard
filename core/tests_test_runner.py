"""``manage.py test`` shows the log lines of a failed test only, and fails on a naive datetime (``core.test_runner``)."""

import importlib.util
import re
from datetime import datetime

from django.contrib.auth.models import User
from django.test import SimpleTestCase
from django.test.runner import DebugSQLTextTestResult, PDBDebugResult
from django.utils.crypto import get_random_string

from core.test_runner import QuietRunner, QuietTextResult
from core.tests_network_guard import run_sample

# The messages are put together when logged, so that the source lines in a traceback don't count as log lines
PASSING = """
    import atexit
    import logging

    from django.test import SimpleTestCase

    log = logging.getLogger("core.sample")
    atexit.register(log.warning, "logged %s", "after_the_run")


    class Passing(SimpleTestCase):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            log.warning("logged %s", "in_set_up_class")

        @classmethod
        def tearDownClass(cls):
            log.warning("logged %s", "in_tear_down_class")
            super().tearDownClass()

        def test_passes(self):
            log.warning("logged %s", "by_core")
            logging.getLogger("django.sample").error("logged %s", "by_django")
            logging.getLogger("sample").warning("logged %s", "by_root")


    class AlsoPassing(SimpleTestCase):
        def test_passes(self):
            log.warning("logged %s", "by_the_other_class")
"""

FAILING = """
    import logging
    import os

    from django.test import SimpleTestCase

    log = logging.getLogger("core.sample")


    class A(SimpleTestCase):
        @classmethod
        def tearDownClass(cls):
            log.warning("logged %s", "in_tear_down_class")
            super().tearDownClass()

        def test_a_passes(self):
            log.warning("logged %s", "before")

        def test_b_fails(self):
            log.warning("logged %s /email/unsubscribe/%s/", "failure", os.environ["SAMPLE_TOKEN"])
            self.fail()

        def test_c_error(self):
            log.warning("logged %s", "error")
            raise KeyError

        def test_d_subtests(self):
            for name in ("first", "second"):
                with self.subTest(name):
                    log.warning("logged %s", name)
                    self.fail()

        def test_e_passes(self):
            log.warning("logged %s", "after")


    class B(SimpleTestCase):
        @classmethod
        def setUpClass(cls):
            log.warning("logged %s", "class_setup")
            raise RuntimeError

        def test_never(self):
            pass
"""


def logged(text):
    return re.findall(r"logged (\w+)", text)


class QuietRunTests(SimpleTestCase):
    def assert_quiet(self, *arguments):
        run = run_sample(*arguments, source=PASSING, LOG_LEVEL="WARNING")

        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Ran 2 tests", run.stderr)
        # Only what comes after the run: the console handler has its stream back
        self.assertEqual(logged(run.stdout + run.stderr), ["after_the_run"], run.stderr)

    def test_a_green_run(self):
        self.assert_quiet()

    def test_a_green_run_in_parallel(self):
        self.assert_quiet("--parallel", "2")


class FailedRunTests(SimpleTestCase):
    def assert_each_failure_with_its_lines(self, *arguments):
        token = get_random_string(32)
        run = run_sample(*arguments, source=FAILING, LOG_LEVEL="WARNING", SAMPLE_TOKEN=token)

        self.assertEqual(run.returncode, 1, run.stderr)
        blocks = {}
        for block in run.stderr.split("=" * 70)[1:]:
            title = re.search(r"(?:FAIL|ERROR): (\w+)[^\n]*?(\[\w+\])?\n", block)
            blocks[title[1] + (title[2] or "")] = logged(block.split("\nRan ")[0])
        self.assertEqual(
            blocks,
            {
                "test_b_fails": ["failure"],
                "test_c_error": ["error"],
                "test_d_subtests[first]": ["first"],
                "test_d_subtests[second]": ["second"],
                "setUpClass": ["class_setup"],
            },
            run.stderr,
        )
        self.assertEqual(len(logged(run.stdout + run.stderr)), 5, run.stderr)
        self.assertIn("/email/unsubscribe/[redacted]/", run.stderr)
        self.assertNotIn(token, run.stdout + run.stderr)

    def test_lines_of_each_failure(self):
        self.assert_each_failure_with_its_lines()

    def test_lines_of_each_failure_in_parallel(self):
        if importlib.util.find_spec("tblib"):
            self.assert_each_failure_with_its_lines("--parallel", "2")
        else:  # Django can't send a traceback out of a worker: it names the test and stops
            run = run_sample("--parallel", "2", source=FAILING, SAMPLE_TOKEN=get_random_string(32))
            self.assertNotEqual(run.returncode, 0)


class NaiveDatetimeTests(SimpleTestCase):
    def test_a_naive_datetime_in_a_filter_raises(self):
        with self.assertRaisesRegex(RuntimeWarning, "received a naive datetime"):
            User.objects.filter(date_joined__gte=datetime(2026, 1, 1))


class ResultClassTests(SimpleTestCase):
    def test_debug_sql_and_pdb_keep_djangos(self):
        for options, result_class in (
            ({}, QuietTextResult),
            ({"debug_sql": True}, DebugSQLTextTestResult),
            ({"pdb": True}, PDBDebugResult),
        ):
            with self.subTest(options=options):
                self.assertIs(QuietRunner(**options).get_resultclass(), result_class)
