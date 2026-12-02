#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check third-party licences in a CycloneDX SBOM and keep the notices file current.

Usage:
  licence_check.py SBOM.json [--policy licence-policy.toml]
                   [--write-notices FILE | --check-notices FILE]

Fails (exit 1) when a component's licence is denied by the policy, unknown, or
missing, or when --check-notices finds the generated section out of date.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ALLOWED, UNKNOWN, DENIED = "allowed", "unknown", "denied"
BEGIN = "<!-- BEGIN GENERATED DEPENDENCIES: do not edit, run scripts/licence_check.py -->"
END = "<!-- END GENERATED DEPENDENCIES -->"
COMPONENT_TYPES = {"library", "framework", "application", "container", "operating-system"}


@dataclass(frozen=True)
class Policy:
    allow: frozenset[str]
    deny: frozenset[str]
    overrides: dict[str, str]
    first_party: tuple[str, ...]

    @classmethod
    def load(cls, path: Path) -> "Policy":
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return cls(
            allow=frozenset(i.lower() for i in data.get("allow", {}).get("ids", [])),
            deny=frozenset(i.lower() for i in data.get("deny", {}).get("ids", [])),
            overrides={o["purl"]: o["licence"] for o in data.get("override", [])},
            first_party=tuple(data.get("first_party", {}).get("purl_prefixes", [])),
        )

    def classify_id(self, licence_id: str) -> str:
        key = licence_id.lower()
        if key in self.deny:
            return DENIED
        if key in self.allow:
            return ALLOWED
        return UNKNOWN


_TOKEN = re.compile(r"\s*(\(|\)|[^\s()]+)")


def _tokenize(expr: str) -> list[str]:
    tokens = _TOKEN.findall(expr)
    if "".join(tokens) != re.sub(r"\s+", "", expr):
        raise ValueError(f"cannot parse licence expression: {expr!r}")
    return tokens


def evaluate(expr: str, policy: Policy) -> str:
    """Evaluate an SPDX licence expression against the policy.

    OR passes if any branch is allowed; AND passes only if every part is
    allowed. A WITH exception only adds permissions, so the base licence decides.
    """
    tokens = _tokenize(expr)
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def take() -> str:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError(f"unexpected end of licence expression: {expr!r}")
        tok = tokens[pos]
        pos += 1
        return tok

    def atom() -> str:
        tok = take()
        if tok == "(":
            result = or_expr()
            if take() != ")":
                raise ValueError(f"unbalanced parentheses: {expr!r}")
            return result
        if tok.upper() in {"AND", "OR", "WITH", ")"}:
            raise ValueError(f"unexpected {tok!r} in licence expression: {expr!r}")
        return policy.classify_id(tok)

    def with_expr() -> str:
        result = atom()
        if (peek() or "").upper() == "WITH":
            take()
            take()  # exception id
        return result

    def and_expr() -> str:
        results = [with_expr()]
        while (peek() or "").upper() == "AND":
            take()
            results.append(with_expr())
        if DENIED in results:
            return DENIED
        if UNKNOWN in results:
            return UNKNOWN
        return ALLOWED

    def or_expr() -> str:
        results = [and_expr()]
        while (peek() or "").upper() == "OR":
            take()
            results.append(and_expr())
        if ALLOWED in results:
            return ALLOWED
        if UNKNOWN in results:
            return UNKNOWN
        return DENIED

    result = or_expr()
    if pos != len(tokens):
        raise ValueError(f"trailing tokens in licence expression: {expr!r}")
    return result


@dataclass(frozen=True)
class Component:
    name: str
    version: str
    purl: str
    licence: str  # SPDX expression, or "" when missing


def _licence_of(raw: dict) -> str:
    parts: list[str] = []
    for entry in raw.get("licenses", []) or []:
        if "expression" in entry:
            parts.append(entry["expression"])
        elif "license" in entry:
            lic = entry["license"]
            if lic.get("id"):
                parts.append(lic["id"])
            elif lic.get("name"):
                # Not an SPDX id: keep it readable but make sure it stays unknown.
                parts.append("LicenseRef-" + re.sub(r"[^A-Za-z0-9.-]+", "-", lic["name"]))
    if len(parts) > 1:
        # Several licences on one component usually means a choice is not
        # recorded; require all of them to be acceptable.
        return " AND ".join(f"({p})" for p in parts)
    return parts[0] if parts else ""


def load_components(sbom_path: Path, policy: Policy) -> list[Component]:
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    seen: dict[str, Component] = {}
    for raw in sbom.get("components", []) or []:
        if raw.get("type") not in COMPONENT_TYPES:
            continue
        purl = raw.get("purl", "")
        if policy.first_party and purl.startswith(policy.first_party):
            continue
        licence = policy.overrides.get(purl) or _licence_of(raw)
        comp = Component(raw.get("name", "?"), raw.get("version", ""), purl, licence)
        seen[purl or f"{comp.name}@{comp.version}"] = comp
    return sorted(seen.values(), key=lambda c: (c.name.lower(), c.version))


def check(components: list[Component], policy: Policy) -> list[str]:
    problems = []
    for comp in components:
        label = f"{comp.name} {comp.version} ({comp.purl or 'no purl'})"
        if not comp.licence:
            problems.append(f"{label}: no licence found")
            continue
        try:
            status = evaluate(comp.licence, policy)
        except ValueError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if status != ALLOWED:
            problems.append(f"{label}: licence {comp.licence!r} is {status}")
    return problems


def render_table(components: list[Component]) -> str:
    if not components:
        return "_No third-party dependencies yet._"
    rows = ["| Package | Version | Licence | Package URL |", "|---|---|---|---|"]
    for c in components:
        cells = [c.name, c.version, c.licence or "unknown", c.purl]
        rows.append("| " + " | ".join(x.replace("|", "\\|") for x in cells) + " |")
    return "\n".join(rows)


def update_notices(text: str, table: str) -> str:
    start, end = text.find(BEGIN), text.find(END)
    if start == -1 or end == -1 or end < start:
        raise ValueError("notices file is missing the generated-section markers")
    return text[: start + len(BEGIN)] + "\n" + table + "\n" + text[end:]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sbom", type=Path)
    parser.add_argument("--policy", type=Path, default=Path("licence-policy.toml"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--write-notices", type=Path, metavar="FILE")
    group.add_argument("--check-notices", type=Path, metavar="FILE")
    args = parser.parse_args(argv)

    policy = Policy.load(args.policy)
    components = load_components(args.sbom, policy)
    problems = check(components, policy)
    for p in problems:
        print(f"licence-check: {p}", file=sys.stderr)

    notices_path = args.write_notices or args.check_notices
    if notices_path:
        current = notices_path.read_text(encoding="utf-8")
        wanted = update_notices(current, render_table(components))
        if args.write_notices:
            notices_path.write_text(wanted, encoding="utf-8")
        elif wanted != current:
            print(
                f"licence-check: {notices_path} is out of date; run "
                f"scripts/licence_check.py SBOM --write-notices {notices_path}",
                file=sys.stderr,
            )
            problems.append("notices out of date")

    print(f"licence-check: {len(components)} component(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
