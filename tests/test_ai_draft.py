"""The drafter, the column profile and the local-only model client. None of these tests calls a model."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from ai import draft, ollama, profile


ROOT = Path(__file__).resolve().parents[1]
HR = ROOT / "data" / "examples" / "hr_staffing_120.csv"
TARGET = ROOT / "ai" / "targets" / "hr_staffing_import.yaml"


def a_reply(**changes) -> dict:
    """A well-formed model reply for the HR example, used as test input (not a recorded model output)."""
    reply = {
        "required": ["EmpNo", "Emp Name", "Dept"],
        "dates": ["Hire Dt"],
        "enums": [{"field": "Emp Status", "allowed": ["Active", "Per Diem", "Leave", "Terminated"]}],
        "unique": [["EmpNo"]],
        "columns": [{"from": source, "to": target} for source, target in (
            ("EmpNo", "employee_id"), ("Emp Name", "full_name"), ("Dept", "department"), ("Job Code", "job_code"),
            ("Hire Dt", "hire_date"), ("Emp Status", "employment_status"), ("FTE", "fte"), ("Shift", "shift"),
            ("License Exp", "license_expires"))],
        "constants": [{"to": "source_system", "value": "legacy-hr"}],
        "drop": ["Badge Notes"],
        "notes": ["Check whether License Exp may be blank."],
    }
    reply.update(changes)
    return reply


class ProfileTests(unittest.TestCase):
    def test_profile_never_contains_a_record(self):
        source = HR.read_bytes()
        column_profile = profile.build(source, HR.name)
        shown = json.dumps(column_profile)
        rows = source.decode("utf-8").splitlines()[1:]
        # No name, employee number, date or note from the file appears in what the model sees.
        for row in rows[:40]:
            for value in row.replace('"', "").split(","):
                value = value.strip()
                if value and value not in {"ICU", "Emergency", "Med-Surg", "Pediatrics", "Respiratory", "Pharmacy",
                                           "Environmental Services", "RN-II", "RN-III", "CNA", "RT", "PHARM-TECH",
                                           "EVS-1", "Active", "Per Diem", "Leave", "Terminated", "1.0", "0.9",
                                           "0.6", "0.0", "Day", "Evening", "Night"}:
                    self.assertNotIn(f'"{value}"', shown, f"{value!r} leaked into the profile")

    def test_profile_counts(self):
        column_profile = profile.build(HR.read_bytes(), HR.name)
        self.assertEqual(column_profile["data_records"], 120)
        self.assertEqual(column_profile["records_with_wrong_field_count"], 1)
        columns = {column["name"]: column for column in column_profile["columns"]}
        self.assertEqual(columns["EmpNo"]["blank_values"], 1)
        self.assertFalse(columns["EmpNo"]["every_value_distinct"])  # the planted duplicate
        self.assertNotIn("listed_values", columns["Emp Name"])
        self.assertNotIn("listed_values", columns["Badge Notes"])  # free text is never listed
        self.assertEqual(columns["Emp Status"]["listed_values"]["LOA"], 1)  # short lists are shown with counts
        self.assertEqual(columns["Hire Dt"]["value_shapes"]["date with slashes"], 1)


class OllamaClientTests(unittest.TestCase):
    def test_only_this_machine_is_allowed(self):
        for host in ("http://192.168.1.20:11434", "https://127.0.0.1:11434", "http://example.com:11434",
                     "http://127.0.0.1.example.com:11434"):
            with self.subTest(host), self.assertRaises(ollama.ModelError):
                ollama.check_local(host)
        for host in ("http://127.0.0.1:11434", "http://localhost:11434", "http://[::1]:11434"):
            ollama.check_local(host)

    def test_request_shape(self):
        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch("urllib.request.urlopen", return_value=Reply(b'{"message": {"content": "{}"}}')) as opened:
            self.assertEqual(ollama.chat("http://127.0.0.1:11434", "m", "sys", "user", {"type": "object"}), "{}")
        request = opened.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual((body["model"], body["stream"], body["options"]["temperature"]), ("m", False, 0))
        self.assertEqual(body["format"], {"type": "object"})

    def test_unreachable_server_is_a_clear_error(self):
        with self.assertRaisesRegex(ollama.ModelError, "Is Ollama running"):
            ollama.chat("http://127.0.0.1:9", "m", "s", "u", {}, timeout=2)


class DraftTests(unittest.TestCase):
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(dir=ROOT)
        self.base = Path(self._temporary.name)

    def tearDown(self):
        self._temporary.cleanup()

    def _recording(self, reply: dict) -> Path:
        column_profile = profile.build(HR.read_bytes(), HR.name)
        digest = draft.prompt_sha256(draft.SYSTEM_PROMPT, draft.user_prompt(column_profile, draft.load_target(TARGET)))
        path = self.base / "reply.json"
        path.write_text(json.dumps({"model": "test-model", "recorded_on": "2026-10-18", "prompt_sha256": digest,
                                    "reply": json.dumps(reply)}), encoding="utf-8")
        return path

    def _draft(self, *extra: str) -> tuple[int, str]:
        stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = draft.main([str(HR), "--target", str(TARGET), "--name", "hr", "--out", str(self.base / "drafts"), *extra])
        return code, stderr.getvalue()

    def test_replayed_draft_is_written_unapproved(self):
        self.assertEqual(self._draft("--replay", str(self._recording(a_reply()))), (0, ""))
        drafts = self.base / "drafts"
        self.assertEqual(sorted(path.name for path in drafts.iterdir()), ["hr.mapping.yaml", "hr.profile.json", "hr.rules.yaml"])
        for name in ("hr.rules.yaml", "hr.mapping.yaml"):
            document = yaml.safe_load((drafts / name).read_text(encoding="utf-8"))
            self.assertIs(document["approval"]["approved"], False)
            self.assertEqual(document["approval"]["drafted_by"], "test-model (Ollama, local)")
            self.assertEqual(document["approval"]["drafted_on"], "2026-10-18")
        self.assertIn("# MODEL NOTE: Check whether License Exp", (drafts / "hr.rules.yaml").read_text(encoding="utf-8"))

    def test_headers_come_from_the_file_not_the_model(self):
        reply = a_reply()
        reply["header"] = ["made", "up"]  # an extra key the drafter ignores
        self._draft("--replay", str(self._recording(reply)))
        rules = yaml.safe_load((self.base / "drafts" / "hr.rules.yaml").read_text(encoding="utf-8"))
        mapping = yaml.safe_load((self.base / "drafts" / "hr.mapping.yaml").read_text(encoding="utf-8"))
        header = HR.read_text(encoding="utf-8").splitlines()[0].split(",")
        self.assertEqual(rules["header"], header)
        self.assertEqual(mapping["source_header"], header)
        self.assertEqual(mapping["target_header"][0], "employee_id")
        self.assertEqual(rules["encoding"], "utf-8-no-bom")

    def test_a_broken_draft_is_written_with_its_problems_listed(self):
        reply = a_reply(required=["EmpNo", "Employee Number"], drop=[])
        code, stderr = self._draft("--replay", str(self._recording(reply)))
        self.assertEqual(code, 1)
        self.assertIn("'Employee Number', which is not in header", stderr)
        self.assertIn("'Badge Notes' is not mapped", stderr)
        rules_text = (self.base / "drafts" / "hr.rules.yaml").read_text(encoding="utf-8")
        self.assertIn("# PROBLEM (must be fixed before approval)", rules_text)

    def test_replay_refuses_a_recording_for_another_prompt(self):
        recording = self._recording(a_reply())
        saved = json.loads(recording.read_text(encoding="utf-8"))
        saved["prompt_sha256"] = "0" * 64
        recording.write_text(json.dumps(saved), encoding="utf-8")
        code, stderr = self._draft("--replay", str(recording))
        self.assertEqual(code, 2)
        self.assertIn("recorded for a different prompt", stderr)
        self.assertFalse((self.base / "drafts").exists())

    def test_reply_that_is_not_json_writes_nothing(self):
        recording = self._recording(a_reply())
        saved = json.loads(recording.read_text(encoding="utf-8"))
        saved["reply"] = "Sure! Here are your rules:"
        recording.write_text(json.dumps(saved), encoding="utf-8")
        code, stderr = self._draft("--replay", str(recording))
        self.assertEqual(code, 2)
        self.assertIn("not JSON", stderr)
        self.assertFalse((self.base / "drafts").exists())

    def test_existing_output_directory_is_refused(self):
        (self.base / "drafts").mkdir()
        code, _ = self._draft("--replay", str(self._recording(a_reply())))
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
