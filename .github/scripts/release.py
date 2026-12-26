"""The steps of the workflow "Release" (.github/workflows/release.yml, ADR-0018).

    release.py check      may this be released? Writes the outputs `mode`, `base`, `title` and the summary
    release.py recheck    the same checks after the approval; fails if anything changed
    release.py push       moves `production` and sets the version tag, both or neither
    release.py publish    adds the GitHub release to the tag

Inputs come from the environment only. The texts of people (release text, commit titles) go to Git by stdin, to the
API as JSON and to the summary escaped: never to a shell or an output, and this script prints none of them. The log
is public, though, and the runner prints the `env` of each step there: the inputs, the release text included, are
public as soon as the run starts, also if it is refused. What Git or SSH print is not passed on.
"""

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path

CI_WORKFLOW = ".github/workflows/ci.yml"
RELEASE_WORKFLOW = ".github/workflows/release.yml"
# The checks that `main` and `production` require
REQUIRED_CHECKS = ("Lint & format", "Dependency audit", "Tests", "Secret scan", "Client")
HARMLESS = ("success", "skipped", "neutral", "cancelled")

# The parser and the modules that decide with it what a day's result is: a change needs a look at the baseline (docs/agents.md)
PARSER_FILES = (
    "activities/activity_parser.py",
    "activities/ingest/files.py",
    "activities/ingest/fit.py",
    "activities/ingest/track.py",
    "activities/utils/data_processing.py",
    "activities/utils/track_stats.py",
    "osm/geodesy.py",
    "osm/history.py",
    "osm/models.py",  # which types of lift count
    "osm/same_areas.py",
    "osm/topology.py",
)

MAX_TEXT = 2000
MAX_TITLES = 50
NUMBER = r"(?:0|[1-9][0-9]{0,5})"
VERSION = re.compile(rf"{NUMBER}\.{NUMBER}\.{NUMBER}")
# Control characters, invisible ones (they can change the order of a text) and other line breaks
UNWANTED = ("Cc", "Cf", "Cs", "Zl", "Zp")

PRODUCTION = "refs/heads/production"
# Published by GitHub: "GitHub's SSH key fingerprints" in its documentation
KNOWN_HOSTS = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n"
SSH_OPTIONS = ("StrictHostKeyChecking=yes", "HostKeyAlgorithms=ssh-ed25519", "BatchMode=yes", "ConnectTimeout=20")
# Parts of error messages that help and say nothing private; the rest of the output is not shown
SSH_HINTS = ("Host key verification failed", "Permission denied (publickey)", "marked as read only", "timed out")


class Stop(Exception):
    """This can't be released (now). The message is shown to everyone."""


# --- Git, API, output ---


def git(*args, stdin=None):
    result = subprocess.run(
        ["git", *args], input=stdin, capture_output=True, check=True, timeout=60, encoding="utf-8", errors="replace"
    )
    return result.stdout


def commit_of(ref):
    return git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()


def is_ancestor(older, newer):
    result = subprocess.run(["git", "merge-base", "--is-ancestor", older, newer], capture_output=True, timeout=60)
    if result.returncode > 1:
        result.check_returncode()
    return result.returncode == 0


