"""The release and commit the app names (core/version.py)."""

import os
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from core import version as module

COMMIT = "d0d24d30" + "a1" * 16


class VersionTests(SimpleTestCase):
    def setUp(self):
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "release.txt"
        self.enterContext(mock.patch.object(module, "RELEASE_FILE", self.file))
        self.enterContext(mock.patch.dict(os.environ, {"RAILWAY_GIT_COMMIT_SHA": COMMIT}))

    def test_number_and_commit(self):
        for content in ("1.3.2\n", "1.3.2"):
            with self.subTest(content):
                self.file.write_text(content)
                self.assertEqual(module.version(), "1.3.2 (d0d24d30)")

    def test_commit_alone_without_a_file(self):
        self.assertEqual(module.version(), "d0d24d30")

    def test_commit_alone_with_an_unreadable_file(self):
        self.file.mkdir()
        self.assertEqual(module.version(), "d0d24d30")

    def test_commit_alone_with_other_content(self):
        for content in (b"", b"\n", b"<b>", b"1.3.2<b>", b"1.3.2\n1.3.3\n", b"v1.3.2", b"1.3", b"\xff\xfe"):
            with self.subTest(content):
                self.file.write_bytes(content)
                self.assertEqual(module.version(), "d0d24d30")

    def test_nothing_without_a_valid_commit(self):
        self.file.write_text("1.3.2")
        for commit in (None, "", "main", 'd0d24d30"><script>', "d0d24d30\n"):
            with self.subTest(commit), mock.patch.dict(os.environ):
                os.environ.pop("RAILWAY_GIT_COMMIT_SHA")
                if commit is not None:
                    os.environ["RAILWAY_GIT_COMMIT_SHA"] = commit
                self.assertEqual(module.version(), "")
