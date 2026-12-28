"""Debug switches: DEBUG and Silk follow their variables on this computer only."""

import json

from django.test import SimpleTestCase

from core.tests_transport import CLOUD, _run

BOTH = {"DJANGO_DEBUG": "True", "ENABLE_SILK": "true"}
SCRIPT = """
import json, sys, django
django.setup()
from django.conf import settings
from django.urls import Resolver404, resolve

def answers(path):
    try:
        return bool(resolve(path))
    except Resolver404:
        return False

address = answers("/silk/")
print(json.dumps({
    "debug": settings.DEBUG,
    "setting": settings.ENABLE_SILK,
    "app": "silk" in settings.INSTALLED_APPS,
    "middleware": "silk.middleware.SilkyMiddleware" in settings.MIDDLEWARE,
    "address": address,
    "profiler": "silk.profiling.profiler" in sys.modules,
}))
"""
SILK = ("setting", "app", "middleware", "address", "profiler")


class DebugSwitchTests(SimpleTestCase):
    def load(self, extra):
        """What a service with these variables runs with, and the lines at start that name a switch."""
        result = _run(["-c", SCRIPT], {"ENABLE_SILK": ""} | extra)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        lines = [line for line in result.stderr.splitlines() if "DJANGO_DEBUG" in line or "ENABLE_SILK" in line]
        return json.loads(result.stdout.splitlines()[-1]), lines

    def assert_switches(self, values, debug, silk):
        self.assertEqual(values, {"debug": debug} | dict.fromkeys(SILK, silk))

    def test_off_on_the_cloud_with_one_line_at_start(self):
        for case, cloud in {"Railway": CLOUD, "Render": {"RENDER": "true"}}.items():
            with self.subTest(case):
                values, lines = self.load(cloud | BOTH)
                self.assert_switches(values, False, False)
                self.assertEqual(len(lines), 1, lines)
                self.assertIn("Ignored on the cloud: DJANGO_DEBUG, ENABLE_SILK", lines[0])

    def test_the_line_names_only_what_was_ignored_and_no_value(self):
        for env, name in (({"DJANGO_DEBUG": "True"}, "DJANGO_DEBUG"), ({"ENABLE_SILK": "TrUe"}, "ENABLE_SILK")):
            with self.subTest(name):
                _, lines = self.load(CLOUD | env)
                self.assertEqual(len(lines), 1, lines)
                self.assertIn(f"Ignored on the cloud: {name}", lines[0])
                self.assertNotIn("true", lines[0].lower())

    def test_no_line_on_the_cloud_without_a_switch(self):
        values, lines = self.load(CLOUD | {"ENABLE_SILK": "false"})
        self.assert_switches(values, False, False)
        self.assertEqual(lines, [])

    def test_both_work_on_this_computer(self):
        for debug, silk in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(debug=debug, silk=silk):
                values, lines = self.load({"DJANGO_DEBUG": str(debug), "ENABLE_SILK": str(silk).lower()})
                self.assert_switches(values, debug, silk)
                self.assertEqual(lines, [])