def api(path, data=None):
    request = urllib.request.Request(
        f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        data=None if data is None else json.dumps(data).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def api_list(path, key):
    items, page = [], 1
    while True:
        found = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")[key]
        items += found
        if len(found) < 100:
            return items
        page += 1


def show_error(message):
    print(f"::error title=Release::{message}")


def append(variable, text):
    with open(os.environ[variable], "a", encoding="utf-8") as file:
        file.write(text)


def escaped(text):
    """Every character but plain letters, digits and spaces as a number, so that neither Markdown nor HTML sees it."""
    return re.sub(r"[^A-Za-z0-9 ]", lambda match: f"&#{ord(match[0])};", text.strip())


def counted(number, word):
    return f"{number or 'no'} {word}{'' if number == 1 else 's'}"


# --- Checks ---


def read_inputs():
    """The version, the commit and the text, or `Stop`. The message never repeats the input."""
    version, sha, text = (os.environ[f"RELEASE_{name}"] for name in ("VERSION", "SHA", "TEXT"))
    if os.environ["GITHUB_REF"] != "refs/heads/main":
        raise Stop("Start this workflow on main.")
    if not VERSION.fullmatch(version):
        raise Stop("The version must look like 1.2.3, without a v and without leading zeros.")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise Stop("The commit must be a full SHA: 40 characters, 0-9 and a-f.")
    text = text.replace("\r\n", "\n")
    if not text.strip():
        raise Stop("The text is empty.")
    if len(text) > MAX_TEXT:
        raise Stop(f"The text is longer than {MAX_TEXT} characters.")
    if "@" in text:
        raise Stop("The text must not contain an @.")
    if any(character != "\n" and unicodedata.category(character) in UNWANTED for character in text):
        raise Stop("The text contains control characters or invisible ones.")
    return version, sha, tidy(text)


def tidy(text):
    """The text as Git stores it with `--cleanup=whitespace`, so that it can be compared with that of a tag."""
    return git("stripspace", stdin=text).strip()


def check_number(version):
    """No such tag yet, and higher than every version so far."""
    number = [int(part) for part in version.split(".")]
    for tag in git("for-each-ref", "--format=%(refname:strip=2)", "refs/tags/v*").split():
        if VERSION.fullmatch(tag[1:]) and [int(part) for part in tag[1:].split(".")] >= number:
            raise Stop(f"The version must be higher than {tag}, which exists.")


def check_runs(sha):
    """CI is green for the commit, and nothing else on it failed or still runs: the hosting looks at every run."""
    runs = [
        run
        for run in api_list(f"actions/runs?head_sha={sha}", "workflow_runs")
        if str(run["id"]) != os.environ["GITHUB_RUN_ID"]
    ]
    ci_runs = [run for run in runs if (run["path"], run["event"], run["head_branch"]) == (CI_WORKFLOW, "push", "main")]
    latest = max(ci_runs, key=lambda run: run["run_number"], default=None)
    if latest is None or latest["conclusion"] != "success":
        raise Stop("CI has not finished with success for the commit on main.")

    checks = api_list(f"commits/{sha}/check-runs?filter=latest", "check_runs")
    for name in REQUIRED_CHECKS:
        results = {
            check["conclusion"]
            for check in checks
            if check["name"] == name and (check["app"] or {}).get("slug") == "github-actions"
        }
        if results != {"success"}:
            raise Stop(f"The check {name} is not green for the commit.")

    for run in runs:
        if run is latest or run["conclusion"] in HARMLESS:
            continue
        if run["path"] == RELEASE_WORKFLOW and run["status"] == "completed":
            raise Stop(
                f"The release run {run['id']} on the commit failed or was rejected. Take a newer commit of main. Or, to "
                "free this one: repeat that run (all jobs), cancel it once it waits, then start the new one."
            )
        raise Stop(f"The run {run['id']} on the commit failed or has not finished.")


def evaluate():
    """("release" or "publish", where `production` is now), or `Stop` with the reason."""
    version, sha, text = read_inputs()
    base = commit_of("refs/remotes/origin/production")
    if sha == base:
        check_unpublished(version, sha, text)
        return "publish", base
    check_number(version)
    try:
        on_main = commit_of(sha) == sha and is_ancestor(sha, "refs/remotes/origin/main")
    except subprocess.CalledProcessError:  # no such commit
        on_main = False
    if not on_main:
        raise Stop("The commit is not on main.")
    if not is_ancestor(base, sha):
        raise Stop("The commit is not ahead of production.")
    check_runs(sha)
    return "release", base


def check_unpublished(version, sha, text):
    """`production` is at the commit already: its tag is right, and only the GitHub release is missing."""
    tag = f"refs/tags/v{version}"
    if not git("for-each-ref", tag):
        raise Stop("production is at this commit already, but without this version tag.")
    if commit_of(tag) != sha:
        raise Stop("The version tag exists with another commit.")
    if git("cat-file", "-t", tag).strip() != "tag" or tag_text(tag) != text:
        raise Stop("The version tag exists with another text.")
    try:
        api(f"releases/tags/v{version}")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return
        raise
    raise Stop("This version is released already.")


def tag_text(tag):
    return tidy(git("cat-file", "tag", tag).split("\n\n", 1)[1])


# --- Commands ---


def check():
    try:
        mode, base = evaluate()
    except Stop as reason:
        # Green all the same: the hosting skips a commit with a failed run
        show_error(reason)
        append("GITHUB_OUTPUT", "mode=no\n")
        append("GITHUB_STEP_SUMMARY", f"## Not released\n\n{reason}\n")
        return
    version, sha, text = read_inputs()
    append("GITHUB_OUTPUT", f"mode={mode}\nbase={base}\n")
    if mode == "publish":
        append("GITHUB_STEP_SUMMARY", f"## {version} is live\n\nOnly the GitHub release is missing. It is added now.\n")
        return

    commits = f"{base}..{sha}"
    titles = git("log", "-z", "--format=%s", commits).split("\0")[:-1]
    added = git("diff", "-z", "--name-only", "--no-renames", "--diff-filter=A", base, sha, "--", "*/migrations/*.py")
    migrations = [path for path in added.split("\0") if path and not path.endswith("/__init__.py")]
    parser = bool(git("diff", "--name-only", "--no-renames", base, sha, "--", *PARSER_FILES))
    title = f"{version} ({sha[:7]}): {counted(len(titles), 'commit')}, {counted(len(migrations), 'migration')}"
    title += ", parser changed" if parser else ""
    append("GITHUB_OUTPUT", f"title={title}\n")

    lines = [
        f"## {title}",
        "",
        "**Not now: cancel this run, don't reject it.** A rejected run counts as failed and blocks the commit.",
        "",
        "<br>\n".join(escaped(line) for line in text.split("\n")),
        "",
        f"- `production` now: {base}",
        f"- After the approval: {sha}",
        "",
        "### New migrations",
        "",
        *([f"- {escaped(path)}" for path in migrations] or ["None"]),
        "",
        "### Commits",
        "",
        *[f"- {escaped(line)}" for line in titles[:MAX_TITLES]],
        *([f"- and {len(titles) - MAX_TITLES} more"] if len(titles) > MAX_TITLES else []),
        "",
    ]
    append("GITHUB_STEP_SUMMARY", "\n".join(lines))


def recheck():
    mode, base = evaluate()
    if mode != "release" or base != os.environ["RELEASE_BASE"]:
        raise Stop("production has moved since the check. Nothing was pushed. Start again.")


def push():
    # Taken out of the environment first, so that no program started below inherits it. The agent started before this
    # script and has the key in its own environment until it ends with this step
    key = os.environ.pop("RELEASE_KEY", "").replace("\r\n", "\n").strip()
    if not key:
        raise Stop("The secret RELEASE_KEY is empty or not set. Nothing was pushed.")
    version, sha, text = read_inputs()
    if subprocess.run(["ssh-add", "-q", "-"], input=f"{key}\n", capture_output=True, text=True).returncode:
        raise Stop("RELEASE_KEY is not a usable private key. Nothing was pushed.")

    known_hosts = Path(tempfile.mkdtemp()) / "known_hosts"
    known_hosts.write_text(KNOWN_HOSTS)
    options = (*SSH_OPTIONS, f"UserKnownHostsFile={known_hosts}", "GlobalKnownHostsFile=/dev/null")
    os.environ["GIT_SSH_COMMAND"] = shlex.join(["ssh", "-F", "/dev/null", *(f"-o{option}" for option in options)])
    remote = f"ssh://git@github.com/{os.environ['GITHUB_REPOSITORY']}.git"

    tag = f"refs/tags/v{version}"
    who = ("-c", "user.name=github-actions[bot]")
    who += ("-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com")
    git(*who, "tag", "-a", "--cleanup=whitespace", "-F", "-", f"v{version}", sha, stdin=text)
    try:
        # Both or neither, and never forced: Git and GitHub refuse anything but a fast-forward and a new tag
        git("push", "--atomic", remote, f"{sha}:{PRODUCTION}", f"{tag}:{tag}")
    except subprocess.SubprocessError as error:
        # The answer can get lost after GitHub has moved both: what counts is where they are now
        output = str(getattr(error, "stderr", None) or "")
        hint = "".join(f" ({part})" for part in SSH_HINTS if part in output)
        try:
            lines = git("ls-remote", remote, PRODUCTION, tag).splitlines()
        except subprocess.SubprocessError:
            raise Stop(f"The push failed{hint}, and so did reading the result. Compare production and the tag.")
        there = {ref: value for value, ref in (line.split("\t") for line in lines)}
        if (there.get(PRODUCTION), there.get(tag)) != (sha, git("rev-parse", tag).strip()):
            raise Stop(f"The push failed{hint}. production and the version tag were not moved by this run.")
    print(f"production is at {sha}, tagged v{version}.")


def publish():
    """Only for a tag that exists: for another one, GitHub would make a tag of its own."""
    mode, _ = evaluate()
    if mode != "publish":
        raise Stop("production or the version tag is not where it should be. No GitHub release was made.")
    tag = f"v{os.environ['RELEASE_VERSION']}"
    api("releases", {"tag_name": tag, "name": tag, "body": tag_text(f"refs/tags/{tag}")})
    print(f"The GitHub release {tag} is there.")


def main():
    try:
        {"check": check, "recheck": recheck, "push": push, "publish": publish}[sys.argv[1]]()
        return 0
    except Stop as reason:
        show_error(reason)
    except urllib.error.HTTPError as error:
        show_error(f"GitHub's API answered with {error.code}. Repeat the run.")
    except subprocess.SubprocessError as error:
        show_error(f"{' '.join(error.cmd[:2])} failed.")
    except (OSError, ValueError) as error:
        show_error(f"No usable answer from GitHub's API ({type(error).__name__}). Repeat the run.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
