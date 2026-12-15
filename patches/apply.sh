#!/usr/bin/env bash
# apply.sh [--check|--apply|--revert] [SITE_PACKAGES_DIR]
#
# Applies, checks, or reverts the five Omnigent 0.18.0 patches in order
# against an installed Omnigent 0.18.0 site-packages directory.
#
# Exit codes:
#   0  --apply/--revert succeeded (or already in desired state); --check: PATCHED
#   1  --check: STOCK (clean unpatched 0.18.0, ready to apply)
#   2  usage error, missing/extra/bad patch files, or unsupported Omnigent version
#   3  foreign / unrecognized / partially patched state, or hash mismatch
set -euo pipefail

EXPECTED_VERSION="0.18.0"
SCRIPT_DIR="$(unset CDPATH; cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCH_DIR="${OMNIGENT_PATCH_DIR:-$SCRIPT_DIR}"
EXPECTED_PATCHES=(
  "0001-managed-context-reset.patch"
  "0002-session-id-in-tool-shells.patch"
  "0003-claude-startup-and-telemetry.patch"
  "0004-antigravity-draft-detection.patch"
  "0005-antigravity-idle-readers.patch"
)

usage() {
  cat <<'EOF'
Usage: apply.sh [--check|--apply|--revert] [SITE_PACKAGES_DIR]

Modes:
  --apply   Apply all five patches to stock 0.18.0 (default; idempotent)
  --check   Verify version and files (exit 0=patched, 1=stock, 2=error/version, 3=foreign/mixed)
  --revert  Revert patched 0.18.0 back to stock 0.18.0 (idempotent)
  --help    Show this help

Default SITE_PACKAGES_DIR:
  $OMNIGENT_SITE_PACKAGES if set, otherwise the uv tool install for omnigent
  ($HOME/.local/share/uv/tools/omnigent/lib/python3.12/site-packages).
EOF
}

die() { local code="$1"; shift; echo "$*" >&2; exit "$code"; }

resolve_default_target() {
  if [[ -n "${OMNIGENT_SITE_PACKAGES:-}" ]]; then
    printf '%s\n' "$OMNIGENT_SITE_PACKAGES"; return
  fi
  local default_dir="$HOME/.local/share/uv/tools/omnigent/lib/python3.12/site-packages"
  if [[ -d "$default_dir/omnigent" ]]; then
    printf '%s\n' "$default_dir"; return
  fi
  local uv_py="$HOME/.local/share/uv/tools/omnigent/bin/python" discovered=""
  if [[ -x "$uv_py" ]]; then
    discovered=$("$uv_py" -I -c 'import pathlib, omnigent; print(pathlib.Path(omnigent.__file__).resolve().parent.parent)' 2>/dev/null) || true
    [[ -n "$discovered" ]] && { printf '%s\n' "$discovered"; return; }
  fi
  printf '%s\n' "$default_dir"
}

sha256_or_absent() {
  if [[ ! -f "$1" ]]; then
    printf 'ABSENT\n'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    LC_ALL=C shasum -a 256 "$1" | awk '{print $1}'
  fi
}

MODE="--apply"
TARGET=""
MODE_SET=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check|--apply|--revert)
      [[ "$MODE_SET" -eq 0 ]] || { usage >&2; die 2 "error: multiple modes specified"; }
      MODE="$1"
      MODE_SET=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      usage >&2
      die 2 "error: unknown option: $1"
      ;;
    *)
      [[ -z "$TARGET" ]] || { usage >&2; die 2 "error: unexpected extra argument: $1"; }
      TARGET="$1"
      shift
      ;;
  esac
done

[[ -n "$TARGET" ]] || TARGET="$(resolve_default_target)"
[[ -d "$PATCH_DIR" ]] || die 2 "error: patch directory not found: $PATCH_DIR"
command -v patch >/dev/null 2>&1 || die 2 "error: required command 'patch' not found in PATH"
[[ -d "$TARGET/omnigent" ]] || die 2 "error: omnigent package directory not found under: $TARGET"

# 1. Verify exact set of expected patch files (no missing, renamed, or extra .patch)
PATCH_FILES=()
for name in "${EXPECTED_PATCHES[@]}"; do
  [[ -s "$PATCH_DIR/$name" ]] || die 2 "error: required patch file not found or empty: $PATCH_DIR/$name"
  PATCH_FILES+=("$PATCH_DIR/$name")
