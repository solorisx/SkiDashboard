#!/usr/bin/env bash
# May SHA be released as VERSION? Run before the approval and again after it (.github/workflows/release.yml).
set -euo pipefail

stop() { echo "::error title=Release::$1"; exit 1; }

[ "$GITHUB_REF" = refs/heads/main ] || stop "Start this workflow on main."
number='(0|[1-9][0-9]*)'
[[ $VERSION =~ ^$number\.$number\.$number$ ]] || stop "The version must look like 1.2.3."
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || stop "The commit must be a full SHA."
[[ $TEXT =~ [^[:space:]] ]] || stop "The text is empty."

git fetch --quiet --tags origin

# Full names of the branches: a short one could also be a tag
main=refs/remotes/origin/main production=refs/remotes/origin/production
git merge-base --is-ancestor "$SHA" "$main" || stop "The commit is not on main."
[ "$SHA" != "$(git rev-parse "$production")" ] || stop "production is at this commit already."
git merge-base --is-ancestor "$production" "$SHA" || stop "The commit is not ahead of production."

last=$(git tag --list 'v[0-9]*' --sort=version:refname | tail -n 1)
highest=$(printf '%s\n' "$last" "v$VERSION" | sort --version-sort | tail -n 1)
[ "$highest" != "$last" ] || stop "The version must be higher than $last."

green=$(gh run list --repo "$GITHUB_REPOSITORY" --workflow ci.yml --branch main --event push --commit "$SHA" \
  --status success --json databaseId --jq length) || stop "GitHub did not say whether CI is green. Try again."
[ "$green" -gt 0 ] || stop "CI has not finished with success for this commit."
