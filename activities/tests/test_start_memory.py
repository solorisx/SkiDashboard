import json
import os
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase

from activities import tasks
from activities.celery import app

# The tasks that can reach the track analysis, with arguments to call them with
ANALYSING = {
    "sync_strava_activity_task": (1, 2),
    "reprocess_strava_activity_task": (1,),
    "import_uploaded_file_task": (1,),
    "import_bulk_file_task": ("token",),
    "reprocess_uploaded_activity_task": (1,),
    "history_import_step_task": ("token",),
    "look_at_polar_task": (1,),
    "polar_history_step_task": ("token",),
    "remove_source_task": (1, "polar"),
}
NOT_ANALYSING = {
    "area_backfill_step_task",
    "place_backfill_step_task",
    "delete_strava_activity_task",
    "drain_strava_sync_task",
    "handle_strava_deauthorization_task",
    "parse_strava_activities_task",
    "queue_strava_check_task",
    "reassign_badges_task",
    "recalculate_completeness_task",
    "recompute_activity_segments_task",
    "refresh_badges_task",
    "remove_non_ski_activity_task",
    "reprocess_campaign_step_task",
    "reprocess_corrected_day_task",  # matches the stored runs again, without looking for turning points
    "scheduled_strava_sync",
    "send_activity_summary_email_task",
    "sync_user_activities_task",
    "update_strava_description_task",
}


class Loaded(Exception):
    pass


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

    def frozen_at_start(self):
        """What a bare interpreter already counts as frozen (some Python versions freeze objects of their own)."""
        return self.run_python("print(json.dumps(gc.get_freeze_count()))")

    def test_loading_the_app_leaves_the_large_libraries_out(self):
        loaded = self.run_python(
            "import core.wsgi, core.urls\n"
            "from activities.celery import app\n"
            "app.loader.import_default_modules()\n"
            "import cost.prices\n"
            "print(json.dumps([name for name in ('scipy.signal', 'geopandas', 'pandas') if name in sys.modules]))"
        )

        self.assertEqual(loaded, [])

    def test_loading_the_app_leaves_the_polar_client_out(self):
        loaded = self.run_python(
            "import core.wsgi, core.urls\n"
            "from activities.celery import app\n"
            "app.loader.import_default_modules()\n"
            "print(json.dumps([name for name in ('activities.polar_link', 'arcticlink', 'httpx') if name in sys.modules]))"
        )

        self.assertEqual(loaded, ["activities.polar_link"])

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

        self.assertGreater(frozen, self.frozen_at_start())
        self.assertEqual((connected, threads), ([], 1))

    def test_the_web_server_freezes_nothing(self):
        frozen = self.run_python("import core.wsgi\nprint(json.dumps(gc.get_freeze_count()))")

        self.assertEqual(frozen, self.frozen_at_start())

    def test_the_helper_loads_the_library(self):
        self.assertTrue(
            self.run_python(
                "from activities.utils.data_processing import load_analysis_libraries\n"
                "load_analysis_libraries()\n"
                "print(json.dumps('scipy.signal' in sys.modules))"
            )
        )


class AnalysingTaskTests(SimpleTestCase):
    """A task that may analyse a day loads the libraries first, while its soft time limit is far off."""

    def test_every_task_is_listed(self):
        names = {name.removeprefix("activities.tasks.") for name in app.tasks if name.startswith("activities.tasks.")}

        self.assertEqual(names, set(ANALYSING) | NOT_ANALYSING)

    def test_loading_is_the_first_step(self):
        # Anything done before would reach the database or the cache, which a SimpleTestCase refuses
        for name, args in ANALYSING.items():
            with self.subTest(name), mock.patch.object(tasks, "load_analysis_libraries", side_effect=Loaded):
                with self.assertRaises(Loaded):
                    getattr(tasks, name)(*args)
