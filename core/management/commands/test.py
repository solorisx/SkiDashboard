"""Django's ``test`` command, with the run kept from reaching other hosts (``core.network_guard``) and the log lines
of passing tests not shown (``core.test_runner``)."""

from unittest import mock

from django.core.management.commands import test
from django.test.runner import RemoteTestRunner

from core.network_guard import OutsideRequest, network_guard

run_in_worker = RemoteTestRunner.run


def run_and_report(runner, suite):
    try:
        return run_in_worker(runner, suite)
    except OutsideRequest as error:
        # From setUpClass and the like unittest only catches Exception: the worker would die and the run would hang
        raise RuntimeError(str(error)) from error


class Command(test.Command):
    def handle(self, *test_labels, **options):
        options["testrunner"] = options.get("testrunner") or "core.test_runner.QuietRunner"
        with network_guard(), mock.patch.object(RemoteTestRunner, "run", run_and_report):
            super().handle(*test_labels, **options)
