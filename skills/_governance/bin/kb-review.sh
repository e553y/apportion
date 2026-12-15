#!/bin/bash
# launchd and on-demand entry point. Python owns the entire-job lock.
set -eu
export PATH="${SWARM_REVIEW_PATH:-$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin}"
HERE="$(cd -- "$(dirname -- "$0")" && pwd)"
exec /usr/bin/python3 "$HERE/kb_review.py"
