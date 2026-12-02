# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for scripts/licence_check.py. Run: python3 -m unittest discover -s scripts/tests"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import licence_check as lc  # noqa: E402

POLICY = lc.Policy(
    allow=frozenset({"mit", "apache-2.0", "gpl-3.0-or-later"}),
    deny=frozenset({"gpl-2.0-only", "sspl-1.0"}),
    overrides={"pkg:pypi/nolicence@1.0": "MIT"},
    first_party=("pkg:golang/example.invalid/ops",),
)


class EvaluateTests(unittest.TestCase):
    def test_single_ids(self):
        self.assertEqual(lc.evaluate("MIT", POLICY), lc.ALLOWED)
        self.assertEqual(lc.evaluate("mit", POLICY), lc.ALLOWED)
        self.assertEqual(lc.evaluate("GPL-2.0-only", POLICY), lc.DENIED)
        self.assertEqual(lc.evaluate("WTFPL", POLICY), lc.UNKNOWN)

    def test_or_takes_best_branch(self):
        self.assertEqual(lc.evaluate("GPL-2.0-only OR MIT", POLICY), lc.ALLOWED)
        self.assertEqual(lc.evaluate("GPL-2.0-only OR WTFPL", POLICY), lc.UNKNOWN)
        self.assertEqual(lc.evaluate("GPL-2.0-only OR SSPL-1.0", POLICY), lc.DENIED)

    def test_and_needs_all(self):
        self.assertEqual(lc.evaluate("MIT AND Apache-2.0", POLICY), lc.ALLOWED)
        self.assertEqual(lc.evaluate("MIT AND WTFPL", POLICY), lc.UNKNOWN)
        self.assertEqual(lc.evaluate("MIT AND SSPL-1.0", POLICY), lc.DENIED)

    def test_precedence_and_parentheses(self):
        # AND binds tighter than OR.
        self.assertEqual(lc.evaluate("SSPL-1.0 AND MIT OR Apache-2.0", POLICY), lc.ALLOWED)
        self.assertEqual(lc.evaluate("SSPL-1.0 AND (MIT OR Apache-2.0)", POLICY), lc.DENIED)

    def test_with_exception_uses_base(self):
        self.assertEqual(lc.evaluate("Apache-2.0 WITH LLVM-exception", POLICY), lc.ALLOWED)
        self.assertEqual(lc.evaluate("GPL-2.0-only WITH Classpath-exception-2.0", POLICY), lc.DENIED)

    def test_malformed(self):
        for bad in ["(MIT", "MIT)", "MIT OR", "AND MIT", "MIT MIT"]:
            with self.assertRaises(ValueError, msg=bad):
                lc.evaluate(bad, POLICY)


class SbomTests(unittest.TestCase):
    def _write_sbom(self, components):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump({"bomFormat": "CycloneDX", "components": components}, tmp)
        tmp.close()
        self.addCleanup(Path(tmp.name).unlink)
        return Path(tmp.name)

    def test_load_and_check(self):
        sbom = self._write_sbom([
            {"type": "library", "name": "ok", "version": "1", "purl": "pkg:npm/ok@1",
             "licenses": [{"license": {"id": "MIT"}}]},
            {"type": "library", "name": "dual", "version": "2", "purl": "pkg:npm/dual@2",
             "licenses": [{"expression": "MIT OR GPL-2.0-only"}]},
            {"type": "library", "name": "bad", "version": "3", "purl": "pkg:npm/bad@3",
             "licenses": [{"license": {"id": "SSPL-1.0"}}]},
            {"type": "library", "name": "named", "version": "4", "purl": "pkg:npm/named@4",
             "licenses": [{"license": {"name": "Some Custom Licence"}}]},
            {"type": "library", "name": "none", "version": "5", "purl": "pkg:npm/none@5"},
            {"type": "library", "name": "nolicence", "version": "1.0",
             "purl": "pkg:pypi/nolicence@1.0"},
            {"type": "library", "name": "ours", "version": "0",
             "purl": "pkg:golang/example.invalid/ops/agent@0"},
            {"type": "file", "name": "README.md"},
        ])
        comps = lc.load_components(sbom, POLICY)
        self.assertEqual([c.name for c in comps], ["bad", "dual", "named", "nolicence", "none", "ok"])
        problems = lc.check(comps, POLICY)
        self.assertEqual(len(problems), 3)
        self.assertTrue(any(p.startswith("bad ") for p in problems))
        self.assertTrue(any(p.startswith("named ") for p in problems))
        self.assertTrue(any(p.startswith("none ") for p in problems))

    def test_notices_section(self):
        text = f"# Notices\n\n{lc.BEGIN}\nold\n{lc.END}\n\nManual part.\n"
        table = lc.render_table([lc.Component("a|b", "1", "pkg:npm/a@1", "MIT")])
        updated = lc.update_notices(text, table)
        self.assertIn("a\\|b", updated)
        self.assertNotIn("old", updated)
        self.assertTrue(updated.endswith("Manual part.\n"))
        self.assertEqual(lc.update_notices(updated, table), updated)
        with self.assertRaises(ValueError):
            lc.update_notices("no markers", table)


if __name__ == "__main__":
    unittest.main()
