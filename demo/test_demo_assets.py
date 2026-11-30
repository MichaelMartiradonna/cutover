"""Verification tests for demo/ (Cutover Click-and-Try Sandbox)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEMO_DIR.parent
sys.path.insert(0, str(DEMO_DIR))
import build_demo_assets as builder


class DemoSandboxTests(unittest.TestCase):
    def test_assets_match_repo_source_verbatim(self):
        self.assertEqual(builder.main(["--check"]), 0)

    def test_precomputed_covers_all_16_rule_combinations_for_both_datasets(self):
        data = json.loads((DEMO_DIR / "assets" / "precomputed.json").read_text(encoding="utf-8"))
        self.assertEqual(set(data["datasets"].keys()), {"messy", "reviewed"})
        self.assertEqual(len(data["runs"]["messy"]), 16)
        self.assertEqual(len(data["runs"]["reviewed"]), 16)

        # Default all-rules-on parity
        messy_all = data["runs"]["messy"]["R1_D1_E1_U1"]
        reviewed_all = data["runs"]["reviewed"]["R1_D1_E1_U1"]
        self.assertEqual(messy_all["exit_code"], 1)
        self.assertEqual(messy_all["reject_count"], 12)
        self.assertIsNone(messy_all["sha256_emitted"])

        self.assertEqual(reviewed_all["exit_code"], 0)
        self.assertEqual(reviewed_all["reject_count"], 0)
        self.assertIsNotNone(reviewed_all["sha256_emitted"])
        self.assertEqual(
            data["datasets"]["reviewed"]["status_counts"],
            {"active": 109, "notice": 44, "vacant": 47},
        )

    def test_html_has_no_upload_inputs_and_uses_appfolio_style_wording(self):
        html = (DEMO_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('type="file"', html.lower())
        self.assertIn("AppFolio-style", html)
        self.assertIn("Pyodide", html)
        self.assertIn("assets/validate.py", html)


if __name__ == "__main__":
    unittest.main()
