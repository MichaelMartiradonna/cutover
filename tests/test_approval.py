"""The approval gate: a drafted rules or mapping file runs only after a person approves that exact content."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

import yaml

import approval
import map as cutover_map
import reconcile
import validate
from ai import approve


ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 10, 18)

DRAFT_RULES = """# DRAFT rules (test input)
approval:
  drafted_by: test-model (Ollama, local)
  drafted_on: '2026-10-18'
  approved: false
  approved_by: ''
  approved_on: ''
  content_sha256: ''
header: [unit, name, move_in_date, status]
required: [unit, name]
dates:
- {field: move_in_date, max: today}
enums:
- field: status
  allowed: [active, notice, vacant]
unique:
- [unit, name]
encoding: utf-8-no-bom
"""

DRAFT_MAPPING = """# DRAFT mapping (test input)
approval:
  drafted_by: test-model (Ollama, local)
  drafted_on: '2026-10-18'
  approved: false
  approved_by: ''
  approved_on: ''
  content_sha256: ''
source_header: [unit, name, move_in_date, status]
target_header: [Tenant Name, Unit Number, Lease Status, Move In, Source System]
columns:
- {from: name, to: Tenant Name}
- {from: unit, to: Unit Number}
- {from: status, to: Lease Status}
- {from: move_in_date, to: Move In}
constants:
- {to: Source System, value: appfolio-export}
"""

GOOD = b"unit,name,move_in_date,status\n101,Avery Example,2020-01-15,active\n102,Jordan Sample,2019-03-02,notice\n"


class ApprovalGateTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.base = Path(self._temporary.name)
        self.rules = self.base / "draft.rules.yaml"
        self.mapping = self.base / "draft.mapping.yaml"
        self.rules.write_text(DRAFT_RULES, encoding="utf-8")
        self.mapping.write_text(DRAFT_MAPPING, encoding="utf-8")
        self.source = self.base / "source.csv"
        self.source.write_bytes(GOOD)

    def tearDown(self):
        self._temporary.cleanup()

    def _validate(self, out: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with patch.object(validate, "date", wraps=date) as local_date, redirect_stderr(stderr):
            local_date.today.return_value = TODAY
            code = validate.main([str(self.source), "--rules", str(self.rules), "--out", str(self.base / out)])
        return code, stderr.getvalue()

    def _approve(self, path: Path, by: str = "Avery Reviewer") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = approve.main([str(path), "--by", by])
        return code, stdout.getvalue(), stderr.getvalue()

    def _edit(self, path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_unapproved_draft_is_refused_before_any_output(self):
        code, stderr = self._validate("run")
        self.assertEqual(code, 2)
        self.assertIn("drafted by test-model (Ollama, local) and no person has approved it", stderr)
        self.assertIn("python -m ai.approve", stderr)
        self.assertFalse((self.base / "run").exists())

    def test_approved_draft_runs(self):
        code, stdout, _ = self._approve(self.rules)
        self.assertEqual(code, 0)
        self.assertIn("Approved rules file draft.rules.yaml by Avery Reviewer", stdout)
        self.assertEqual(self._validate("run"), (0, ""))
        # The approved rules behave exactly like the hand-written tenant rules.
        self.assertEqual(validate.load_rules(self.rules), validate.load_rules(ROOT / "rules" / "tenants.yaml"))

    def test_approval_records_who_when_and_what(self):
        self._approve(self.rules)
        text = self.rules.read_text(encoding="utf-8")
        document = yaml.safe_load(text)
        block = document["approval"]
        self.assertIs(block["approved"], True)
        self.assertEqual(block["approved_by"], "Avery Reviewer")
        self.assertEqual(block["approved_on"], date.today().isoformat())
        self.assertEqual(block["content_sha256"], approval.content_hash(document))
        self.assertTrue(text.startswith("# DRAFT rules (test input)\n"), "comments above the block must survive")

    def test_edit_after_approval_is_refused(self):
        self._approve(self.rules)
        self._edit(self.rules, "allowed: [active, notice, vacant]", "allowed: [active, notice, vacant, pending]")
        code, stderr = self._validate("run")
        self.assertEqual(code, 2)
        self.assertIn("changed after Avery Reviewer approved it", stderr)
        self.assertFalse((self.base / "run").exists())
        # Approving again, after review, is how a change is accepted.
        self.assertEqual(self._approve(self.rules)[0], 0)
        self.assertEqual(self._validate("run2")[0], 0)

    def test_removing_a_rule_after_approval_is_refused(self):
        self._approve(self.rules)
        self._edit(self.rules, "required: [unit, name]", "required: [unit]")
        code, stderr = self._validate("run")
        self.assertEqual(code, 2)
        self.assertIn("changed after", stderr)

    def test_comment_and_layout_changes_keep_the_approval(self):
        self._approve(self.rules)
        self._edit(self.rules, "required: [unit, name]", "# reviewed by hand\nrequired:\n- unit\n- name")
        self.assertEqual(self._validate("run"), (0, ""))

    def test_hand_set_approval_without_the_tool_is_refused(self):
        # Someone flips the flag by hand instead of running ai.approve.
        flipped = ("approved: false\n  approved_by: ''\n  approved_on: ''",
                   "approved: true\n  approved_by: Someone\n  approved_on: '2026-10-18'")
        cases = {
            "blank hash": ("content_sha256: ''", "not a SHA-256 value"),
            "made-up hash": ("content_sha256: '" + "0" * 64 + "'", "changed after Someone approved it"),
        }
        for label, (hash_line, message) in cases.items():
            with self.subTest(label):
                self.rules.write_text(DRAFT_RULES, encoding="utf-8")
                self._edit(self.rules, *flipped)
                self._edit(self.rules, "content_sha256: ''", hash_line)
                code, stderr = self._validate(f"run-{label.replace(' ', '-')}")
                self.assertEqual(code, 2)
                self.assertIn(message, stderr)

    def test_approved_must_be_a_real_true(self):
        self._edit(self.rules, "approved: false", "approved: 'yes'")
        code, stderr = self._validate("run")
        self.assertEqual(code, 2)
        self.assertIn("must be true or false", stderr)

    def test_extra_or_missing_approval_keys_are_refused(self):
        self._edit(self.rules, "  content_sha256: ''\n", "  content_sha256: ''\n  approved_by_model: true\n")
        code, stderr = self._validate("run")
        self.assertEqual((code, "unknown key(s): approved_by_model" in stderr), (2, True))

    def test_mapping_gate_in_map_and_reconcile(self):
        self._approve(self.rules)
        self.assertEqual(self._validate("run")[0], 0)
        run = self.base / "run"
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = cutover_map.main([str(run / "clean.csv"), "--mapping", str(self.mapping), "--out", str(run)])
        self.assertEqual(code, 2)
        self.assertIn("no person has approved it", stderr.getvalue())
        self.assertFalse((run / "target.csv").exists())

        self.assertEqual(self._approve(self.mapping)[0], 0)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cutover_map.main([str(run / "clean.csv"), "--mapping", str(self.mapping), "--out", str(run)]), 0)
            arguments = [str(run / "clean.csv"), str(run / "target.csv"), "--key", "unit,name", "--mapping", str(self.mapping),
                         "--out", str(run)]
            self._edit(self.mapping, "value: appfolio-export", "value: something-else")
            self.assertEqual(reconcile.main(arguments), 2)
            self.assertFalse((run / "reconciliation.md").exists())
            self._edit(self.mapping, "value: something-else", "value: appfolio-export")
            self.assertEqual(reconcile.main(arguments), 0)

    def test_approve_refuses_unusable_or_non_draft_files(self):
        self._edit(self.rules, "required: [unit, name]", "required: [unit, tenant]")
        code, _, stderr = self._approve(self.rules)
        self.assertEqual(code, 2)
        self.assertIn("Cutover would refuse this file", stderr)
        self.assertIn("approved: false", self.rules.read_text(encoding="utf-8"))

        self._edit(self.mapping, "- {from: status, to: Lease Status}\n", "")
        code, _, stderr = self._approve(self.mapping)
        self.assertEqual(code, 2)
        self.assertIn("'status' is not mapped", stderr)

        code, _, stderr = self._approve(ROOT / "rules" / "tenants.yaml")
        self.assertEqual(code, 2)
        self.assertIn("not a draft", stderr)

        code, _, stderr = self._approve(self.rules, by="   ")
        self.assertEqual(code, 2)
        self.assertIn("--by must name", stderr)

    def test_hand_written_rules_need_no_approval(self):
        self.assertIs(approval.approved_content({"header": ["a"]})["header"][0], "a")
        rules = self.base / "hand.yaml"
        rules.write_text((ROOT / "rules" / "tenants.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        self.rules = rules
        self.assertEqual(self._validate("run"), (0, ""))


if __name__ == "__main__":
    unittest.main()
