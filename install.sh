#!/bin/bash
# Install into ${SWARM_HOME:-$HOME/agent-skills}.
#
#   install.sh          every file under skills/, at the same path, refreshed on each run, plus the
#                       coordinator's protocol skill; links the two skills into ~/.claude/skills
#   install.sh --check  list differing, missing and host-only files; exit 1 if any differ or are missing
#
# Starter data files are yours once installed: they are copied only when absent.
set -eu

HERE="$(cd -- "$(dirname -- "$0")" && pwd)"
DEST="${SWARM_HOME:-$HOME/agent-skills}"
PROTOCOL=coordinator/skills/swarm-protocol/SKILL.md
case "$DEST" in
  /*) ;;
  *) echo "install.sh: SWARM_HOME must be an absolute path (got '$DEST')" >&2; exit 2 ;;
esac
case "$#:${1-}" in
  0:) check=0 ;;
  1:--check) check=1 ;;
  *) echo "usage: install.sh [--check]" >&2; exit 2 ;;
esac

# source_of REL: where the installed file REL comes from in this checkout.
source_of() {
  case "$1" in
    "$PROTOCOL") printf '%s\n' "$HERE/$1" ;;
    coordinator/*) ;;  # nothing else from there is installed
    *) printf '%s\n' "$HERE/skills/$1" ;;
  esac
}
starter() {
  case "$1" in
    _shared/model-registry.json|_shared/model-latch.json|_shared/pane-lifecycle.json|_governance/authority.json) return 0 ;;
    *) return 1 ;;
  esac
}
files() { find -H "$@" -type f ! -name .DS_Store ! -path '*/__pycache__/*'; }

differences=0 changed=0
while IFS= read -r src; do
  rel="${src#"$HERE/"}"; rel="${rel#skills/}"; dst="$DEST/$rel"
  mode=644; [ ! -x "$src" ] || mode=755
  if [ -f "$dst" ]; then
    if starter "$rel"; then continue; fi
    if cmp -s "$src" "$dst" && { [ "$mode" = 644 ] || [ -x "$dst" ]; }; then continue; fi
    word=differs
  else
    word=missing
  fi
  if [ "$check" = 1 ]; then
    echo "  $word  $dst"; differences=$((differences + 1))
  else
    mkdir -p "$(dirname "$dst")"
    cp "$src" "$dst.new.$$"; chmod "$mode" "$dst.new.$$"; mv -f "$dst.new.$$" "$dst"
    echo "  installed  $dst"; changed=$((changed + 1))
  fi
done < <(files "$HERE/skills"; printf '%s\n' "$HERE/$PROTOCOL")

if [ "$check" = 1 ]; then
  for top in "$HERE"/skills/* "$HERE/coordinator"; do
    [ -d "$DEST/${top##*/}" ] || continue
    while IFS= read -r dst; do
      [ -f "$(source_of "${dst#"$DEST/"}")" ] || echo "  host-only  $dst"
    done < <(files "$DEST/${top##*/}")
  done
  echo "$differences differing or missing in $DEST"
  [ "$differences" = 0 ]
  exit
fi

# The two Claude Code skills. Something that is not our own link is left alone.
if [ -d "$HOME/.claude" ]; then
  mkdir -p "$HOME/.claude/skills"
  for name in swarm-loop long-task-swarm; do
    link="$HOME/.claude/skills/$name"
    if [ -L "$link" ] && [ "$(readlink "$link")" = "$DEST/$name" ]; then
      echo "  linked already  $link"
    elif [ -e "$link" ] || [ -L "$link" ]; then
      echo "  left alone  $link (exists and is not a link to $DEST/$name)"
    else
      ln -s "$DEST/$name" "$link"; echo "  linked  $link -> $DEST/$name"
    fi
  done
else
  echo "  not linked: no $HOME/.claude folder. Start Claude Code once, then run install.sh again."
fi

echo "Done: $changed files installed or updated in $DEST."
if [ "$DEST" != "$HOME/agent-skills" ]; then
  echo "Not the default location: export SWARM_SHARED_ROOT=\"$DEST/_shared\" before starting the coordinator."
fi
