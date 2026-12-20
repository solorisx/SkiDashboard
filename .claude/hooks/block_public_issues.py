#!/usr/bin/env python3
"""PreToolUse hook: stop agents from writing to issues in the public code repo.

The code repo (solorisx/SkiDashboard) is public. Issues, specs, reviews and anything
security-related belong in the private planning repo (solorisx/slopelog-planning),
see docs/agents.md -> "Public and private". This hook blocks, for the public repo:

- creating an issue (`gh api .../issues` with a write, `gh issue create`);
- commenting on, labelling or editing an issue that is not a pull request.

PR comments stay allowed: GitHub serves them through the same issues endpoints, so for
issues/<n>/... writes the hook asks the API whether <n> is a PR. If that lookup fails,
it blocks (fail closed). Exit code 2 blocks the call and shows stderr to the agent.
"""

import json
import re
import subprocess
import sys

PUBLIC = r"solorisx/skidashboard"
PLANNING = "solorisx/slopelog-planning"
WRITE_FLAGS = re.compile(
    r"(^|\s)(-X\s*(POST|PATCH|PUT|DELETE)|--method[ =](POST|PATCH|PUT|DELETE)|-f|-F|--field|--raw-field|--input)(\s|=|$)",
    re.I,
)
ISSUE_PATH = re.compile(PUBLIC + r"/issues(?:/(\d+))?(?:/(comments|labels|assignees))?(?=[\s'\"?]|$)", re.I)
GH_ISSUE = re.compile(r"\bgh\s+issue\s+(create|comment|edit|reopen|close|transfer|pin|lock|develop)\b", re.I)


def block(reason):
    print(
        f"Blocked: {reason} The code repo is public. Put issues, specs, findings and comments in "
        f"{PLANNING} instead (docs/agents.md -> 'Public and private').",
        file=sys.stderr,
    )
    sys.exit(2)


def is_pull_request(number):
    try:
        out = subprocess.run(
            ["gh", "api", f"repos/{PUBLIC}/issues/{number}", "--jq", 'has("pull_request")'],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except Exception:
        return False
    return out.returncode == 0 and out.stdout.strip() == "true"


def check(cmd):
    for segment in re.split(r"&&|\|\||;|\n|\|", cmd):
        seg = segment.strip()
        if not seg:
            continue
        m = GH_ISSUE.search(seg)
        if m:
            repo = re.search(r"(?:-R|--repo)[ =]?['\"]?([\w.-]+/[\w.-]+)", seg)
            if not repo or repo.group(1).lower() != PLANNING:
                block(f"`gh issue {m.group(1)}` without `--repo {PLANNING}`.")
        if ("gh api" in seg or "api.github.com" in seg) and re.search(PUBLIC, seg, re.I):
            explicit_get = re.search(r"(-X\s*|--method[ =])GET\b", seg, re.I)
            writes = (
                not explicit_get
                and WRITE_FLAGS.search(seg)
                or ("curl" in seg and re.search(r"-X\s*(POST|PATCH|PUT)|(-d|--data)\b", seg))
            )
            p = ISSUE_PATH.search(seg)
            if writes and p:
                number = p.group(1)
                if number is None:
                    block("creating an issue in the public repo.")
                if not is_pull_request(number):
                    block(f"writing to public issue #{number}, which is not a pull request.")


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if data.get("tool_name") != "Bash":
        return 0
    check(data.get("tool_input", {}).get("command", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
