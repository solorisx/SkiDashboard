import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase


class StartMemoryTests(SimpleTestCase):
    """What a process holds after its start, seen in an interpreter of its own."""

    def run_python(self, code):
        environment = {**os.environ, "DJANGO_SETTINGS_MODULE": "core.settings"}
        output = subprocess.run(
            [sys.executable, "-c", "import gc, json, sys, threading\n" + code],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
        return json.loads(output.splitlines()[-1])

    def test_loading_the_app_leaves_the_large_libraries_out(self):
        loaded = self.run_python(
            "import core.wsgi, core.urls\n"
            "from activities.celery import app\n"
            "app.loader.import_default_modules()\n"
            "import cost.prices\n"
            "print(json.dumps([name for name in ('scipy.signal', 'geopandas', 'pandas') if name in sys.modules]))"
        )

        self.assertEqual(loaded, [])

    def test_a_starting_worker_freezes_what_it_loaded(self):
        frozen, connected, threads = self.run_python(
            "import django\n"
            "django.setup()\n"
            "from django.db import connections\n"
            "from activities.celery import app\n"
            "from celery.signals import worker_init\n"
            "app.loader.import_default_modules()\n"
            "worker_init.send(sender=None)\n"
            "print(json.dumps([gc.get_freeze_count(), [c.alias for c in connections.all() if c.connection],\n"
            "    threading.active_count()]))"
        )

        self.assertGreater(frozen, 0)
        self.assertEqual((connected, threads), ([], 1))

    def test_the_web_server_freezes_nothing(self):
        self.assertEqual(self.run_python("import core.wsgi\nprint(json.dumps(gc.get_freeze_count()))"), 0)
