"""The steps of the workflow "Release" (.github/scripts/release.py, ADR-0018), run as the workflow runs them: as a
program, in a fresh clone of a local repository, against a local stand-in for GitHub's API."""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import skipUnless

from django.conf import settings
from django.test import SimpleTestCase

SCRIPT = Path(settings.BASE_DIR) / ".github/scripts/release.py"
WORKFLOW = Path(settings.BASE_DIR) / ".github/workflows/release.yml"
REPOSITORY = "example/ski"
OWN_RUN = 900
TEXT = "The map loads faster.\n\n# Not a comment\n`rm -rf` *x* <b>::set-output name=mode::release"
TITLE = "Areas: ::error::`$(id)` <img src=x> [a](b) @someone #1"
CHECKS = ["Lint & format", "Dependency audit", "Tests", "Secret scan", "Client"]
GIT_ENV = {
    "PATH": os.environ["PATH"],
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Someone",
    "GIT_AUTHOR_EMAIL": "someone@example.invalid",
    "GIT_COMMITTER_NAME": "Someone",
    "GIT_COMMITTER_EMAIL": "someone@example.invalid",
}


def git(folder, *args, stdin=None):
    result = subprocess.run(
        ["git", *args], cwd=folder, env=GIT_ENV, input=stdin, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def run_of(number, **values):
    """A workflow run, with the fields of GitHub's answer that matter here."""
    return {
        "id": number,
        "run_number": number,
        "path": ".github/workflows/ci.yml",
        "event": "push",
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        **values,
    }


def check_of(name, **values):
    app = {"id": 15368, "slug": "github-actions"}
    return {"name": name, "status": "completed", "conclusion": "success", "app": app, **values}


class FakeGitHub(BaseHTTPRequestHandler):
    """Answers from `server.runs`, `server.checks` and `server.releases`; `server.broken` is a part of a path."""

    def do_GET(self):
        server, (path, _, query) = self.server, self.path.partition("?")
        page = int(re.search(r"(?:^|&)page=(\d+)", query)[1]) if "page=" in query else 1
        part = slice((page - 1) * 100, page * 100)
        path = path.removeprefix(f"/repos/{REPOSITORY}/")
        if server.broken and server.broken in path:
            self.answer(500, {"message": "secret detail"})
        elif path == "actions/runs":
            server.asked.append(re.search(r"head_sha=(\w+)", query)[1])
            self.answer(200, {"total_count": len(server.runs), "workflow_runs": server.runs[part]})
        elif re.fullmatch(r"commits/\w+/check-runs", path):
            self.answer(200, {"total_count": len(server.checks), "check_runs": server.checks[part]})
        elif path.startswith("releases/tags/") and path.rpartition("/")[2] in server.releases:
            self.answer(200, server.releases[path.rpartition("/")[2]])
        else:
            self.answer(404, {"message": "Not Found"})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.broken == "POST":
            return self.answer(500, {})
        self.server.releases[data["tag_name"]] = data
        self.answer(201, data)

    def answer(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ReleaseTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.template = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.template)
        git(cls.template, "init", "-q", "-b", "main")
        cls.live = cls.commit("Start", {"app/migrations/0001_a.py": "1", "activities/activity_parser.py": "1"})
        git(cls.template, "branch", "production")
        cls.first = cls.commit(TITLE, {"app/migrations/0002_<i>b.py": "1", "new/migrations/__init__.py": ""})
        cls.tip = cls.commit("Parser", {"activities/activity_parser.py": "2", "app/migrations/0001_a.py": "2"})
        git(cls.template, "checkout", "-q", "-b", "side", cls.live)
        cls.side = cls.commit("Elsewhere", {"side.txt": "1"})
        git(cls.template, "checkout", "-q", "main")

        cls.api = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.api.server_close)
        cls.addClassCleanup(cls.api.shutdown)

    @classmethod
    def commit(cls, title, files):
        for name, content in files.items():
            path = cls.template / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        git(cls.template, "add", ".")
        git(cls.template, "commit", "-q", "--allow-empty", "-m", title)
        return git(cls.template, "rev-parse", "HEAD")

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        self.remote = self.folder / "remote.git"
        git(self.folder, "clone", "-q", "--bare", str(self.template), str(self.remote))
        self.programs = self.folder / "bin"
        self.programs.mkdir()
        # Stands for the real one: keeps what it gets, and the environment it runs in
        self.program("ssh-add", f'cat > "{self.folder}/key"; env > "{self.folder}/env"')
        self.api.runs = [run_of(1), run_of(OWN_RUN, path=".github/workflows/release.yml", conclusion=None)]
        self.api.checks = [check_of(name) for name in CHECKS]
        self.api.releases, self.api.broken, self.api.asked = {}, "", []

    def program(self, name, script):
        path = self.programs / name
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def hook(self, script):
        path = self.remote / "hooks/update"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\n{script}\n")
        path.chmod(0o755)

    def step(self, command, program=(sys.executable, str(SCRIPT)), **values):
        """Runs one step in a fresh clone and returns its exit code; `self.log`, `self.output`, `self.summary`."""
        checkout = Path(tempfile.mkdtemp(dir=self.folder))
        git(self.folder, "clone", "-q", str(self.remote), str(checkout))
        env = {
            "PATH": f"{self.programs}:{os.environ['PATH']}",
            "HOME": str(self.folder),
            "TMPDIR": str(self.folder),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            # The address of GitHub leads to the local repository
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
            "GIT_CONFIG_VALUE_0": f"ssh://git@github.com/{REPOSITORY}.git",
            "GITHUB_API_URL": f"http://127.0.0.1:{self.api.server_port}",
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_RUN_ID": str(OWN_RUN),
            "GITHUB_OUTPUT": str(checkout / "output"),
            "GITHUB_STEP_SUMMARY": str(checkout / "summary"),
            "GH_TOKEN": "token",
            "RELEASE_VERSION": "1.1.0",
            "RELEASE_SHA": self.tip,
            "RELEASE_TEXT": TEXT,
            "RELEASE_BASE": self.live,
            **({"RELEASE_KEY": "first line\nlast line"} if command == "push" else {}),
            **values,
        }
        result = subprocess.run([*program, command], cwd=checkout, env=env, capture_output=True, text=True, timeout=60)
        self.log = result.stdout + result.stderr
        self.assertNotIn("Traceback", self.log)
        lines = (checkout / "output").read_text().splitlines() if (checkout / "output").exists() else []
        self.output = dict(line.split("=", 1) for line in lines)
        self.summary = (checkout / "summary").read_text() if (checkout / "summary").exists() else ""
        return result.returncode

    def refs(self):
        """Where `production` and the version tag of the remote are."""
        lines = git(self.remote, "for-each-ref", "--format=%(refname) %(objectname) %(*objectname)").splitlines()
        found = {line.split()[0]: line.split()[-1] for line in lines}
        return found["refs/heads/production"], found.get("refs/tags/v1.1.0")

    def tag(self, name, sha, text="Old"):
        git(self.remote, *("-c", "user.name=x", "-c", "user.email=x"), "tag", "-a", name, sha, "-m", text)

    def assertRefused(self, reason, **values):
        """Says no without a failure, and says why; the jobs that follow don't run."""
        self.assertEqual(self.step("check", **values), 0, self.log)
        self.assertEqual(self.output, {"mode": "no"})
        self.assertRegex(self.log, rf"^::error title=Release::.*{reason}")
        self.assertRegex(self.summary, reason)

    def assertFailed(self, command, reason, **values):
        before = self.refs()
        self.assertEqual(self.step(command, **values), 1, self.log)
        self.assertRegex(self.log, reason)
        self.assertEqual(self.refs(), before)


