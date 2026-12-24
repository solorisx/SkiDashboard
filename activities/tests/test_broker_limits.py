"""How long a publish waits for a broker that is silent or gone: the web gives up, the worker and beat keep on."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from unittest import mock

from celery.exceptions import Retry
from django.conf import settings
from django.test import SimpleTestCase

from activities.celery import app, limit_web_publishes, wait_for_the_broker
from core.tests_error_reports import SlowBroker

LIMIT = 0.5  # the web limit, shortened


@app.task(name="activities.tests.broker_probe", bind=True)
def probe(self):
    pass


class Broker(SlowBroker):
    """A ``SlowBroker`` that can fall silent: it takes commands and answers none until it may again."""

    def __init__(self, port=0):
        self.answering = threading.Event()
        self.answering.set()
        self.commands, self.clients = [], []
        self.server = socket.create_server(("127.0.0.1", port))
        self.url = f"redis://127.0.0.1:{self.server.getsockname()[1]}/0"
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def delay(self):
        self.answering.wait()
        return 0

    def _serve(self, client):
        self.clients.append(client)
        super()._serve(client)

    def drop_clients(self):
        for client in self.clients:
            client.shutdown(socket.SHUT_RDWR)
        time.sleep(0.2)

    def published(self):
        return self.commands.count("LPUSH")

    def close(self):
        self.answering.set()
        super().close()


def forget_connections():
    """Drop what the app keeps of the broker and the result store, which holds the settings of its first use."""
    app._pool = app.amqp._producer_pool = app._backend_cache = None
    app.amqp.__dict__.pop("send_task_message", None)  # reads the retry settings
    app._local.__dict__.pop("backend", None)


class BrokerTestCase(SimpleTestCase):
    def setUp(self):
        changes = dict(app.conf.changes)

        def restore():
            app.conf.changes.clear()
            app.conf.changes.update(changes)
            forget_connections()

        self.addCleanup(restore)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CELERY_BROKER_URL", None)
        os.environ.pop("CELERY_RESULT_BACKEND", None)
        # Loading core.wsgi elsewhere in the run leaves its limits behind: start as a worker or a command does
        app.conf.broker_transport_options = {}
        app.conf.task_publish_retry = True
        app.conf.task_publish_retry_policy = {"max_retries": 3, "interval_start": 0, "interval_step": 0.2}

    def use(self, url, results=None):
        app.conf.broker_url = url
        app.conf.result_backend = results
        forget_connections()

    def broker(self, port=0):
        broker = Broker(port)
        self.addCleanup(broker.close)
        return broker

    @contextmanager
    def timed(self):
        times = []
        started = time.monotonic()
        yield times
        times.append(time.monotonic() - started)


class WebLimitTests(BrokerTestCase):
    def assert_given_up(self, broker, sent_before):
        with self.timed() as times, self.assertRaises(Exception):
            probe.apply_async()
        self.assertGreaterEqual(times[0], LIMIT * 0.9)
        self.assertLess(times[0], LIMIT * 3)
        broker.answering.set()
        time.sleep(0.2)
        self.assertLessEqual(broker.published() - sent_before, 1)

    def test_a_new_connection_to_a_silent_broker(self):
        limit_web_publishes(LIMIT)
        broker = self.broker()
        broker.answering.clear()
        self.use(broker.url)

        self.assert_given_up(broker, 0)
        self.assertEqual(len(broker.commands), 1)  # not connected a second time

    def test_a_warm_connection_to_a_broker_that_falls_silent(self):
        limit_web_publishes(LIMIT)
        broker = self.broker()
        self.use(broker.url)
        probe.apply_async()
        self.assertEqual(broker.published(), 1)
        broker.answering.clear()
        commands = len(broker.commands)

        self.assert_given_up(broker, 1)
        self.assertEqual(len(broker.commands) - commands, 1)  # one command, and no other after it

    def test_a_connection_that_the_broker_closed_is_replaced(self):
        limit_web_publishes(LIMIT)
        broker = self.broker()
        self.use(broker.url)
        probe.apply_async()
        broker.drop_clients()

        probe.apply_async()

        self.assertEqual(broker.published(), 2)

    def test_a_silent_result_store_holds_up_no_publish(self):
        broker, results = self.broker(), self.broker()
        results.answering.clear()
        self.use(broker.url, results=results.url)

        # In a thread: a publish that waits for the result store has no limit to end it
        publish = threading.Thread(target=probe.apply_async, daemon=True)
        publish.start()
        publish.join(2)

        self.assertFalse(publish.is_alive())
        self.assertEqual((broker.published(), results.commands), (1, []))


class WorkerLimitTests(BrokerTestCase):
    def test_a_publish_waits_out_a_silence_and_arrives_once(self):
        wait_for_the_broker()
        broker = self.broker()
        self.use(broker.url)
        probe.apply_async()
        broker.answering.clear()
        silence = threading.Timer(LIMIT * 3, broker.answering.set)
        silence.start()
        self.addCleanup(silence.cancel)

        with self.timed() as times:
            probe.apply_async()

        self.assertGreaterEqual(times[0], LIMIT * 3 * 0.9)
        self.assertEqual(broker.published(), 2)

    def test_a_retry_and_a_publish_wait_out_an_outage(self):
        wait_for_the_broker()
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))  # bound but not listening: refused
            port = unused.getsockname()[1]
            self.use(f"redis://127.0.0.1:{port}/0")
            raised = []

            def retry():
                probe.push_request(id="retried", called_directly=False, args=(), kwargs={}, retries=0)
                try:
                    probe.retry(countdown=1)
                except BaseException as error:
                    raised.append(error)
                finally:
                    probe.pop_request()

            def publish():
                try:
                    probe.apply_async()
                    raised.append(None)
                except BaseException as error:
                    raised.append(error)

            threads = [threading.Thread(target=target, daemon=True) for target in (retry, publish)]
            for thread in threads:
                thread.start()
            time.sleep(6)
        broker = self.broker(port)
        for thread in threads:
            thread.join(8)

        self.assertEqual(sorted(type(error).__name__ for error in raised), ["NoneType", Retry.__name__])
        self.assertEqual(broker.published(), 2)


class ProcessTests(SimpleTestCase):
    """Which process sets which limits, each seen in an interpreter of its own."""

    REPORT = (
        "def report():\n"
        "    print(json.dumps([app.conf.broker_transport_options, app.conf.task_publish_retry,\n"
        "        app.conf.task_publish_retry_policy, app.conf.task_ignore_result]))\n"
    )

    def run_python(self, code):
        environment = {**os.environ, "DJANGO_SETTINGS_MODULE": "core.settings"}
        output = subprocess.run(
            [sys.executable, "-c", "import json\n" + code],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
        return [json.loads(line) for line in output.splitlines() if line.startswith("[")]

    def test_the_web_server(self):
        ((options, retry, _, ignored),) = self.run_python(
            "import core.wsgi\nfrom activities.celery import app\n" + self.REPORT + "report()"
        )

        self.assertEqual(
            options,
            {"socket_timeout": 5, "socket_connect_timeout": 5, "max_retries": 0},
        )
        self.assertEqual((retry, ignored), (False, True))

    def test_the_worker_and_beat(self):
        for signal in ("worker_init", "beat_init"):
            with self.subTest(signal):
                before, after = self.run_python(
                    f"from activities.celery import app\nfrom celery.signals import {signal}\n"
                    + self.REPORT
                    + f"report()\n{signal}.send(sender=None)\nreport()"
                )

                self.assertEqual((before[0], before[1], before[3]), ({}, True, True))
                self.assertEqual(before[2]["max_retries"], 3)  # Celery's own
                self.assertEqual(after[0], {"connect_retries_timeout": 60})
                self.assertEqual(
                    after[2], {"max_retries": 30, "interval_start": 0, "interval_step": 0.5, "interval_max": 3}
                )
