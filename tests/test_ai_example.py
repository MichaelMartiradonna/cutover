"""The committed AI-in-a-box example, end to end, from the recorded model reply. No model is called.

ai/examples/hr_staffing.reply.json is the raw reply qwen2.5:7b gave on 2026-11-25. ai/examples/drafted/
is what ai.draft wrote from it; ai/examples/reviewed/ is the same drafts after a person's review edits.
Both are committed unapproved; these tests approve copies in a temporary folder.
"""

import csv
import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

import yaml

import map as cutover_map
import reconcile
import validate
from ai import approve, draft
from tools import make_hr_example


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "ai" / "examples"
RAW = ROOT / "data" / "examples" / "hr_staffing_120.csv"
REVIEWED_CSV = ROOT / "data" / "examples" / "hr_staffing_120_reviewed.csv"
TODAY = date(2026, 10, 18)

# What the reviewed rules reject in the raw export: every one of the ten planted faults.
REVIEWED_REJECTS = {(9, "R001"), (18, "R001"), (27, "D001"), (36, "D001"), (45, "D002"), (54, "E001"), (63, "E001"),
                    (71, "U001"), (72, "U001"), (81, "F003"), (90, "R001")}
# What the model's draft would have missed had it been approved without review.
MISSED_WITHOUT_REVIEW = {(54, "E001"), (63, "E001"), (71, "U001"), (72, "U001")}


class AiExampleTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.base = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def _quiet(self, function, arguments: list[str]) -> int:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with patch.object(validate, "date", wraps=date) as local_date:
                local_date.today.return_value = TODAY
                return function(arguments)

    def _approved_copy(self, folder: str) -> tuple[Path, Path]:
        target = self.base / folder
        target.mkdir()
        rules = Path(shutil.copy(EXAMPLES / folder / "hr_staffing.rules.yaml", target))
        mapping = Path(shutil.copy(EXAMPLES / folder / "hr_staffing.mapping.yaml", target))
        for path in (rules, mapping):
            self.assertEqual(self._quiet(approve.main, [str(path), "--by", "Test Reviewer"]), 0)
        return rules, mapping

    def _rejects(self, rules: Path, out: str) -> set[tuple[int, str]]:
        self.assertEqual(self._quiet(validate.main, [str(RAW), "--rules", str(rules), "--out", str(self.base / out)]), 1)
        with (self.base / out / "rejects.csv").open(encoding="utf-8", newline="") as stream:
            return {(int(row["row"]), row["rule"]) for row in csv.DictReader(stream)}

    def test_generator_matches_the_committed_files(self):
        for name, content in make_hr_example.generate().items():
            with self.subTest(name):
                self.assertEqual((ROOT / "data" / "examples" / name).read_bytes(), content)

    def test_replaying_the_recorded_reply_reproduces_the_committed_drafts(self):
        out = self.base / "drafts"
        code = self._quiet(draft.main, [str(RAW), "--target", str(ROOT / "ai" / "targets" / "hr_staffing_import.yaml"),
                                        "--name", "hr_staffing", "--out", str(out),
                                        "--replay", str(EXAMPLES / "hr_staffing.reply.json")])
        self.assertEqual(code, 0)
        for name in ("hr_staffing.rules.yaml", "hr_staffing.mapping.yaml", "hr_staffing.profile.json"):
            with self.subTest(name):
                self.assertEqual((out / name).read_bytes(), (EXAMPLES / "drafted" / name).read_bytes())

    def test_committed_drafts_are_not_approved(self):
        for path in sorted(EXAMPLES.glob("*/*.yaml")):
            with self.subTest(str(path.relative_to(EXAMPLES))):
                self.assertIs(yaml.safe_load(path.read_text(encoding="utf-8"))["approval"]["approved"], False)

    def test_reviewed_rules_catch_every_planted_fault(self):
        rules, _ = self._approved_copy("reviewed")
        self.assertEqual(self._rejects(rules, "raw"), REVIEWED_REJECTS)

    def test_the_model_draft_alone_would_miss_four_records(self):
        rules, _ = self._approved_copy("drafted")
        caught = self._rejects(rules, "raw")
        self.assertEqual(caught, REVIEWED_REJECTS - MISSED_WITHOUT_REVIEW)

    def test_reviewed_export_passes_the_whole_pipeline(self):
        rules, mapping = self._approved_copy("reviewed")
        run = self.base / "run"
        self.assertEqual(self._quiet(validate.main, [str(REVIEWED_CSV), "--rules", str(rules), "--out", str(run)]), 0)
        self.assertEqual(self._quiet(cutover_map.main, [str(run / "clean.csv"), "--mapping", str(mapping), "--out", str(run)]), 0)
        self.assertEqual(self._quiet(reconcile.main, [str(run / "clean.csv"), str(run / "target.csv"), "--key", "EmpNo",
                                                      "--mapping", str(mapping), "--out", str(run)]), 0)
        self.assertIn("Verdict: PASS (24 checks, 0 failed)", (run / "reconciliation.md").read_text(encoding="utf-8"))
        header = (run / "target.csv").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(header, "employee_id,full_name,department,job_code,hire_date,employment_status,fte,shift,"
                                 "license_expires,source_system")


if __name__ == "__main__":
    unittest.main()
