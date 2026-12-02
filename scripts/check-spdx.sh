#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Every source file must carry the project's SPDX licence header near the top.
set -euo pipefail
cd "$(dirname "$0")/.."
header="SPDX-License-Identifier: AGPL-3.0-or-later"
missing=0
while IFS= read -r -d '' f; do
  case "$f" in
    *.py|*.go|*.ts|*.tsx|*.css|*.sh|*.html|*Dockerfile|*.toml) ;;
    *) continue ;;
  esac
  [[ "$f" == licence-policy.toml ]] && continue
  if ! head -n 5 -- "$f" | grep -q "$header"; then
    echo "missing SPDX header: $f" >&2
    missing=1
  fi
done < <(git ls-files -z)
if [[ "$missing" -ne 0 ]]; then
  echo "Add '$header' in the file's comment syntax within its first 5 lines." >&2
  exit 1
fi
echo "spdx: all source files have the licence header"
