"""``manage.py test`` refuses other hosts. Nothing here can leave the computer even if it didn't: the names end in
``.invalid`` and the addresses are documentation addresses."""

import importlib.util
import io
import os
import pickle
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from textwrap import dedent
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from core.network_guard import OutsideRequest, network_guard

PROXY = "http://127.0.0.1:9"

SAMPLE = """
    from unittest import mock

    from django.test import SimpleTestCase

    from osm.osm_interface import TimeoutOverpass, get_country_code

    URL = mock.patch.object(TimeoutOverpass, "default_url", "http://overpass.invalid/")


    class Unpatched(SimpleTestCase):
        def test_country(self):
            with URL:
                get_country_code(1, "Relation")


    class Other(SimpleTestCase):
        def test_nothing(self):
            pass
"""

SAMPLE_CLASS_SETUP = """
    from unittest import mock

    from django.test import SimpleTestCase

    from osm.osm_interface import TimeoutOverpass, get_country_code


    class Early(SimpleTestCase):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            with mock.patch.object(TimeoutOverpass, "default_url", "http://overpass.invalid/"):
                get_country_code(1, "Relation")

        def test_nothing(self):
            pass


    class Other(SimpleTestCase):
        def test_nothing(self):
            pass
"""


def environment(**extra):
    """This process's environment without its proxies."""
    return {name: value for name, value in os.environ.items() if not name.lower().endswith("_proxy")} | extra


def run_sample(*arguments, source=SAMPLE, **extra):
    """Run a test module of its own with ``manage.py test``."""
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "guard_sample.py").write_text(dedent(source))
        return subprocess.run(
            [sys.executable, "manage.py", "test", "guard_sample", "--noinput", *arguments],
            cwd=settings.BASE_DIR,
            env=environment(PYTHONPATH=directory, **extra),
            capture_output=True,
            text=True,
            timeout=120,
        )


class CommandTests(SimpleTestCase):
    def assert_reported(self, run, host):
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("ERROR: test_country (guard_sample.Unpatched.test_country)", run.stderr)
        self.assertIn(f"OutsideRequest: a test tried to reach {host}", run.stderr)

    def test_a_forgotten_patch_is_an_error_of_its_test(self):
        self.assert_reported(run_sample(), "overpass.invalid, port 80")

    def test_through_a_local_proxy(self):
        self.assert_reported(run_sample(http_proxy=PROXY), "127.0.0.1, port 9")

    def test_in_parallel(self):
        run = run_sample("--parallel", "2")
        if importlib.util.find_spec("tblib"):
            self.assert_reported(run, "overpass.invalid, port 80")
        else:  # Django can't send a traceback out of a worker: it names the test and stops
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("test_country", run.stdout + run.stderr)
            self.assertIn("OutsideRequest", run.stdout + run.stderr)

    def test_in_parallel_outside_a_test_the_run_ends(self):
        run = run_sample("--parallel", "2", source=SAMPLE_CLASS_SETUP)

        self.assertNotEqual(run.returncode, 0)
        self.assertIn("a test tried to reach overpass.invalid", run.stdout + run.stderr)

    def test_other_commands_replace_nothing(self):
        code = (
            "import socket; print(socket.getaddrinfo.__module__, "
            "'connect' in vars(socket.socket), 'connect_ex' in vars(socket.socket))"
        )
        run = subprocess.run(
            [sys.executable, "manage.py", "shell", "-c", code],
            cwd=settings.BASE_DIR,
            capture_output=True,
            text=True,
            timeout=120,
        )

        self.assertEqual(run.stdout.strip().splitlines()[-1], "socket False False", run.stderr)


