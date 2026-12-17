#!/usr/bin/env bash
# The image tag for the current tree:
#   v1.2.3                   on a clean checkout of a release tag
#   <sha7>                   on a clean commit
#   <sha7>-dirty-<hash7>     with uncommitted changes (hash of the changes, so rebuilding the same
#                            tree gives the same tag; `make push` refuses these)
set -euo pipefail
cd "$(dirname "$0")/.."

if ! git rev-parse --verify -q HEAD >/dev/null; then
  base="0000000"
  changes=$(git ls-files -z -co --exclude-standard | sort -z | xargs -0 -r sha1sum)
else
  base=$(git rev-parse --short=7 HEAD)
  changes=$( (git diff HEAD; git ls-files -z -o --exclude-standard | sort -z | xargs -0 -r sha1sum) )
fi

if [ -z "$changes" ]; then
  git describe --tags --exact-match 2>/dev/null || echo "$base"
else
  echo "$base-dirty-$(printf '%s' "$changes" | sha1sum | cut -c1-7)"
fi