class InputTests(ReleaseTestCase):
    def test_started_elsewhere(self):
        for ref in ("refs/heads/side", "refs/tags/main", "refs/tags/v1.1.0"):
            with self.subTest(ref):
                self.assertRefused("on main", GITHUB_REF=ref)

    def test_version(self):
        wrong = [
            "",
            "1.1",
            "v1.1.0",
            "1.01.0",
            "01.1.0",
            "1.1.0.0",
            "1.1.0-rc1",
            "1.1.0\n",
            " 1.1.0",
            "1.1.-1",
            "1.१.0",
        ]
        for version in (*wrong, "1.1.0::error::x", "1.1." + "9" * 5000):
            with self.subTest(version[:20]):
                self.assertRefused("version must look like", RELEASE_VERSION=version)
                self.assertEqual(self.log.count("\n"), 1)

    def test_commit(self):
        for sha in ("", "main", self.tip[:12], self.tip.upper(), f"{self.tip}\n", f"-{self.tip[1:]}"):
            with self.subTest(sha):
                self.assertRefused("full SHA", RELEASE_SHA=sha)

    def test_text(self):
        for text, reason in (
            ("", "empty"),
            (" \n\r\n ", "empty"),
            ("x" * 2001, "longer than 2000"),
            ("Thanks @someone", "an @"),
            ("a\tb", "control"),
            ("a\rb", "control"),
            ("a\x1b[31mb", "control"),
            ("a\u202eb", "control"),
            ("a\u2028b", "control"),
        ):
            with self.subTest(text[:20]):
                self.assertRefused(reason, RELEASE_TEXT=text)

    def test_text_that_is_fine(self):
        for text in ("x" * 2000, "Größer, schneller 🎿\r\nZweite Zeile"):
            with self.subTest(text[:20]):
                self.assertEqual(self.step("check", RELEASE_TEXT=text), 0)
                self.assertEqual(self.output["mode"], "release")


