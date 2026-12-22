"""Runs the JavaScript module tests in ``core/js_tests`` with Node's test runner."""

import os
import shutil
import subprocess

from django.conf import settings
from django.test import SimpleTestCase


class JsModuleTests(SimpleTestCase):
    def test_node_tests_pass(self):
        node = shutil.which("node")
        if node is None:
            if os.environ.get("CI"):
                self.fail("Node is required to run the JavaScript tests in CI")
            self.skipTest("Node is not installed")
        files = sorted(str(path) for path in (settings.BASE_DIR / "core" / "js_tests").glob("*.test.mjs"))
        self.assertTrue(files)

        result = subprocess.run([node, "--test", *files], capture_output=True, text=True, timeout=300)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
