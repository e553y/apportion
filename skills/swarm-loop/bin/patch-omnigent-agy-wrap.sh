#!/usr/bin/env bash
# patch-omnigent-agy-wrap.sh [--check|--apply|--revert]   (default: --apply)
#
# With the apportion checkout, use patches/apply.sh instead. If this script was
# applied on its own, run it with --revert before patches/apply.sh.
#
# Fixes the "antigravity worker gets the message typed but never Enter" bug in
# omnigent's agy bridge (diagnosed 2026-11-16, swarm item 019; omnigent 0.18.0,
# agy CLI 1.5.9).
#
# Root cause: omnigent.harnesses.antigravity_native.bridge._paste_and_submit only
# presses Enter after it SEES the pasted draft in agy's composer. It looks for a
# "needle" (first 24 chars of the message's first line) inside ONE composer row
# at a time. agy soft-wraps the composer at ~78 cols (at word boundaries, or
# mid-token for long paths), so "Read and follow /Users/<you>/.../briefing.md" renders
# as "> Read and follow" + "/Users/<you>/..." and the needle "Read and follow /Users/<"
# never matches. After 5s the bridge raises
#   "agy did not render the pasted message in its input box before submit"
# and NEVER sends Enter: the session shows the draft sitting in the composer.
#
# Bug 2 (same symptom): a multi-line message of <13 lines that is taller than
# the composer scrolls; the first line (needle) is hidden behind "↑ N more lines".
#
# Fix: if no single row matches, also match the needle against the composer rows
# joined together with all whitespace removed (wrap-insensitive). Same function
# is used for post-Enter "draft left the composer" verification, so submit
# verification also becomes wrap-correct.
#
# Effect timing: omnigent zygotes refuse to fork once any package .py changes
# ("refusing to fork a mixed-version ..."), so NEW runners exec a fresh
# interpreter and load the patched file. A runner process that has ALREADY
# imported the agy bridge (it ran an agy child before the patch) keeps the old
# code until it restarts. `uv tool upgrade/reinstall omnigent` REVERTS the patch:
# re-run this script (--check exits 1 when the patch is missing).
set -euo pipefail
MODE="${1:---apply}"
PY="${OMNIGENT_PYTHON:-$HOME/.local/share/uv/tools/omnigent/bin/python}"
FILE=$("$PY" -I -c 'import omnigent.harnesses.antigravity_native.bridge as b; print(b.__file__)')
MARK="swarm-loop patch agy-wrap-needle v2"
BACKUP_DIR="$HOME/agent-skills/swarm-loop/patches/backup"

case "$MODE" in
  --check)
    if grep -q "$MARK" "$FILE"; then echo "PATCHED: $FILE"; exit 0; fi
    echo "NOT PATCHED: $FILE (run $0 --apply)"; exit 1 ;;
  --revert)
    B=$(ls -t "$BACKUP_DIR"/bridge.py.* 2>/dev/null | head -1 || true)
    [ -n "$B" ] || { echo "no backup found in $BACKUP_DIR" >&2; exit 1; }
    cp "$B" "$FILE"; echo "reverted $FILE from $B"; exit 0 ;;
  --apply) ;;
  *) echo "usage: $0 [--check|--apply|--revert]" >&2; exit 2 ;;
esac

if grep -q "$MARK" "$FILE"; then echo "already patched: $FILE"; exit 0; fi
mkdir -p "$BACKUP_DIR"
VER=$("$PY" -I -c 'from omnigent.version import VERSION; print(VERSION)')
cp "$FILE" "$BACKUP_DIR/bridge.py.$VER.$(date +%Y%m%d%H%M%S)"

"$PY" -I - "$FILE" "$MARK" <<'EOF'
import sys
path, mark = sys.argv[1], sys.argv[2]
src = open(path, encoding="utf-8").read()
old = """    return any(
        line == normalized_needle
        or line.startswith(normalized_needle)
        or normalized_needle in line
        for line in candidates
    )
"""
new = f"""    if any(
        line == normalized_needle
        or line.startswith(normalized_needle)
        or normalized_needle in line
        for line in candidates
    ):
        return True
    # [{mark}] (1) A multi-line draft taller than the composer
    # (below agy's 13-line placeholder threshold) scrolls: the first line holding
    # the needle is hidden behind a "↑ N more lines" row. Like the placeholder,
    # that row IS the draft.
    if any(re.search(r"\\u2191\\s*\\d+\\s+more\\s+lines?", line) for line in candidates):
        return True
    # (2) agy soft-wraps the composer (~78 cols, at word boundaries or
    # mid-token), so a needle that spans a wrap matches no single row and the
    # bridge never pressed Enter. Match wrap-insensitively too.
    squashed_needle = "".join(normalized_needle.split())
    return bool(squashed_needle) and squashed_needle in "".join("".join(candidates).split())
"""
if src.count(old) != 1:
    sys.exit("patch anchor not found exactly once — omnigent changed; inspect "
             "_draft_in_input_region by hand before patching")
open(path, "w", encoding="utf-8").write(src.replace(old, new))
EOF
# compile-check so a bad patch can never break every runner launch
if ! "$PY" -I -c 'import omnigent.harnesses.antigravity_native.bridge'; then
  echo "patched module failed to import — reverting" >&2
  cp "$(ls -t "$BACKUP_DIR"/bridge.py.* | head -1)" "$FILE"; exit 1
fi
echo "patched: $FILE (backup in $BACKUP_DIR)"
