"""The shell of the workflow "Release" (ADR-0018), run against a local repository and a stand-in for ``gh``."""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from textwrap import dedent

from django.conf import settings
from django.test import SimpleTestCase

ROOT = Path(settings.BASE_DIR)
WORKFLOW = (ROOT / ".github/workflows/release.yml").read_text()
CHECK = (ROOT / ".github/scripts/release-check.sh").read_text()
TEXT = 'The map loads faster.\n\n# `id` $(id) "x"'

# Says that CI is green for the commit in the file `green`; keeps what a release is made with
GH = """#!/bin/sh
cd "$(dirname "$0")"
case "$1 $2" in
  "run list") case "$*" in
    *"--workflow ci.yml --branch main --event push --commit $(cat green) --status success"*) echo 1 ;;
    *) echo 0 ;;
  esac ;;
  "release create") echo "$@" > release; cat >> release; [ ! -e broken ] ;;
esac
"""


def step(name):
    """The shell of a step of the workflow."""
    return dedent(re.search(rf"- name: {name}\n.*?run: \|\n(.*?)(?=\n      - |\Z)", WORKFLOW, re.S)[1])


class ReleaseWorkflowTests(SimpleTestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.remote, self.bin = self.folder / "remote.git", self.folder / "bin"
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.folder),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_REPOSITORY": "example/ski",
            "RUNNER_TEMP": str(self.folder),
            "VERSION": "1.10.0",
            "TEXT": TEXT,
        }
        # GitHub's address leads to the local repository
        (self.folder / ".gitconfig").write_text(
            f'[user]\nname = x\nemail = x\n[url "{self.remote}"]\ninsteadOf = git@github.com:example/ski.git\n'
        )
        self.bin.mkdir()
        (self.bin / "gh").write_text(GH)
        (self.bin / "gh").chmod(0o755)

        self.git("init", "-q", "--bare", "-b", "main", self.remote)
        self.work = self.folder / "work"
        self.git("clone", "-q", self.remote, self.work)
        self.live, self.older, self.sha, self.tip = (self.commit(title) for title in ("a", "b", "c", "d"))
        self.git("push", "-q", "origin", "HEAD:main", f"{self.live}:refs/heads/production", cwd=self.work)
        self.git("checkout", "-q", self.live, cwd=self.work)
        self.side = self.commit("side")
        self.git("push", "-q", "origin", "HEAD:refs/heads/side", cwd=self.work)
        self.git("tag", "-a", "-m", "x", "v1.9.0", self.live, cwd=self.remote)
        self.env["SHA"] = self.sha
        (self.bin / "green").write_text(self.sha)

    def git(self, *args, cwd=None):
        cwd = cwd or self.folder
        return subprocess.run(
            ["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True, check=True
        ).stdout.strip()

    def commit(self, title):
        self.git("commit", "-q", "--allow-empty", "-m", title, cwd=self.work)
        return self.git("rev-parse", "HEAD", cwd=self.work)

    def move_production(self, sha):
        self.git("update-ref", "refs/heads/production", sha, cwd=self.remote)

    def refs(self):
        lines = self.git("for-each-ref", "--format=%(refname) %(objectname) %(*objectname)", cwd=self.remote)
        found = {line.split()[0]: line.split()[-1] for line in lines.splitlines()}
        return found["refs/heads/production"], found.get("refs/tags/v1.10.0")

    def run_shell(self, shell, **env):
        # As the runner does it
        command = ["bash", "--noprofile", "--norc", "-e", "-c", shell]
        result = subprocess.run(command, cwd=self.work, env={**self.env, **env}, capture_output=True, text=True)
        self.log = result.stdout + result.stderr
        return result.returncode

    def assertRefused(self, reason, **env):
        self.assertEqual(self.run_shell(CHECK, **env), 1, self.log)
        self.assertIn(f"::error title=Release::{reason}", self.log)

    def push(self, **env):
        key = self.folder / "made"
        if not key.exists():
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        return self.run_shell(step("Push production and the tag"), **{"RELEASE_KEY": key.read_text().strip(), **env})

    def test_check_passes(self):
        self.assertEqual(self.run_shell(CHECK), 0, self.log)

    def test_only_on_main(self):
        self.assertRefused("Start this workflow on main", GITHUB_REF="refs/heads/side")

    def test_bad_input(self):
        for version in ("", "1.10", "v1.10.0", "1.010.0", "1.10.0-rc1", "1.10.0\n", "1.10.0;id"):
            self.assertRefused("The version must look like", VERSION=version)
        for sha in ("", "main", self.sha[:7], self.sha.upper(), f"{self.sha}\n"):
            self.assertRefused("The commit must be a full SHA", SHA=sha)

    def test_version_must_be_new_and_higher(self):
        self.assertRefused("The version must be higher than v1.9.0", VERSION="1.9.0")
        self.assertRefused("The version must be higher than v1.9.0", VERSION="1.8.10")

    def test_first_version(self):
        self.git("tag", "-d", "v1.9.0", cwd=self.remote)
        self.assertEqual(self.run_shell(CHECK), 0, self.log)

    def test_commit_must_be_on_main(self):
        self.assertRefused("The commit is not on main", SHA=self.side)
        self.assertRefused("The commit is not on main", SHA="0" * 40)

    def test_tags_named_like_the_branches_change_nothing(self):
        self.git("tag", "origin/main", self.side, cwd=self.remote)
        self.git("tag", "origin/production", self.older, cwd=self.remote)
        (self.bin / "green").write_text(self.side)
        self.assertRefused("The commit is not on main", SHA=self.side)
        (self.bin / "green").write_text(self.older)
        self.assertEqual(self.run_shell(CHECK, SHA=self.older), 0, self.log)

    def test_text_is_needed(self):
        self.assertRefused("The text is empty", TEXT=" \n")

    def test_ci_must_be_green_for_this_commit(self):
        self.assertRefused("CI has not finished with success", SHA=self.tip)
        (self.bin / "gh").write_text("#!/bin/sh\nexit 1\n")
        self.assertRefused("GitHub did not say")

    def test_production_moves_before_the_second_check(self):
        self.assertEqual(self.run_shell(CHECK), 0, self.log)
        self.move_production(self.sha)
        self.assertRefused("production is at this commit already")
        for sha in (self.tip, self.side):
            self.move_production(sha)
            self.assertRefused("The commit is not ahead of production")

    def test_push(self):
        self.assertEqual(self.push(), 0, self.log)
        self.assertEqual(self.refs(), (self.sha, self.sha))
        self.assertEqual(self.git("tag", "-l", "--format=%(contents)", "v1.10.0", cwd=self.remote), TEXT)
        self.assertEqual(self.log, "")

    def test_push_takes_the_commit_not_a_tag_of_that_name(self):
        self.git("update-ref", f"refs/tags/{self.sha}", self.side, cwd=self.work)
        self.assertEqual(self.push(), 0, self.log)
        self.assertEqual(self.refs(), (self.sha, self.sha))

    def test_push_moves_both_or_neither(self):
        hook = self.remote / "hooks/update"
        hook.parent.mkdir(exist_ok=True)
        for ref in ("refs/tags/v1.10.0", "refs/heads/production"):
            hook.write_text(f'#!/bin/sh\n[ "$1" != {ref} ]\n')
            hook.chmod(0o755)
            self.assertEqual(self.push(), 1, self.log)
            self.assertIn("::error title=Release::The push failed", self.log)
            self.assertEqual(self.refs(), (self.live, None))
            self.git("tag", "-d", "v1.10.0", cwd=self.work)

    def test_push_is_never_forced(self):
        self.move_production(self.side)
        self.assertEqual(self.push(), 1, self.log)
        self.assertEqual(self.refs(), (self.side, None))

    def test_push_without_a_key(self):
        self.assertEqual(self.push(RELEASE_KEY=""), 1)
        self.assertIn("RELEASE_KEY is not set", self.log)
        self.assertEqual(self.push(RELEASE_KEY="wrong"), 1)
        self.assertIn("RELEASE_KEY is not a usable key", self.log)
        self.assertEqual(self.refs(), (self.live, None))

    def test_publish(self):
        self.assertEqual(self.run_shell(step("Publish the GitHub release")), 0, self.log)
        made = (self.bin / "release").read_text()
        self.assertIn("create v1.10.0 --repo example/ski --verify-tag", made)
        self.assertIn(TEXT, made)
        (self.bin / "broken").touch()
        self.assertEqual(self.run_shell(step("Publish the GitHub release")), 1)
        self.assertIn("v1.10.0 is live", self.log)

    def test_safeguards_of_the_workflow(self):
        validate, release = WORKFLOW.split("\n  release:\n")
        self.assertNotIn("secrets.", validate)
        self.assertEqual(release.count("secrets."), 1)
        self.assertIn("\n    environment: release ", release)
        self.assertLess(release.index("release-check.sh"), release.index("secrets."))
        self.assertEqual(WORKFLOW.count("ref: ${{ github.sha }}"), 2)
        self.assertEqual(WORKFLOW.count("persist-credentials: false"), 2)
        self.assertIn("cancel-in-progress: false", WORKFLOW)
        self.assertEqual(re.findall(r"uses: (?!\S+@[0-9a-f]{40} )", WORKFLOW), [])
        for name in ("Push production and the tag", "Publish the GitHub release"):
            self.assertNotIn("${{", step(name))