class GuardTests(SimpleTestCase):
    def setUp(self):
        self.stderr = io.StringIO()
        for patcher in (
            mock.patch.object(sys, "__stderr__", self.stderr),
            mock.patch.dict(os.environ, environment(), clear=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_a_name_is_refused_before_it_is_looked_up(self):
        lookup = self.fake(socket, "getaddrinfo")

        with network_guard(), self.assertRaises(OutsideRequest):
            socket.create_connection(("elsewhere.invalid", 443))

        lookup.assert_not_called()
        self.assertEqual(self.stderr.getvalue(), "Refused during tests: elsewhere.invalid, port 443\n")

    def test_addresses_of_other_hosts(self):
        with network_guard():
            for family, address in ((socket.AF_INET, ("192.0.2.1", 80)), (socket.AF_INET6, ("2001:db8::1", 80))):
                for method in ("connect", "connect_ex"):
                    with self.subTest(address=address, method=method), socket.socket(family) as client:
                        client.settimeout(0.1)
                        with self.assertRaises(OutsideRequest):
                            getattr(client, method)(address)

    def test_local_servers(self):
        with network_guard(), socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            for host in ("127.0.0.1", "localhost"):
                with self.subTest(host=host):
                    socket.create_connection((host, port), timeout=5).close()
            with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as unix:
                unix.bind(f"{directory}/s")
                unix.listen()
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(f"{directory}/s")

        self.assertEqual(self.stderr.getvalue(), "")

    def test_proxies_are_refused_whatever_their_address(self):
        for proxy, host in (
            (PROXY, "127.0.0.1"),
            (PROXY, "localhost"),
            ("localhost:9", "127.0.0.1"),
            ("http://10.0.0.1:9", "10.0.0.1"),
        ):
            with self.subTest(proxy=proxy, host=host), mock.patch.dict(os.environ, {"https_proxy": proxy}):
                with network_guard(), self.assertRaises(OutsideRequest):
                    socket.getaddrinfo(host, 9)

    @override_settings(CELERY_BROKER_URL="redis://broker:6379/0")
    def test_a_broker_named_without_a_dot(self):
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 6379))]
        self.fake(socket, "getaddrinfo", return_value=answer)
        connect = self.fake(socket.socket, "connect", autospec=True)

        with network_guard(), socket.socket() as client:
            socket.getaddrinfo("broker", 6379)
            client.connect(("192.0.2.7", 6379))
            with self.assertRaises(OutsideRequest):
                client.connect(("192.0.2.7", 80))

        connect.assert_called_once_with(client, ("192.0.2.7", 6379))

    @override_settings(CELERY_BROKER_URL="redis://broker.invalid:6379/0")
    def test_a_broker_on_another_host(self):
        self.fake(socket, "getaddrinfo")

        with network_guard(), self.assertRaises(OutsideRequest):
            socket.getaddrinfo("broker.invalid", 6379)

    def test_the_database_is_looked_up_by_name(self):
        lookup = self.fake(socket, "getaddrinfo", return_value=[])

        with mock.patch.dict(settings.DATABASES["default"], HOST="database"), network_guard():
            socket.getaddrinfo("database", 5432)

        lookup.assert_called_once_with("database", 5432)

    def test_from_a_thread(self):
        raised = []

        def reach():
            try:
                socket.getaddrinfo("elsewhere.invalid", 80)
            except BaseException as error:
                raised.append(type(error))

        with network_guard():
            thread = threading.Thread(target=reach)
            thread.start()
            thread.join()

        self.assertEqual(raised, [OutsideRequest])
        self.assertIn("elsewhere.invalid, port 80", self.stderr.getvalue())

    def test_the_end_of_the_block_puts_everything_back(self):
        before = (socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo)

        with self.assertRaises(ValueError), network_guard():
            self.assertNotEqual(socket.getaddrinfo, before[2])
            raise ValueError

        self.assertEqual((socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo), before)

    def test_the_error_can_leave_a_worker(self):
        error = pickle.loads(pickle.dumps(OutsideRequest("elsewhere.invalid", 80)))

        self.assertEqual(str(error), "a test tried to reach elsewhere.invalid, port 80; patch the call")
