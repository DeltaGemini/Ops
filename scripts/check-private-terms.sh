#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Blocks personal terms (hostnames, names, private addresses...) from entering
# this public repository.
#
# The list of terms is private and is never committed here. It is read from,
# in order:
#   1. $OPS_PRIVATE_TERMS       newline-separated patterns (used by CI secrets)
#   2. $OPS_PRIVATE_TERMS_FILE  path to a patterns file
#   3. .git/info/private-terms  per-clone file (not tracked by git)
# One case-insensitive extended regex per line; blank lines and lines starting
# with '#' are ignored. If no list is found the check is skipped with a
# warning, so contributors without a list are not blocked.
#
# Matches are reported by file and line number only, never by content, so the
# private terms do not end up in CI logs.
#
# Usage:
#   check-private-terms.sh files FILE...   check the given files
#   check-private-terms.sh message FILE    check a commit message file
#   check-private-terms.sh tree            check every tracked file
#   check-private-terms.sh log RANGE       check commit messages in RANGE
set -euo pipefail

mode="${1:-}"
shift || true

patterns="$(mktemp)"
trap 'rm -f "$patterns"' EXIT

load_terms() {
  local raw=""
  if [[ -n "${OPS_PRIVATE_TERMS:-}" ]]; then
    raw="$OPS_PRIVATE_TERMS"
  elif [[ -n "${OPS_PRIVATE_TERMS_FILE:-}" ]]; then
    raw="$(cat -- "$OPS_PRIVATE_TERMS_FILE")"
  else
    local local_file
    local_file="$(git rev-parse --git-path info/private-terms 2>/dev/null || true)"
    if [[ -n "$local_file" && -f "$local_file" ]]; then
      raw="$(cat -- "$local_file")"
    fi
  fi
  printf '%s\n' "$raw" | sed -e 's/\r$//' -e '/^[[:space:]]*#/d' -e '/^[[:space:]]*$/d' >"$patterns"
  if [[ ! -s "$patterns" ]]; then
    echo "private-terms: no private terms list found; check skipped." >&2
    exit 0
  fi
}

found=0

# check_file LABEL FILE
check_file() {
  local label="$1" file="$2" lines
  lines="$(grep -I -n -i -E -f "$patterns" -- "$file" 2>/dev/null | cut -d: -f1 | paste -sd, - || true)"
  if [[ -n "$lines" ]]; then
    echo "private-terms: $label: private term on line(s) $lines" >&2
    found=1
  fi
}

load_terms

case "$mode" in
  files)
    for f in "$@"; do
      [[ -f "$f" ]] && check_file "$f" "$f"
    done
    ;;
  message)
    msg="$(mktemp)"
    grep -v '^#' -- "$1" >"$msg" || true
    check_file "commit message" "$msg"
    rm -f "$msg"
    ;;
  tree)
    while IFS= read -r -d '' f; do
      [[ -f "$f" ]] && check_file "$f" "$f"
    done < <(git ls-files -z)
    ;;
  log)
    range="$1"
    msg="$(mktemp)"
    for c in $(git rev-list "$range"); do
      git log -1 --format='%an%n%ae%n%cn%n%ce%n%B' "$c" >"$msg"
      check_file "commit ${c:0:12} (message or author)" "$msg"
    done
    rm -f "$msg"
    ;;
  *)
    echo "usage: $0 {files FILE...|message FILE|tree|log RANGE}" >&2
    exit 2
    ;;
esac

if [[ "$found" -ne 0 ]]; then
  echo "private-terms: remove personal details; they belong in the private deployment repo." >&2
  exit 1
fi