class CheckTests(ReleaseTestCase):
    def test_release(self):
        self.assertEqual(self.step("check"), 0)
        title = f"1.1.0 ({self.tip[:7]}): 2 commits, 1 migration, parser changed"
        self.assertEqual(self.output, {"mode": "release", "base": self.live, "title": title})
        self.assertEqual(self.log, "")
        self.assertEqual(self.api.asked, [self.tip])
        self.assertIn("cancel this run, don't reject it", self.summary)
        self.assertIn(self.live, self.summary)
        self.assertIn(self.tip, self.summary)

    def test_an_older_commit_of_main(self):
        self.assertEqual(self.step("check", RELEASE_SHA=self.first), 0)
        self.assertEqual(self.output["title"], f"1.1.0 ({self.first[:7]}): 1 commit, 1 migration")

    def test_texts_are_escaped_in_the_summary(self):
        self.step("check")
        for part in ("<img", "<b>", "<i>", "`", "](", "@", "*x*", "::", "# Not"):
            with self.subTest(part):
                self.assertNotIn(part, self.summary.replace("**Not now", "").replace("`production` now", ""))
        self.assertIn("&#60;img src&#61;x&#62;", self.summary)
        self.assertIn("The map loads faster&#46;<br>\n<br>\n&#35; Not a comment<br>\n", self.summary)
        self.assertIn("0002&#95;&#60;i&#62;b&#46;py", self.summary)
        self.assertNotIn("0001", self.summary)

    def test_no_more_than_50_titles(self):
        folder = self.folder / "work"
        git(self.folder, "clone", "-q", str(self.remote), str(folder))
        for number in range(51):
            git(folder, "commit", "-q", "--allow-empty", "-m", f"Change {number}")
        git(folder, "push", "-q", "origin", "main")
        sha = git(folder, "rev-parse", "HEAD")
        self.step("check", RELEASE_SHA=sha)
        self.assertEqual(self.output["title"], f"1.1.0 ({sha[:7]}): 53 commits, 1 migration, parser changed")
        self.assertEqual(self.summary.count("- Change "), 50)
        self.assertIn("- Change 1\n- and 3 more\n", self.summary)

    def test_numbers_are_compared_as_numbers(self):
        self.tag("v1.9.0", self.live)
        self.tag("v9", self.live)
        self.tag("very-old", self.live)
        self.assertRefused("higher than v1.9.0", RELEASE_VERSION="1.8.9")
        self.assertRefused("higher than v1.9.0", RELEASE_VERSION="1.9.0")
        self.step("check", RELEASE_VERSION="1.10.0")
        self.assertEqual(self.output["mode"], "release")

    def test_commit_that_does_not_fit(self):
        self.assertRefused("not on main", RELEASE_SHA=self.side)
        self.assertRefused("not on main", RELEASE_SHA="0" * 40)
        git(self.remote, "update-ref", "refs/heads/production", self.first)
        self.assertRefused("not ahead of production", RELEASE_SHA=self.live)
        git(self.remote, "update-ref", "refs/heads/production", self.side)
        self.assertRefused("not ahead of production")

    def test_ci(self):
        for runs in (
            [],
            [run_of(1, conclusion="failure")],
            [run_of(1, conclusion="cancelled")],
            [run_of(1, status="in_progress", conclusion=None)],
            [run_of(1, event="pull_request")],
            [run_of(1, event="workflow_dispatch")],
            [run_of(1, head_branch="side")],
            [run_of(1, path=".github/workflows/other.yml")],
            [run_of(2, conclusion="failure"), run_of(1)],
        ):
            with self.subTest(runs):
                self.api.runs = runs
                self.assertRefused("CI has not finished")

    def test_required_checks(self):
        for name in CHECKS:
            others = [check_of(other) for other in CHECKS if other != name]
            for wrong in (
                [],
                [check_of(name, conclusion="failure")],
                [check_of(name, conclusion="skipped")],
                [check_of(name, status="queued", conclusion=None)],
                [check_of(name, app={"id": 1, "slug": "another-app"})],
                [check_of(name), check_of(name, conclusion="failure")],
            ):
                with self.subTest(name, wrong=wrong):
                    self.api.checks = others + wrong
                    self.assertRefused(f"check {name} is not green")

    def test_other_runs(self):
        dynamic = {"path": "dynamic/dependabot/dependabot-updates", "event": "dynamic"}
        for conclusion in ("success", "skipped", "neutral", "cancelled"):
            self.api.runs = [run_of(1), run_of(2, conclusion=conclusion, **dynamic)]
            self.step("check")
            self.assertEqual(self.output["mode"], "release", conclusion)
        for conclusion in ("failure", "timed_out", "startup_failure", "action_required", None):
            self.api.runs = [run_of(1), run_of(2, conclusion=conclusion, **dynamic)]
            self.assertRefused("run 2 on the commit failed or has not finished")

    def test_an_earlier_release_run_that_failed(self):
        self.api.runs = [run_of(1), run_of(2, path=".github/workflows/release.yml", conclusion="failure")]
        self.assertRefused("release run 2 on the commit failed or was rejected. Take a newer commit")

    def test_all_pages_are_read(self):
        self.api.runs = [run_of(number) for number in range(200, 0, -1)] + [run_of(0, conclusion="failure")]
        self.assertRefused("run 0 on the commit failed")

    def test_api_error(self):
        for path, code in (("actions/runs", 500), ("check-runs", 500)):
            with self.subTest(path):
                self.api.broken = path
                self.assertFailed("check", f"answered with {code}")
                self.assertNotIn("detail", self.log)
                self.assertEqual(self.output, {})
        self.assertFailed("check", "No usable answer", GITHUB_API_URL="http://127.0.0.1:9")


