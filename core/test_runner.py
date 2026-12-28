"""A naive datetime in a query or a model fails its test.

Log lines of a test are shown only if it fails, below its traceback, also with ``--parallel``.

The console handler writes into a buffer during the run. Its formatter and filters stay, so the lines are redacted.
"""

import io
import logging
import unittest
import warnings

from django.test.runner import DiscoverRunner, ParallelTestSuite, RemoteTestResult, RemoteTestRunner

NAIVE = "DateTimeField .* received a naive datetime"


def console():
    return logging.getHandlerByName("console")


class LogsOfFailures:
    """Holds the console handler's output back and adds it to the error, which a worker process sends on."""

    def _setupStdout(self):
        # unittest calls it before each test and before each fixture of a class or module
        super()._setupStdout()
        console().setStream(io.StringIO())
        # Set here: unittest's own "default" filter, set around the run, would hide one set earlier. Only if it isn't
        # there: each change of the filters makes Python repeat warnings it has shown already
        if not any(
            action == "error" and pattern and pattern.pattern == NAIVE for action, pattern, *_ in warnings.filters
        ):
            warnings.filterwarnings("error", NAIVE, RuntimeWarning)

    def _with_log(self, err):
        stream = console().stream
        if err and isinstance(stream, io.StringIO) and stream.getvalue():
            err[1].add_note(f"\nLogged:\n{stream.getvalue()}")
            console().setStream(io.StringIO())
        return err

    def addError(self, test, err):
        super().addError(test, self._with_log(err))

    def addFailure(self, test, err):
        super().addFailure(test, self._with_log(err))

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, self._with_log(err))


class QuietTextResult(LogsOfFailures, unittest.TextTestResult):
    pass


class QuietRemoteResult(LogsOfFailures, RemoteTestResult):
    pass


class QuietRemoteRunner(RemoteTestRunner):
    resultclass = QuietRemoteResult


class QuietParallelSuite(ParallelTestSuite):
    runner_class = QuietRemoteRunner


class QuietRunner(DiscoverRunner):
    parallel_test_suite = QuietParallelSuite

    def get_resultclass(self):
        # --debug-sql and --pdb come with result classes of their own
        return super().get_resultclass() or QuietTextResult

    def run_suite(self, suite, **kwargs):
        stream = console().stream
        try:
            return super().run_suite(suite, **kwargs)
        finally:
            console().setStream(stream)
