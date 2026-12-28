"""The release number of a commit (scripts/release-number.sh), against local repositories only."""

import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = Path(settings.BASE_DIR) / "scripts" / "release-number.sh"
# No settings of the machine (signing, rewritten addresses) and no proxy
ENVIRONMENT = {name: value for name, value in os.environ.items() if not name.lower().endswith("_proxy")} | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def number(commit, repository, **environment):
    result = subprocess.run(
        [shutil.which("sh"), str(SCRIPT), commit, str(repository)],
        env=ENVIRONMENT | environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


class ReleaseNumberTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.repository = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.git("init", "-q")
        cls.annotated = cls.commit()
        cls.git("tag", "-a", "v1.2.0", "-m", "release")
        cls.lightweight = cls.commit()
        cls.git("tag", "v1.3.0")
        cls.untagged = cls.commit()
        cls.several = cls.commit()
        cls.git("tag", "v1.9.0")
        cls.git("tag", "-a", "v1.10.0", "-m", "release")
        for other in ("v2.0.0-rc1", "v3.0", "v4.0.0.1", "5.0.0", "nightly"):
            cls.git("tag", other)
        cls.other = cls.commit()
        cls.git("tag", "latest")

    @classmethod
    def git(cls, *arguments):
        command = ["git", "-C", str(cls.repository), *arguments]
        return subprocess.run(command, env=ENVIRONMENT, check=True, capture_output=True, text=True).stdout.strip()

    @classmethod
    def commit(cls):
        cls.git("commit", "-q", "--allow-empty", "-m", "c")
        return cls.git("rev-parse", "HEAD")

    def test_annotated_tag(self):
        self.assertEqual(number(self.annotated, self.repository), "1.2.0\n")

    def test_lightweight_tag(self):
        self.assertEqual(number(self.lightweight, self.repository), "1.3.0\n")

    def test_the_highest_of_several_versions(self):
        self.assertEqual(number(self.several, self.repository), "1.10.0\n")

    def test_nothing_without_a_release_tag(self):
        for commit in (self.untagged, self.other):
            with self.subTest(commit):
                self.assertEqual(number(commit, self.repository), "")

    def test_only_the_exact_commit(self):
        for commit in ("", self.annotated[:8], self.annotated.upper(), ".*", "0" * 40):
            with self.subTest(commit):
                self.assertEqual(number(commit, self.repository), "")

    def test_nothing_without_git(self):
        # As if the stage could not install it
        with tempfile.TemporaryDirectory() as tools:
            for name in ("timeout", "grep", "sort", "tail"):
                Path(tools, name).symlink_to(shutil.which(name))
            self.assertEqual(number(self.annotated, self.repository, PATH=tools), "")

    def test_nothing_from_a_dead_address(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))  # bound, not listening: refused
            address = f"http://127.0.0.1:{taken.getsockname()[1]}/x.git"
            self.assertEqual(number(self.annotated, address), "")

    def test_a_server_that_never_answers_is_left_after_10_seconds(self):
        with socket.create_server(("127.0.0.1", 0)) as silent:  # connects, then not a byte
            started = time.monotonic()
            # Output is read until git's helpers have ended too
            self.assertEqual(number(self.annotated, f"http://127.0.0.1:{silent.getsockname()[1]}/x.git"), "")
        self.assertTrue(9 < time.monotonic() - started < 15)
