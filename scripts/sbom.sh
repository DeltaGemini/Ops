#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Generates the CycloneDX SBOM of the dependencies shipped in Ops.
# Licences missing from lock files are looked up in the package registries.
set -euo pipefail
out="${1:-sbom.cdx.json}"
cd "$(dirname "$0")/.."
syft scan dir:. \
  --enrich python,golang,javascript \
  --exclude './.git' \
  --exclude './.github' \
  --exclude './**/node_modules' \
  --exclude './**/.venv' \
  --exclude './web/dist' \
  --exclude './hub/requirements-test.txt' \
  --exclude './hub/requirements-lint.txt' \
  -o "cyclonedx-json=${out}"