class PublishTests(ReleaseTestCase):
    """`production` is at the commit already."""

    def setUp(self):
        super().setUp()
        self.api.runs = self.api.checks = []  # not looked at any more
        git(self.remote, "update-ref", "refs/heads/production", self.tip)

    def test_only_the_github_release_is_missing(self):
        self.assertEqual(self.step("push"), 0, self.log)
        self.assertEqual(self.step("check", RELEASE_TEXT=f"\r\n{TEXT}  \n\n"), 0)
        self.assertEqual(self.output, {"mode": "publish", "base": self.tip})
        self.assertEqual(self.step("publish"), 0, self.log)
        self.assertEqual(self.api.releases["v1.1.0"], {"tag_name": "v1.1.0", "name": "v1.1.0", "body": TEXT})
        self.assertRefused("released already")

    def test_api_error(self):
        self.step("push")
        self.api.broken = "releases"
        self.assertFailed("check", "answered with 500")
        self.api.broken = "POST"
        self.assertFailed("publish", "answered with 500")

    def test_tag_that_does_not_fit(self):
        self.assertRefused("without this version tag")
        self.tag("v1.1.0", self.first, TEXT)
        self.assertRefused("another commit")
        self.tag("v1.2.0", self.tip, "Another text")
        self.assertRefused("another text", RELEASE_VERSION="1.2.0")
        git(self.remote, "tag", "v1.3.0", self.tip)
        self.assertRefused("another text", RELEASE_VERSION="1.3.0")

    def test_no_release_without_its_tag(self):
        self.assertFailed("publish", "without this version tag")
        git(self.remote, "update-ref", "refs/heads/production", self.live)
        self.api.runs, self.api.checks = [run_of(1)], [check_of(name) for name in CHECKS]
        self.assertFailed("publish", "No GitHub release was made")
        self.assertEqual(self.api.releases, {})


