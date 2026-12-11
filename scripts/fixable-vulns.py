# SPDX-License-Identifier: AGPL-3.0-or-later
"""Summarise an OSV-Scanner JSON report and fail only on fixable findings.

Usage: python3 scripts/fixable-vulns.py REPORT.json [TITLE]

Container images always carry some known vulnerabilities that their
distribution hasn't fixed yet; those are listed but don't fail the check.
A finding with a fixed version upstream does: a rebuild or an update can
remove it. Writes a Markdown summary to $GITHUB_STEP_SUMMARY when set.
"""
from __future__ import annotations

import json
import os
import sys


def fixed_versions(vuln: dict, name: str) -> list[str]:
    out = []
    for aff in vuln.get("affected") or []:
        if (aff.get("package") or {}).get("name") not in (name, None):
            continue
        for rng in aff.get("ranges") or []:
            out += [e["fixed"] for e in rng.get("events") or [] if "fixed" in e]
    return sorted(set(out))


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    title = sys.argv[2] if len(sys.argv) > 2 else "Vulnerabilities"
    with open(sys.argv[1]) as f:
        report = json.load(f)
    fixable, unfixed = [], []
    for result in report.get("results") or []:
        for pkg in result.get("packages") or []:
            info = pkg.get("package") or {}
            name, version = info.get("name", "?"), info.get("version", "?")
            for vuln in pkg.get("vulnerabilities") or []:
                fixes = fixed_versions(vuln, name)
                row = (vuln.get("id", "?"), name, version, ", ".join(fixes) or "no fix yet")
                (fixable if fixes else unfixed).append(row)
    fixable, unfixed = sorted(set(fixable)), sorted(set(unfixed))
    lines = [f"## {title}", "",
             f"{len(fixable)} with a fix available, {len(unfixed)} without a fix yet.", ""]
    for heading, rows in (("Fix available (fails the check)", fixable), ("No fix yet", unfixed)):
        if rows:
            lines += [f"### {heading}", "", "| ID | Package | Installed | Fixed in |", "|---|---|---|---|"]
            lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
            lines.append("")
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(text + "\n")
    return 1 if fixable else 0


if __name__ == "__main__":
    sys.exit(main())