done
shopt -s nullglob
FOUND_PATCHES=("$PATCH_DIR"/*.patch)
shopt -u nullglob
if [[ "${#FOUND_PATCHES[@]}" -ne "${#EXPECTED_PATCHES[@]}" ]]; then
  die 2 "error: unexpected extra .patch file(s) in $PATCH_DIR (expected ${#EXPECTED_PATCHES[@]}, found ${#FOUND_PATCHES[@]})"
fi

# 2. Version check (refuse anything other than 0.18.0)
VERSION_PY="$TARGET/omnigent/version.py"
[[ -f "$VERSION_PY" ]] || die 2 "error: cannot determine Omnigent version (missing $VERSION_PY)"
FOUND_VERSION="$(awk -F'"' '/^VERSION[[:space:]]*=[[:space:]]*"/ {print $2; exit}' "$VERSION_PY")"
if [[ -z "$FOUND_VERSION" ]]; then
  FOUND_VERSION="$(awk -F"'" "/^VERSION[[:space:]]*=[[:space:]]*'/ {print \$2; exit}" "$VERSION_PY")"
fi
if [[ "$FOUND_VERSION" != "$EXPECTED_VERSION" ]]; then
  die 2 "error: unsupported Omnigent version '${FOUND_VERSION:-unknown}' in $TARGET (expected $EXPECTED_VERSION)"
fi

shopt -s nullglob
DIST_INFOS=("$TARGET"/omnigent-*.dist-info/METADATA)
shopt -u nullglob
if [[ "${#DIST_INFOS[@]}" -gt 0 ]]; then
  for meta in "${DIST_INFOS[@]}"; do
    meta_ver="$(awk '/^Version:[[:space:]]*/ {sub(/^Version:[[:space:]]*/, ""); print; exit}' "$meta")"
    if [[ "$meta_ver" != "$EXPECTED_VERSION" ]]; then
      die 2 "error: dist-info version mismatch in $meta: '$meta_ver' (expected $EXPECTED_VERSION)"
    fi
  done
fi

# 3. Parse manifests across all five patches; verify hash chain and diff coverage
MANIFEST_DATA="$(awk '
  function fail(msg) { print "error: " msg > "/dev/stderr"; bad = 1; exit 2 }
  function end_patch() { if (p >= 0 && entries == 0) fail("no # FILE manifest entries in " cur_name) }
  BEGIN { p = -1; n_m = 0; bad = 0 }
  FNR == 1 {
    end_patch(); p++
    cur_name = FILENAME; sub(/^.*\//, "", cur_name)
    in_diff = 0; entries = 0; prev = ""
  }
  !in_diff && (/^--- a\// || /^--- \/dev\/null/) { in_diff = 1 }
  !in_diff && /^# FILE / {
    if (NF != 5) fail("malformed manifest line in " cur_name ": " $0)
    rel = $3; bef = $4; aft = $5
    if ((p SUBSEP rel) in in_p) fail("duplicate manifest entry for " rel " in " cur_name)
    in_p[p SUBSEP rel] = 1; entries++
    print "P", p, rel, bef, aft
    if (rel in m_after) {
      if (m_after[rel] != bef) fail("manifest chain mismatch for " rel " in " cur_name)
      m_after[rel] = aft
    } else {
      m_order[n_m++] = rel; m_before[rel] = bef; m_after[rel] = aft
    }
  }
  in_diff && (prev ~ /^--- a\// || prev ~ /^--- \/dev\/null/) {
    diff_rel = ""
    if (/^\+\+\+ b\//) { diff_rel = substr($0, 7); sub(/\t.*$/, "", diff_rel) }
    else if (/^\+\+\+ \/dev\/null/ && prev ~ /^--- a\//) { diff_rel = substr(prev, 7); sub(/\t.*$/, "", diff_rel) }
    if (diff_rel != "" && !((p SUBSEP diff_rel) in in_p)) fail("unmanifested diff file " diff_rel " in " cur_name)
  }
  { prev = $0 }
  END {
    if (bad) exit 2
    end_patch()
    for (i = 0; i < n_m; i++) { rel = m_order[i]; print "M", rel, m_before[rel], m_after[rel] }
  }
' "${PATCH_FILES[@]}")" || exit 2

P_IDX=()
P_FILE=()
P_BEFORE=()
P_AFTER=()
M_FILES=()
M_STOCK=()
M_PATCHED=()
while read -r kind a b c d; do
  if [[ "$kind" == "P" ]]; then
    P_IDX+=("$a"); P_FILE+=("$b"); P_BEFORE+=("$c"); P_AFTER+=("$d")
  elif [[ "$kind" == "M" ]]; then
    M_FILES+=("$a"); M_STOCK+=("$b"); M_PATCHED+=("$c")
  fi
done <<< "$MANIFEST_DATA"
COUNT="${#M_FILES[@]}"
[[ "$COUNT" -gt 0 ]] || die 2 "error: empty patch manifest"

# 4. Classify all target files before doing any work
N_STOCK=0
N_PATCHED=0
N_FOREIGN=0
FOREIGN_LINES=()
MIXED_LINES=()
for ((i = 0; i < COUNT; i++)); do
  rel="${M_FILES[$i]}"
  stock_sha="${M_STOCK[$i]}"
  patched_sha="${M_PATCHED[$i]}"
  actual="$(sha256_or_absent "$TARGET/$rel")"
  if [[ "$actual" == "$patched_sha" ]]; then
    N_PATCHED=$((N_PATCHED + 1))
    MIXED_LINES+=("  PATCHED  $rel")
  elif [[ "$actual" == "$stock_sha" ]]; then
    N_STOCK=$((N_STOCK + 1))
    MIXED_LINES+=("  STOCK    $rel")
  else
    N_FOREIGN=$((N_FOREIGN + 1))
    FOREIGN_LINES+=("  FOREIGN  $rel (actual=$actual stock=$stock_sha patched=$patched_sha)")
    MIXED_LINES+=("  FOREIGN  $rel (actual=$actual)")
  fi
done

if [[ "$N_FOREIGN" -gt 0 ]]; then
  echo "FOREIGN: target contains unrecognized file(s) in $TARGET:" >&2
  printf '%s\n' "${FOREIGN_LINES[@]}" >&2
  exit 3
fi
if [[ "$N_STOCK" -gt 0 && "$N_PATCHED" -gt 0 ]]; then
  echo "FOREIGN: target is in a mixed/partially patched state ($N_PATCHED patched, $N_STOCK stock) in $TARGET:" >&2
  printf '%s\n' "${MIXED_LINES[@]}" >&2
  exit 3
fi
if [[ "$N_PATCHED" -eq "$COUNT" ]]; then
  STATE="PATCHED"
elif [[ "$N_STOCK" -eq "$COUNT" ]]; then
  STATE="STOCK"
else
  die 3 "error: unexpected classification state"
fi

# Temp staging helper (always cleaned up)
STAGING=""
cleanup() {
  local rel
  for rel in "${M_FILES[@]}"; do rm -f "$TARGET/$rel.omnigent-patch-tmp.$$"; done
  [[ -n "$STAGING" && -d "$STAGING" ]] && rm -rf "$STAGING"
}
trap cleanup EXIT

stage_from_target() {
  STAGING="$(mktemp -d "${TMPDIR:-/tmp}/omnigent-patch.XXXXXX")"
  local i rel
  for ((i = 0; i < COUNT; i++)); do
    rel="${M_FILES[$i]}"
    if [[ -f "$TARGET/$rel" ]]; then
      mkdir -p "$STAGING/$(dirname "$rel")"
      cp -p "$TARGET/$rel" "$STAGING/$rel"
    fi
  done
}

verify_dir_matches() {
  local dir="$1" want="$2" i rel expected actual
  for ((i = 0; i < COUNT; i++)); do
    rel="${M_FILES[$i]}"
    expected="${M_PATCHED[$i]}"
    [[ "$want" == "STOCK" ]] && expected="${M_STOCK[$i]}"
    actual="$(sha256_or_absent "$dir/$rel")"
    if [[ "$actual" != "$expected" ]]; then
      die 3 "error: hash verification failed for $rel (want $want=$expected, got $actual)"
    fi
  done
}

verify_patch_step() {
  local dir="$1" pidx="$2" side="$3" k rel expected actual
  for ((k = 0; k < ${#P_FILE[@]}; k++)); do
    [[ "${P_IDX[$k]}" -eq "$pidx" ]] || continue
    rel="${P_FILE[$k]}"
    expected="${P_BEFORE[$k]}"
    [[ "$side" == "AFTER" ]] && expected="${P_AFTER[$k]}"
    actual="$(sha256_or_absent "$dir/$rel")"
    if [[ "$actual" != "$expected" ]]; then
      die 3 "error: hash verification failed for $rel in ${EXPECTED_PATCHES[$pidx]} (want $side=$expected, got $actual)"
    fi
  done
}

run_patch_apply() {
  local dir="$1" p
  for ((p = 0; p < ${#PATCH_FILES[@]}; p++)); do
    patch -p1 -N -f -s -d "$dir" < "${PATCH_FILES[$p]}" \
      || die 2 "error: patch application failed: ${EXPECTED_PATCHES[$p]}"
    verify_patch_step "$dir" "$p" "AFTER"
  done
  verify_dir_matches "$dir" "PATCHED"
}

run_patch_revert() {
  local dir="$1" p k
  for ((p = ${#PATCH_FILES[@]} - 1; p >= 0; p--)); do
    patch -p1 -R -E -f -s -d "$dir" < "${PATCH_FILES[$p]}" \
      || die 2 "error: patch revert failed: ${EXPECTED_PATCHES[$p]}"
    for ((k = 0; k < ${#P_FILE[@]}; k++)); do
      if [[ "${P_IDX[$k]}" -eq "$p" && "${P_BEFORE[$k]}" == "ABSENT" && -f "$dir/${P_FILE[$k]}" && ! -s "$dir/${P_FILE[$k]}" ]]; then
        rm -f "$dir/${P_FILE[$k]}"
      fi
    done
    verify_patch_step "$dir" "$p" "BEFORE"
  done
  verify_dir_matches "$dir" "STOCK"
}

commit_staging_to_target() {
  local mode="$1" i rel dst tmp_dst
  for ((i = 0; i < COUNT; i++)); do
    rel="${M_FILES[$i]}"
    dst="$TARGET/$rel"
    if [[ "$mode" == "STOCK" && "${M_STOCK[$i]}" == "ABSENT" ]]; then
      rm -f "$dst"
    else
      mkdir -p "$(dirname "$dst")"
      tmp_dst="${dst}.omnigent-patch-tmp.$$"
      cp -p "$STAGING/$rel" "$tmp_dst" || die 3 "error: cannot write $tmp_dst; no file was changed"
    fi
  done
  for ((i = 0; i < COUNT; i++)); do
    dst="$TARGET/${M_FILES[$i]}"
    if [[ "$mode" == "STOCK" && "${M_STOCK[$i]}" == "ABSENT" ]]; then
      rm -f "$dst"
    else
      mv -f "$dst.omnigent-patch-tmp.$$" "$dst"
    fi
  done
}

case "$MODE" in
  --check)
    stage_from_target
    if [[ "$STATE" == "PATCHED" ]]; then
      run_patch_revert "$STAGING"
      run_patch_apply "$STAGING"
      echo "PATCHED: Omnigent $EXPECTED_VERSION ($COUNT/$COUNT files match patches byte-for-byte) in $TARGET"
      exit 0
    else
      run_patch_apply "$STAGING"
      echo "STOCK: Omnigent $EXPECTED_VERSION ($COUNT/$COUNT files unpatched; patches verified applicable) in $TARGET"
      exit 1
    fi
    ;;
  --apply)
    stage_from_target
    if [[ "$STATE" == "PATCHED" ]]; then
      run_patch_revert "$STAGING"
      run_patch_apply "$STAGING"
      echo "ALREADY PATCHED: Omnigent $EXPECTED_VERSION ($COUNT/$COUNT files) in $TARGET"
      exit 0
    fi
    run_patch_apply "$STAGING"
    commit_staging_to_target "PATCHED"
    verify_dir_matches "$TARGET" "PATCHED"
    echo "APPLIED: Omnigent $EXPECTED_VERSION patches ($COUNT/$COUNT files verified) in $TARGET"
    exit 0
    ;;
  --revert)
    stage_from_target
    if [[ "$STATE" == "STOCK" ]]; then
      run_patch_apply "$STAGING"
      run_patch_revert "$STAGING"
      echo "ALREADY STOCK: Omnigent $EXPECTED_VERSION ($COUNT/$COUNT files) in $TARGET"
      exit 0
    fi
    run_patch_revert "$STAGING"
    commit_staging_to_target "STOCK"
    verify_dir_matches "$TARGET" "STOCK"
    echo "REVERTED: Omnigent $EXPECTED_VERSION back to stock ($COUNT/$COUNT files verified) in $TARGET"
    exit 0
    ;;
esac