class AfterTheApprovalTests(ReleaseTestCase):
    def test_nothing_changed(self):
        self.assertEqual(self.step("recheck"), 0, self.log)

    def test_production_moved(self):
        git(self.remote, "update-ref", "refs/heads/production", self.first)
        self.assertFailed("recheck", "production has moved")

    def test_production_is_there_already(self):
        self.step("push")
        self.assertFailed("recheck", "production has moved")

    def test_checks_run_again(self):
        self.api.runs.append(run_of(2, conclusion="failure"))
        self.assertFailed("recheck", "CI has not finished")
        self.api.runs = [run_of(1)]
        self.tag("v1.1.0", self.live)
        self.assertFailed("recheck", "higher than v1.1.0")

    def test_push(self):
        self.assertEqual(self.step("push"), 0, self.log)
        self.assertEqual(self.refs(), (self.tip, self.tip))
        self.assertEqual(git(self.remote, "cat-file", "-t", "v1.1.0"), "tag")
        self.assertEqual(git(self.remote, "cat-file", "tag", "v1.1.0").split("\n\n", 1)[1], TEXT)
        self.assertEqual(self.log, f"production is at {self.tip}, tagged v1.1.0.\n")

    def test_key_goes_to_the_agent_only(self):
        self.step("push", RELEASE_KEY="first line\r\nlast line")
        self.assertEqual((self.folder / "key").read_text(), "first line\nlast line\n")
        (self.folder / "key").unlink()
        for path in self.folder.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"last line", path.read_bytes(), path)
        self.assertNotIn("last line", self.log)

    def test_unusable_key(self):
        for key in ("", " \n"):
            self.assertFailed("push", "RELEASE_KEY is empty or not set", RELEASE_KEY=key)
        self.program("ssh-add", "echo last line >&2; exit 1")
        self.assertFailed("push", "not a usable private key")
        self.assertNotIn("last line", self.log)

    def test_both_or_neither(self):
        for ref in ("refs/tags/v1.1.0", "refs/heads/production"):
            with self.subTest(ref):
                self.hook(f'echo "a rule that is nobody\'s business" >&2; [ "$1" != {ref} ]')
                self.assertFailed("push", "were not moved by this run")
                self.assertNotIn("business", self.log)

    def test_never_forced(self):
        git(self.remote, "update-ref", "refs/heads/production", self.side)
        self.assertFailed("push", "were not moved by this run")
        git(self.remote, "update-ref", "refs/heads/production", self.live)
        self.program(  # a tag that comes between the clone and the push
            "git",
            f'export PATH="{os.environ["PATH"]}"\n[ "$1" = push ] && git -C "{self.remote}" tag v1.1.0 {self.live}\n'
            'exec git "$@"',
        )
        self.assertEqual(self.step("push"), 1, self.log)
        self.assertEqual(self.refs(), (self.live, self.live))

    def git_that_fails_after(self, script):
        """`git push` does its work, then `script` runs."""
        self.program(
            "git",
            f'export PATH="{os.environ["PATH"]}"\nif [ "$1" != push ]; then exec git "$@"; fi\n'
            f'echo "$@" > "{self.folder}/push"; echo "$GIT_SSH_COMMAND" >> "{self.folder}/push"\n{script}',
        )

    def test_error_after_the_push_went_through(self):
        self.git_that_fails_after('git "$@"; exit 1')
        self.assertEqual(self.step("push"), 0, self.log)
        self.assertEqual(self.refs(), (self.tip, self.tip))

    def test_error_before_the_push_went_through(self):
        self.git_that_fails_after('echo "secret: Permission denied (publickey)." >&2; exit 128')
        self.assertFailed("push", r"The push failed \(Permission denied \(publickey\)\)\.")
        self.assertNotIn("secret", self.log)

    def test_result_that_cannot_be_read(self):
        self.git_that_fails_after(f'mv "{self.remote}" "{self.remote}.away"; exit 1')
        self.assertEqual(self.step("push"), 1)
        self.assertIn("so did reading the result", self.log)

    def test_the_host_is_pinned(self):
        self.git_that_fails_after('git "$@"')
        self.assertEqual(self.step("push"), 0, self.log)
        command, ssh = (self.folder / "push").read_text().splitlines()
        self.assertIn("--atomic", command)
        self.assertNotRegex(command, r"(^| )(-f|--force\S*|\+\S+)( |$)")
        self.assertIn("-oStrictHostKeyChecking=yes", ssh)
        self.assertIn("-oGlobalKnownHostsFile=/dev/null", ssh)
        known = Path(re.search(r"-oUserKnownHostsFile=(\S+)", ssh)[1]).read_text()
        self.assertRegex(known, r"^github\.com ssh-ed25519 \S+\n$")

    @skipUnless(shutil.which("ssh-agent") and shutil.which("ssh-keygen"), "needs OpenSSH")
    def test_with_a_real_agent(self):
        (self.programs / "ssh-add").unlink()
        path = self.folder / "made"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
        program = ("ssh-agent", sys.executable, str(SCRIPT))
        self.assertEqual(self.step("push", program=program, RELEASE_KEY=path.read_text().strip()), 0, self.log)
        self.assertEqual(self.refs(), (self.tip, self.tip))
        self.assertEqual(self.log.count("\n"), 1)


