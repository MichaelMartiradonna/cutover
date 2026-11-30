"""Unit tests for destinations/hubspot/push_hubspot.py using an in-memory mock HubSpot API."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import push_hubspot as hs


class FakeHubSpotServer:
    """In-memory stand-in for HubSpot CRM v3 Contacts batch/upsert, search, and properties."""

    def __init__(self, fail_units: set[str] | None = None, rate_limit_once: bool = False):
        self.contacts: dict[str, dict] = {}
        self.properties: set[str] = set()
        self.fail_units = fail_units or set()
        self.rate_limit_once = rate_limit_once
        self.calls: list[tuple[str, str]] = []
        self._rate_limited = False

    def __call__(self, method: str, url: str, payload: dict | None, headers: dict[str, str]) -> hs.HttpResponse:
        path = url.replace(hs.HUBSPOT_API_BASE, "")
        self.calls.append((method, path))

        if headers.get("Authorization") != "Bearer test-token":
            return hs.HttpResponse(status=401, body={"message": "Invalid token"})

        if self.rate_limit_once and not self._rate_limited and path.endswith("/batch/upsert"):
            self._rate_limited = True
            return hs.HttpResponse(
                status=429,
                body={"message": "Rate limit exceeded"},
                headers={"retry-after": "0.1"},
            )

        if method == "POST" and path == "/crm/v3/properties/contacts":
            name = payload["name"]
            if name in self.properties:
                return hs.HttpResponse(status=409, body={"message": "Property already exists"})
            self.properties.add(name)
            return hs.HttpResponse(status=201, body={"name": name})

        if method == "POST" and path == "/crm/v3/objects/contacts/batch/upsert":
            results = []
            errors = []
            for item in payload["inputs"]:
                key = f"{item['idProperty']}::{item['id']}"
                if item["id"] in self.fail_units:
                    errors.append(
                        {
                            "category": "VALIDATION_ERROR",
                            "message": f"Rejected unit {item['id']}",
                            "context": {"id": [item["id"]]},
                        }
                    )
                    continue
                is_new = key not in self.contacts
                self.contacts[key] = dict(item["properties"])
                results.append({"id": key, "new": is_new, "properties": item["properties"]})
            status = 207 if errors else 200
            return hs.HttpResponse(status=status, body={"results": results, "errors": errors})

        if method == "POST" and path == "/crm/v3/objects/contacts/search":
            filters = payload["filterGroups"][0]["filters"]
            matched = []
            for props in self.contacts.values():
                if all(props.get(f["propertyName"]) == f["value"] for f in filters):
                    matched.append(props)
            return hs.HttpResponse(status=200, body={"total": len(matched), "results": matched[:1]})

        return hs.HttpResponse(status=404, body={"message": f"Unknown route {method} {path}"})


def write_csv_with_sidecar(directory: Path, name: str, text: str) -> Path:
    csv_path = directory / name
    raw = text.encode("utf-8")
    csv_path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    (directory / f"{name}.sha256").write_bytes(f"{digest}  {name}\n".encode("ascii"))
    return csv_path


SAMPLE_TENANTS_CSV = (
    "unit,name,move_in_date,status\n"
    "A-101,Rowan Fixture,2025-06-07,notice\n"
    "A-102,Blair Stubbs,2022-02-05,active\n"
    "A-103,Casey Pretendale,2018-11-22,vacant\n"
)

SAMPLE_INTAKE_CSV = (
    "submission_id,full_name,email,phone,service_type,preferred_date,referral_source\n"
    "INT-20261125-aaa11111,Jordan Example,jordan.example@example.com,312-555-0142,physical_therapy,2026-12-25,google\n"
)


class PushHubSpotTests(unittest.TestCase):
    def test_refuses_missing_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "clean.csv"
            csv_path.write_text(SAMPLE_TENANTS_CSV, encoding="utf-8")
            code = hs.run(csv_path, root / "out", dry_run=True)
            self.assertEqual(code, 2)

    def test_refuses_tampered_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "clean.csv", SAMPLE_TENANTS_CSV)
            csv_path.write_text(SAMPLE_TENANTS_CSV + "A-104,Extra Row,2025-01-01,active\n", encoding="utf-8")
            code = hs.run(csv_path, root / "out", dry_run=True)
            self.assertEqual(code, 2)

    def test_first_run_and_idempotent_rerun_zero_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "clean.csv", SAMPLE_TENANTS_CSV)
            server = FakeHubSpotServer()

            code1 = hs.run(
                csv_path,
                root / "run1",
                profile="tenants",
                source_tag="batch-test",
                batch_size=2,
                setup_properties=True,
                token="test-token",
                transport=server,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(code1, 0)
            s1 = json.loads((root / "run1" / "hubspot_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s1["created"], 3)
            self.assertEqual(s1["updated"], 0)
            self.assertEqual(s1["batches_sent"], 2)
            self.assertEqual(s1["verified_total"], 3)
            self.assertEqual(s1["verified_statuses"], {"active": 1, "notice": 1, "vacant": 1})
            self.assertEqual(s1["verdict"], "PASS")

            # Re-run exact same batch: properties return 409 (exists), records update with 0 new duplicates.
            code2 = hs.run(
                csv_path,
                root / "run2",
                profile="tenants",
                source_tag="batch-test",
                batch_size=2,
                setup_properties=True,
                token="test-token",
                transport=server,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(code2, 0)
            s2 = json.loads((root / "run2" / "hubspot_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s2["created"], 0)
            self.assertEqual(s2["updated"], 3)
            self.assertEqual(s2["verified_total"], 3)
            self.assertEqual(len(server.contacts), 3)
            self.assertEqual(s2["property_setup"]["cutover_unit"], "exists")

    def test_partial_failure_207_exits_1_and_writes_failures_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "clean.csv", SAMPLE_TENANTS_CSV)
            server = FakeHubSpotServer(fail_units={"A-102"})

            code = hs.run(
                csv_path,
                root / "out",
                source_tag="batch-partial",
                token="test-token",
                transport=server,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(code, 1)
            summary = json.loads((root / "out" / "hubspot_summary.json").read_text(encoding="utf-8"))
            failures = json.loads((root / "out" / "hubspot_failures.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["verdict"], "FAIL")
            self.assertEqual(summary["created"], 2)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["verified_total"], 2)
            self.assertEqual(len(failures), 1)
            self.assertIn("A-102", failures[0]["message"])

    def test_rate_limit_429_retries_and_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "clean.csv", SAMPLE_TENANTS_CSV)
            server = FakeHubSpotServer(rate_limit_once=True)
            slept: list[float] = []

            code = hs.run(
                csv_path,
                root / "out",
                source_tag="batch-retry",
                token="test-token",
                transport=server,
                sleep_fn=slept.append,
            )
            self.assertEqual(code, 0)
            self.assertEqual(slept, [0.1])

    def test_intake_profile_upserts_by_email(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "intake_clean.csv", SAMPLE_INTAKE_CSV)
            server = FakeHubSpotServer()

            code = hs.run(
                csv_path,
                root / "out",
                profile="intake",
                source_tag="intake-batch-1",
                setup_properties=True,
                token="test-token",
                transport=server,
                sleep_fn=lambda _: None,
            )
            self.assertEqual(code, 0)
            summary = json.loads((root / "out" / "hubspot_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["id_property"], "email")
            self.assertEqual(summary["created"], 1)
            self.assertEqual(summary["verified_total"], 1)

    def test_dry_run_verifies_checksum_without_http_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "clean.csv", SAMPLE_TENANTS_CSV)
            server = FakeHubSpotServer()

            code = hs.run(csv_path, root / "out", dry_run=True, transport=server)
            self.assertEqual(code, 0)
            self.assertEqual(server.calls, [])
            report = (root / "out" / "hubspot_report.md").read_text(encoding="utf-8")
            self.assertIn("DRY-RUN PASS", report)

    def test_retries_per_status_search_index_lag_before_passing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = write_csv_with_sidecar(root, "clean.csv", SAMPLE_TENANTS_CSV)
            server = FakeHubSpotServer()
            notice_queries = 0

            def lagging_transport(method, url, payload, headers):
                nonlocal notice_queries
                resp = server(method, url, payload, headers)
                if url.endswith("/search"):
                    filters = payload["filterGroups"][0]["filters"]
                    if any(f.get("propertyName") == "cutover_lease_status" and f.get("value") == "notice" for f in filters):
                        notice_queries += 1
                        if notice_queries == 1:
                            return hs.HttpResponse(status=200, body={"total": 0, "results": []})
                return resp

            slept: list[float] = []
            code = hs.run(
                csv_path,
                root / "out",
                source_tag="batch-lag",
                token="test-token",
                transport=lagging_transport,
                sleep_fn=slept.append,
                verify_delay=1.5,
            )
            self.assertEqual(code, 0)
            self.assertEqual(notice_queries, 2)
            self.assertEqual(slept, [1.5, 1.5])


if __name__ == "__main__":
    unittest.main()
