#!/bin/sh
# Prints the release number of a commit: the highest vX.Y.Z tag on it. Nothing without one or without an answer.
# Run by the Dockerfile's `release` stage; always exits 0, so a build never fails on it.
# Usage: release-number.sh <commit> [repository]
commit=$1
repository=${2:-https://github.com/solorisx/SkiDashboard.git}
[ -n "$commit" ] || exit 0

# timeout signals the whole process group, so git's helpers end with it
tags=$(GIT_TERMINAL_PROMPT=0 timeout -k 1 10 git ls-remote --tags "$repository") || exit 0

# An annotated tag names its commit on the line ending in ^{}, a lightweight one on its own line
printf '%s\n' "$tags" |
    while read -r sha ref; do
        ref=${ref%'^{}'}
        [ "$sha" = "$commit" ] && printf '%s\n' "${ref#refs/tags/v}"
    done |
    grep -xE '[0-9]+\.[0-9]+\.[0-9]+' | sort -V | tail -n 1
exit 0