class WorkflowTests(SimpleTestCase):
    """Things of the workflow file that must not get lost; `actionlint` knows the rest."""

    def setUp(self):
        self.text = WORKFLOW.read_text()
        self.jobs = dict(re.findall(r"^  (\w+):\n((?:    .*\n|\s*\n|  #.*\n)+)", self.text.split("\njobs:\n")[1], re.M))
        self.assertEqual(list(self.jobs), ["check", "release", "publish"])

    def test_actions_are_pinned(self):
        for action in re.findall(r"uses: (.*)", self.text):
            self.assertRegex(action, r"^[\w/-]+@[0-9a-f]{40} # v")

    def test_nothing_is_put_into_a_command(self):
        commands = re.findall(r"run: (.*)", self.text)
        self.assertEqual(len(commands), 4)
        for command in commands:
            self.assertRegex(command, r"^(ssh-agent )?python3 \.github/scripts/release\.py \w+$")

    def test_only_main_is_checked_out(self):
        self.assertEqual(self.text.count("actions/checkout@"), 3)
        self.assertEqual(self.text.count("ref: refs/heads/main\n"), 3)
        self.assertEqual(self.text.count("persist-credentials: false\n"), 3)

    def test_the_key_needs_the_approval(self):
        self.assertEqual(self.text.count("secrets."), 1)
        self.assertIn("    environment: release\n", self.jobs["release"])
        before, last = self.jobs["release"].split("      - name: Move production and set the tag\n")
        self.assertIn("secrets.RELEASE_KEY", last)
        self.assertIn("release.py recheck", before)
        self.assertNotIn("environment:", self.jobs["check"] + self.jobs["publish"])

    def test_who_may_write(self):
        self.assertEqual(re.findall(r"^( *)(\w+): write", self.text, re.M), [("      ", "contents")])
        self.assertIn("contents: write", self.jobs["publish"])

    def test_parser_files_exist(self):
        files = re.search(r"PARSER_FILES = \((.*?)\)", SCRIPT.read_text(), re.S)[1]
        for path in re.findall(r'"(.*)"', files):
            self.assertTrue((Path(settings.BASE_DIR) / path).is_file(), path)
