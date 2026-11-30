"""Tests for the migration readiness scorecard (validate.py --report-html, scorecard.py)."""

import hashlib
import io
import re
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from unittest.mock import patch

import scorecard
import validate


ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 10, 18)
TENANTS = ROOT / "data" / "examples" / "tenants_appfolio_200.csv"
REVIEWED = ROOT / "data" / "examples" / "tenants_appfolio_200_reviewed.csv"
RULES = ROOT / "rules" / "tenants.yaml"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.base = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def _validate(self, *args: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with patch.object(validate, "date", wraps=date) as local_date, redirect_stderr(stderr):
            local_date.today.return_value = TODAY
            code = validate.main(list(args))
        return code, stderr.getvalue()

    def test_rejected_run_writes_a_not_ready_scorecard(self):
        run = self.base / "raw"
        report = run / "scorecard.html"
        code, stderr = self._validate(str(TENANTS), "--rules", str(RULES), "--out", str(run), "--report-html", str(report))
        self.assertEqual((code, stderr), (1, ""))
        # Fail closed is unchanged: a rejected run still has no clean file.
        self.assertEqual(sorted(path.name for path in run.iterdir()), ["rejects.csv", "scorecard.html"])
        page = report.read_text(encoding="utf-8")
        self.assertIn("Not ready: the handoff is blocked", page)
        self.assertNotIn("approved to proceed", page)
        self.assertIn("fault list received", page)
        # 200 records, 12 faults on 12 distinct records: 188 valid, 94.0%.
        for value in (">200<", ">188<", ">94.0%<", ">12<"):
            self.assertIn(value, page)
        # Faults grouped by rule, with the counts the generator documents.
        for rule, count, records in (("U001", 4, "121, 122, 152, 153"), ("R001", 2, "13, 26"), ("D001", 2, "39, 54"),
                                     ("E001", 2, "83, 97"), ("D002", 1, "68"), ("F003", 1, "179")):
            self.assertRegex(page, rf'>{rule}</td><td>[^<]+</td><td class="num">{count}</td><td>{records}</td>')
        # The manifest hashes are the real hashes of the files.
        for path in (TENANTS, RULES, run / "rejects.csv"):
            self.assertIn(sha256(path), page)

    def test_passing_run_writes_a_ready_scorecard(self):
        run = self.base / "reviewed"
        report = run / "scorecard.html"
        code, stderr = self._validate(str(REVIEWED), "--rules", str(RULES), "--out", str(run), "--report-html", str(report))
        self.assertEqual((code, stderr), (0, ""))
        page = report.read_text(encoding="utf-8")
        self.assertIn("Ready for mapping", page)
        self.assertIn(">100.0%<", page)
        self.assertIn("approved to proceed to mapping", page)
        self.assertNotIn("Every fault", page)
        clean_hash = sha256(run / "clean.csv")
        self.assertEqual((run / "clean.csv.sha256").read_text(encoding="ascii"), f"{clean_hash}  clean.csv\n")
        for path in (REVIEWED, RULES, run / "rejects.csv", run / "clean.csv", run / "clean.csv.sha256"):
            self.assertIn(sha256(path), page)

    def test_report_does_not_change_validation_outputs(self):
        for source, expected in ((TENANTS, 1), (REVIEWED, 0)):
            with self.subTest(source=source.name):
                plain, reported = self.base / f"plain-{source.stem}", self.base / f"reported-{source.stem}"
                self.assertEqual(self._validate(str(source), "--rules", str(RULES), "--out", str(plain)), (expected, ""))
                self.assertEqual(self._validate(str(source), "--rules", str(RULES), "--out", str(reported),
                                                "--report-html", str(reported / "scorecard.html")), (expected, ""))
                plain_files = {path.name: path.read_bytes() for path in plain.iterdir()}
                reported_files = {path.name: path.read_bytes() for path in reported.iterdir() if path.name != "scorecard.html"}
                self.assertEqual(plain_files, reported_files)

    def test_bad_report_paths_exit_2_before_anything_is_written(self):
        existing = self.base / "existing.html"
        existing.write_text("keep me", encoding="utf-8")
        cases = {
            "existing file": (existing, "refusing to overwrite"),
            "not html": (self.base / "run" / "scorecard.txt", "must end in .html"),
            "missing folder": (self.base / "nowhere" / "scorecard.html", "does not exist"),
        }
        for label, (path, message) in cases.items():
            with self.subTest(label):
                run = self.base / "run"
                code, stderr = self._validate(str(TENANTS), "--rules", str(RULES), "--out", str(run), "--report-html", str(path))
                self.assertEqual(code, 2)
                self.assertIn(message, stderr)
                self.assertFalse(run.exists())
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep me")

    def test_report_outside_the_run_directory(self):
        run, report = self.base / "run", self.base / "scorecard.html"
        code, _ = self._validate(str(REVIEWED), "--rules", str(RULES), "--out", str(run), "--report-html", str(report))
        self.assertEqual(code, 0)
        self.assertTrue(report.is_file())

    def test_file_level_fault_does_not_claim_a_rate(self):
        source = self.base / "wrong-header.csv"
        source.write_bytes(b"unit,tenant,move_in_date,status\n101,Avery Example,2020-01-15,active\n")
        run = self.base / "run"
        code, _ = self._validate(str(source), "--rules", str(RULES), "--out", str(run), "--report-html", str(run / "s.html"))
        self.assertEqual(code, 1)
        page = (run / "s.html").read_text(encoding="utf-8")
        self.assertIn(">not measured<", page)
        self.assertIn(">unknown<", page)
        self.assertIn("F001", page)
        self.assertIn('<td class="num">file</td>', page)

    def test_values_from_rules_and_files_are_escaped(self):
        rules = self.base / "rules.yaml"
        rules.write_text(RULES.read_text(encoding="utf-8").replace("vacant", "<b>vacant</b>"), encoding="utf-8")
        source = self.base / "export.csv"
        source.write_bytes(b"unit,name,move_in_date,status\n101,Avery Example,2020-01-15,vacant\n")
        run = self.base / "run"
        code, _ = self._validate(str(source), "--rules", str(rules), "--out", str(run), "--report-html", str(run / "s.html"))
        self.assertEqual(code, 1)
        page = (run / "s.html").read_text(encoding="utf-8")
        self.assertIn("&lt;b&gt;vacant&lt;/b&gt;", page)
        self.assertNotIn("<b>vacant</b>", page)

    def test_rules_hash_is_of_the_bytes_that_were_applied(self):
        rules, content = validate.load_rules_with_bytes(RULES)
        self.assertEqual(content, RULES.read_bytes())
        self.assertEqual(rules, validate.load_rules(RULES))

    def test_valid_row_rate_rounds_down(self):
        faults = [scorecard.Fault(5, "R001", "x"), scorecard.Fault(5, "E001", "y")]
        self.assertEqual(scorecard.valid_row_rate(2000, faults[:1]), (1999, "99.9%"))
        # Two faults on one record count as one invalid record.
        self.assertEqual(scorecard.valid_row_rate(3, faults), (2, "66.6%"))
        self.assertEqual(scorecard.valid_row_rate(200, []), (200, "100.0%"))
        self.assertEqual(scorecard.valid_row_rate(0, [scorecard.Fault(0, "F002", "z")]), (None, "not measured"))
        self.assertEqual(scorecard.valid_row_rate(None, []), (None, "not measured"))

    def test_long_fault_lists_are_capped_on_the_page(self):
        faults = [scorecard.Fault(row, "R001", "unit is required; it is blank.") for row in range(2, 302)]
        card = scorecard.Scorecard("big.csv", "tenants.yaml", "run", "2026-10-18", 300, faults,
                                   [scorecard.ManifestFile("rejects.csv", "Reject log", b"row,rule,why\n")])
        page = scorecard.render(card).decode("utf-8")
        self.assertIn("First 200 of 300 shown", page)
        self.assertIn("and 285 more", page)
        self.assertEqual(len(re.findall(r'<tr><td class="num">\d+</td>', page)), 200)


if __name__ == "__main__":
    unittest.main()
