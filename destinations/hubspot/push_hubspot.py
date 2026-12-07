"""Push a validated Cutover CSV into HubSpot CRM v3 via REST API, verify landed counts, and write hubspot_report.md.

Fail-closed guarantees:
- Requires a matching `<csv>.sha256` sidecar next to the input CSV before making any API call.
- Uses HubSpot CRM v3 batch upsert (`idProperty`) so re-runs are idempotent (0 duplicates created).
- Verifies landed record counts (and status breakdown for tenant loads) via the HubSpot Search API.
- Never stores credentials; reads `HUBSPOT_ACCESS_TOKEN` from the environment (or runs `--dry-run`).

Exit codes:
- 0: All records upserted and post-load verification counts match.
- 1: Partial/full API record failure or post-load count/reconciliation mismatch.
- 2: Configuration, missing/invalid checksum sidecar, existing output, auth, or transport error.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


HUBSPOT_API_BASE = "https://api.hubapi.com"
DEFAULT_BATCH_SIZE = 100
MAX_BATCH_SIZE = 100
MAX_RETRIES = 3
SIDECAR_RE = re.compile(rb"^([0-9a-f]{64})  (.+)\r?\n\Z")

# Custom contact properties created once in a HubSpot Developer test account (free tier).
TENANT_CUSTOM_PROPERTIES = [
    {
        "name": "cutover_unit",
        "label": "Cutover Unit",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Unique unit identifier from Cutover tenant migration (idempotency key).",
        "hasUniqueValue": True,
    },
    {
        "name": "cutover_move_in_date",
        "label": "Cutover Move-In Date",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "ISO YYYY-MM-DD move-in date validated by Cutover.",
    },
    {
        "name": "cutover_lease_status",
        "label": "Cutover Lease Status",
        "type": "enumeration",
        "fieldType": "select",
        "groupName": "contactinformation",
        "description": "Lease status validated by Cutover (active, notice, vacant).",
        "options": [
            {"label": "Active", "value": "active", "displayOrder": 1, "hidden": False},
            {"label": "Notice", "value": "notice", "displayOrder": 2, "hidden": False},
            {"label": "Vacant", "value": "vacant", "displayOrder": 3, "hidden": False},
        ],
    },
    {
        "name": "cutover_source_tag",
        "label": "Cutover Source Tag",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Migration batch identifier used for post-load count reconciliation.",
    },
]

INTAKE_CUSTOM_PROPERTIES = [
    {
        "name": "cutover_submission_id",
        "label": "Cutover Submission ID",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Intake webhook submission identifier.",
    },
    {
        "name": "cutover_service_type",
        "label": "Cutover Service Type",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Approved intake service type.",
    },
    {
        "name": "cutover_preferred_date",
        "label": "Cutover Preferred Date",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Validated YYYY-MM-DD preferred appointment date.",
    },
    {
        "name": "cutover_referral_source",
        "label": "Cutover Referral Source",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Optional referral source from client intake.",
    },
    {
        "name": "cutover_source_tag",
        "label": "Cutover Source Tag",
        "type": "string",
        "fieldType": "text",
        "groupName": "contactinformation",
        "description": "Migration batch identifier used for post-load count reconciliation.",
    },
]


class HubSpotConfigError(RuntimeError):
    """Input, checksum, auth, or transport failure. Exit 2."""


@dataclass
class HttpResponse:
    status: int
    body: dict
    headers: dict[str, str] = field(default_factory=dict)


Transport = Callable[[str, str, dict | None, dict[str, str]], HttpResponse]


def verify_sidecar(csv_path: Path) -> tuple[bytes, str]:
    """Verify `<csv_path>.sha256` exists and matches the CSV bytes exactly."""
    sidecar = csv_path.with_name(csv_path.name + ".sha256")
    try:
        sidecar_bytes = sidecar.read_bytes()
    except FileNotFoundError:
        raise HubSpotConfigError(
            f"Missing checksum sidecar {sidecar.name}; refusing to push an unverified CSV."
        ) from None
    except OSError as error:
        raise HubSpotConfigError(f"Cannot read sidecar {sidecar}: {error}") from error

    match = SIDECAR_RE.match(sidecar_bytes)
    if not match or match.group(2).decode("utf-8", "replace") != csv_path.name:
        raise HubSpotConfigError(
            f"Checksum sidecar {sidecar.name} is malformed or names a different file."
        )
    expected_digest = match.group(1).decode("ascii")

    try:
        content = csv_path.read_bytes()
    except OSError as error:
        raise HubSpotConfigError(f"Cannot read CSV {csv_path}: {error}") from error

    actual_digest = hashlib.sha256(content).hexdigest()
    if actual_digest != expected_digest:
        raise HubSpotConfigError(
            f"{csv_path.name} does not match {sidecar.name} "
            f"(expected {expected_digest[:12]}..., got {actual_digest[:12]}...); nothing was pushed."
        )
    return content, actual_digest


def parse_csv_rows(content: bytes) -> tuple[list[str], list[dict[str, str]]]:
    if content.startswith(b"\xef\xbb\xbf"):
        raise HubSpotConfigError("Input CSV starts with a UTF-8 BOM.")
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise HubSpotConfigError(f"Input CSV is not valid UTF-8: {error}") from error

    reader = csv.DictReader(io.StringIO(text, newline=""))
    if not reader.fieldnames:
        raise HubSpotConfigError("Input CSV has no header row.")
    rows = list(reader)
    if not rows:
        raise HubSpotConfigError("Input CSV has a header but zero data rows.")
    return list(reader.fieldnames), rows


def split_full_name(full_name: str) -> tuple[str, str]:
    parts = full_name.strip().split(None, 1)
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[1]


def build_upsert_inputs(
    header: list[str],
    rows: list[dict[str, str]],
    profile: str,
    source_tag: str,
) -> tuple[str, list[dict], dict[str, int]]:
    """Map validated CSV rows into HubSpot batch-upsert input objects.

    Returns (id_property, upsert_inputs, expected_status_counts).
    """
    inputs: list[dict] = []
    status_counts: Counter[str] = Counter()

    if profile == "tenants":
        # Supports either raw validated Cutover header or mapped target header.
        if {"unit", "name", "move_in_date", "status"}.issubset(header):
            col_unit, col_name, col_date, col_status = "unit", "name", "move_in_date", "status"
        elif {"Unit Number", "Tenant Name", "Move In", "Lease Status"}.issubset(header):
            col_unit, col_name, col_date, col_status = (
                "Unit Number",
                "Tenant Name",
                "Move In",
                "Lease Status",
            )
        else:
            raise HubSpotConfigError(
                f"Header {header} does not match expected Cutover tenant columns."
            )

        id_property = "cutover_unit"
        for row in rows:
            unit = row[col_unit].strip()
            first, last = split_full_name(row[col_name])
            status = row[col_status].strip()
            status_counts[status] += 1
            inputs.append(
                {
                    "idProperty": id_property,
                    "id": unit,
                    "properties": {
                        "cutover_unit": unit,
                        "firstname": first,
                        "lastname": last,
                        "cutover_move_in_date": row[col_date].strip(),
                        "cutover_lease_status": status,
                        "cutover_source_tag": source_tag,
                    },
                }
            )
        return id_property, inputs, dict(status_counts)

    if profile == "intake":
        required = {"full_name", "email", "phone", "service_type", "preferred_date"}
        if not required.issubset(header):
            raise HubSpotConfigError(
                f"Header {header} missing required intake columns: {sorted(required - set(header))}."
            )
        id_property = "email"
        for row in rows:
            email = row["email"].strip()
            first, last = split_full_name(row["full_name"])
            props = {
                "email": email,
                "firstname": first,
                "lastname": last,
                "phone": row["phone"].strip(),
                "cutover_service_type": row["service_type"].strip(),
                "cutover_preferred_date": row["preferred_date"].strip(),
                "cutover_source_tag": source_tag,
            }
            if row.get("submission_id"):
                props["cutover_submission_id"] = row["submission_id"].strip()
            if row.get("referral_source"):
                props["cutover_referral_source"] = row["referral_source"].strip()
            inputs.append({"idProperty": id_property, "id": email, "properties": props})
        return id_property, inputs, {}

    raise HubSpotConfigError(f"Unknown profile {profile!r}; expected 'tenants' or 'intake'.")


def urllib_transport(
    method: str,
    url: str,
    payload: dict | None,
    headers: dict[str, str],
) -> HttpResponse:
    if not url.startswith("https://"):
        raise HubSpotConfigError(f"Refusing non-HTTPS HubSpot URL: {url!r}")
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected  # https:// scheme enforced above
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw.strip() else {}
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(status=resp.status, body=parsed, headers=resp_headers)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            parsed = {"message": raw}
        resp_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return HttpResponse(status=err.code, body=parsed, headers=resp_headers)
    except urllib.error.URLError as err:
        raise HubSpotConfigError(f"Network error calling HubSpot API: {err}") from err


def request_with_retry(
    transport: Transport,
    method: str,
    path: str,
    token: str,
    payload: dict | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> HttpResponse:
    url = f"{HUBSPOT_API_BASE}{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    for attempt in range(MAX_RETRIES + 1):
        resp = transport(method, url, payload, headers)
        if resp.status == 429 and attempt < MAX_RETRIES:
            retry_after = resp.headers.get("retry-after")
            delay = float(retry_after) if retry_after and retry_after.replace(".", "", 1).isdigit() else float(2 ** attempt)
            sleep_fn(delay)
            continue
        if resp.status in (500, 502, 503, 504) and attempt < MAX_RETRIES:
            sleep_fn(float(2 ** attempt))
            continue
        return resp
    return resp


def ensure_properties(
    transport: Transport,
    token: str,
    profile: str,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    """Create required custom contact properties idempotently (409 Conflict = already exists)."""
    props = TENANT_CUSTOM_PROPERTIES if profile == "tenants" else INTAKE_CUSTOM_PROPERTIES
    results: dict[str, str] = {}
    for prop in props:
        resp = request_with_retry(
            transport, "POST", "/crm/v3/properties/contacts", token, payload=prop, sleep_fn=sleep_fn
        )
        if resp.status in (200, 201):
            results[prop["name"]] = "created"
        elif resp.status == 409:
            results[prop["name"]] = "exists"
        elif resp.status in (401, 403):
            raise HubSpotConfigError(
                f"HubSpot auth/scope error ({resp.status}) creating property {prop['name']}: "
                f"{resp.body.get('message', resp.body)}"
            )
        else:
            raise HubSpotConfigError(
                f"Unexpected status {resp.status} creating property {prop['name']}: {resp.body}"
            )
    return results


def search_count(
    transport: Transport,
    token: str,
    filters: list[dict],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    payload = {
        "filterGroups": [{"filters": filters}],
        "limit": 1,
        "properties": ["cutover_source_tag"],
    }
    resp = request_with_retry(
        transport, "POST", "/crm/v3/objects/contacts/search", token, payload=payload, sleep_fn=sleep_fn
    )
    if resp.status != 200:
        raise HubSpotConfigError(
            f"HubSpot search verification failed ({resp.status}): {resp.body.get('message', resp.body)}"
        )
    return int(resp.body.get("total", 0))


def verify_landed_counts(
    transport: Transport,
    token: str,
    source_tag: str,
    expected_total: int,
    expected_statuses: dict[str, int],
    sleep_fn: Callable[[float], None] = time.sleep,
    verify_delay: float = 0.0,
    max_verify_attempts: int = 3,
) -> tuple[int, dict[str, int]]:
    """Query HubSpot Search API for landed total and per-status counts.

    HubSpot's CRM Search index is eventually consistent after bulk creates; when
    `verify_delay > 0`, retries up to `max_verify_attempts` times if total or
    per-status counts are still catching up, while still failing closed if any
    mismatch persists.
    """
    attempts = max(1, max_verify_attempts) if verify_delay > 0 else 1
    base_filter = {"propertyName": "cutover_source_tag", "operator": "EQ", "value": source_tag}
    actual_total = 0
    actual_statuses: dict[str, int] = {}

    for attempt in range(attempts):
        if verify_delay > 0:
            sleep_fn(verify_delay)

        actual_total = search_count(transport, token, [base_filter], sleep_fn=sleep_fn)
        actual_statuses = {}
        for status_value in sorted(expected_statuses):
            filters = [
                base_filter,
                {"propertyName": "cutover_lease_status", "operator": "EQ", "value": status_value},
            ]
            actual_statuses[status_value] = search_count(transport, token, filters, sleep_fn=sleep_fn)

        if actual_total == expected_total and all(
            actual_statuses.get(k) == v for k, v in expected_statuses.items()
        ):
            break

    return actual_total, actual_statuses


def render_report(summary: dict) -> str:
    lines = [
        "# HubSpot API Load Report",
        "",
        f"- Mode: `{summary['mode']}`",
        f"- Profile: `{summary['profile']}`",
        f"- Source CSV: `{summary['source_csv']}`",
        f"- Verified SHA-256: `{summary['sha256']}`",
        f"- Source Tag: `{summary['source_tag']}`",
        f"- Idempotency Key (`idProperty`): `{summary['id_property']}`",
        f"- Batches Sent: {summary['batches_sent']} (batch size <= {summary['batch_size']})",
        "",
        "## Upsert Results",
        "",
        "| Metric | Count |",
        "|---|---:|",
        f"| Source rows | {summary['expected_total']} |",
        f"| Created (`new: true`) | {summary['created']} |",
        f"| Updated (`new: false`, idempotent) | {summary['updated']} |",
        f"| Failed records | {summary['failed']} |",
        f"| Verified landed in HubSpot | {summary['verified_total'] if summary['verified_total'] is not None else 'n/a (dry-run)'} |",
        "",
    ]

    if summary["expected_statuses"]:
        lines.extend(
            [
                "## Post-Load Status Reconciliation",
                "",
                "| Status | Expected | HubSpot Verified | Result |",
                "|---|---:|---:|---|",
            ]
        )
        for status_value, expected in sorted(summary["expected_statuses"].items()):
            actual = summary["verified_statuses"].get(status_value)
            if actual is None:
                result = "DRY-RUN"
                actual_str = "n/a"
            else:
                result = "PASS" if actual == expected else "FAIL"
                actual_str = str(actual)
            lines.append(f"| `{status_value}` | {expected} | {actual_str} | {result} |")
        lines.append("")

    if summary["failures"]:
        lines.extend(
            [
                "## Failure Details",
                "",
                f"Recorded {len(summary['failures'])} failure(s) in `hubspot_failures.json`.",
                "",
            ]
        )

    lines.append(f"Verdict: {summary['verdict']}")
    if summary.get("note"):
        lines.append("")
        lines.append(summary["note"])
    lines.append("")
    return "\n".join(lines)


def _write_new(path: Path, content: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(content)


def run(
    csv_path: Path,
    output_dir: Path,
    profile: str = "tenants",
    source_tag: str | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    setup_properties: bool = False,
    dry_run: bool = False,
    token: str | None = None,
    transport: Transport = urllib_transport,
    sleep_fn: Callable[[float], None] = time.sleep,
    verify_delay: float = 0.0,
) -> int:
    if not (1 <= batch_size <= MAX_BATCH_SIZE):
        print(f"HubSpot config error: --batch-size must be between 1 and {MAX_BATCH_SIZE}.", file=sys.stderr)
        return 2

    report_path = output_dir / "hubspot_report.md"
    summary_path = output_dir / "hubspot_summary.json"
    failures_path = output_dir / "hubspot_failures.json"

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        print(f"I001: Cannot create output directory {output_dir}: {error}", file=sys.stderr)
        return 2

    existing = [p.name for p in (report_path, summary_path, failures_path) if p.exists()]
    if existing:
        print(
            f"I001: Refusing to overwrite existing output in {output_dir}: {', '.join(existing)}",
            file=sys.stderr,
        )
        return 2

    try:
        content, digest = verify_sidecar(csv_path)
        header, rows = parse_csv_rows(content)
        tag = source_tag or f"cutover-{profile}-{digest[:8]}"
        id_property, upsert_inputs, expected_statuses = build_upsert_inputs(header, rows, profile, tag)
    except HubSpotConfigError as error:
        print(f"HubSpot error: {error}", file=sys.stderr)
        return 2

    resolved_token = token if token is not None else os.environ.get("HUBSPOT_ACCESS_TOKEN", "").strip()
    if not dry_run and not resolved_token:
        print(
            "HubSpot auth error: HUBSPOT_ACCESS_TOKEN is not set. "
            "Export a Private App token from your HubSpot Developer test account, or pass --dry-run.",
            file=sys.stderr,
        )
        return 2

    batches = [upsert_inputs[i : i + batch_size] for i in range(0, len(upsert_inputs), batch_size)]

    if dry_run:
        summary = {
            "mode": "dry-run",
            "profile": profile,
            "source_csv": csv_path.as_posix(),
            "sha256": digest,
            "source_tag": tag,
            "id_property": id_property,
            "batch_size": batch_size,
            "batches_sent": len(batches),
            "expected_total": len(upsert_inputs),
            "created": 0,
            "updated": 0,
            "failed": 0,
            "verified_total": None,
            "expected_statuses": expected_statuses,
            "verified_statuses": {},
            "failures": [],
            "verdict": "DRY-RUN PASS",
            "note": "Checksum verified and HubSpot batch payloads prepared; no HTTP requests sent.",
        }
        try:
            _write_new(report_path, render_report(summary).encode("utf-8"))
            _write_new(summary_path, (json.dumps(summary, indent=2) + "\n").encode("utf-8"))
        except OSError as error:
            print(f"I001: Cannot write report files: {error}", file=sys.stderr)
            return 2
        return 0

    try:
        property_status = {}
        if setup_properties:
            property_status = ensure_properties(transport, resolved_token, profile, sleep_fn=sleep_fn)

        created = 0
        updated = 0
        failures: list[dict] = []

        for batch_index, batch in enumerate(batches, start=1):
            resp = request_with_retry(
                transport,
                "POST",
                "/crm/v3/objects/contacts/batch/upsert",
                resolved_token,
                payload={"inputs": batch},
                sleep_fn=sleep_fn,
            )
            if resp.status in (401, 403):
                raise HubSpotConfigError(
                    f"HubSpot authentication/scope error ({resp.status}): "
                    f"{resp.body.get('message', resp.body)}"
                )
            if resp.status in (200, 201, 207):
                for item in resp.body.get("results", []):
                    if item.get("new") is True:
                        created += 1
                    else:
                        updated += 1
                for err_item in resp.body.get("errors", []):
                    failures.append(
                        {
                            "batch": batch_index,
                            "status": resp.status,
                            "category": err_item.get("category", "API_ERROR"),
                            "message": err_item.get("message", "Unknown batch error"),
                            "context": err_item.get("context", {}),
                        }
                    )
            else:
                failures.append(
                    {
                        "batch": batch_index,
                        "status": resp.status,
                        "category": resp.body.get("category", "HTTP_ERROR"),
                        "message": resp.body.get("message", f"Batch request failed with HTTP {resp.status}"),
                        "batch_size": len(batch),
                    }
                )

        verified_total, verified_statuses = verify_landed_counts(
            transport,
            resolved_token,
            tag,
            len(upsert_inputs),
            expected_statuses,
            sleep_fn=sleep_fn,
            verify_delay=verify_delay,
        )
    except HubSpotConfigError as error:
        print(f"HubSpot error: {error}", file=sys.stderr)
        return 2

    counts_match = (
        len(failures) == 0
        and (created + updated) == len(upsert_inputs)
        and verified_total == len(upsert_inputs)
        and all(verified_statuses.get(k) == v for k, v in expected_statuses.items())
    )

    verdict = "PASS" if counts_match else "FAIL"
    note = ""
    if not counts_match:
        reasons = []
        if failures:
            reasons.append(f"{len(failures)} API failure(s) recorded")
        if verified_total != len(upsert_inputs):
            reasons.append(f"landed count {verified_total} != expected {len(upsert_inputs)}")
        for k, v in expected_statuses.items():
            if verified_statuses.get(k) != v:
                reasons.append(f"status {k!r} landed {verified_statuses.get(k)} != expected {v}")
        note = "Verification failed: " + "; ".join(reasons) + "."

    summary = {
        "mode": "live",
        "profile": profile,
        "source_csv": csv_path.as_posix(),
        "sha256": digest,
        "source_tag": tag,
        "id_property": id_property,
        "batch_size": batch_size,
        "batches_sent": len(batches),
        "expected_total": len(upsert_inputs),
        "created": created,
        "updated": updated,
        "failed": len(failures),
        "verified_total": verified_total,
        "expected_statuses": expected_statuses,
        "verified_statuses": verified_statuses,
        "property_setup": property_status,
        "failures": failures,
        "verdict": verdict,
        "note": note,
    }

    try:
        _write_new(report_path, render_report(summary).encode("utf-8"))
        _write_new(summary_path, (json.dumps(summary, indent=2) + "\n").encode("utf-8"))
        if failures:
            _write_new(failures_path, (json.dumps(failures, indent=2) + "\n").encode("utf-8"))
    except OSError as error:
        print(f"I001: Cannot write report files: {error}", file=sys.stderr)
        return 2

    if not counts_match:
        print(f"HubSpot load FAIL: {note} See {report_path}.", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path, help="Validated CSV file; its .sha256 sidecar must sit next to it.")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for hubspot_report.md and summary JSON.")
    parser.add_argument("--profile", choices=["tenants", "intake"], default="tenants", help="Input CSV schema profile.")
    parser.add_argument("--source-tag", help="Batch tag stored on cutover_source_tag for post-load verification.")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="Records per HubSpot batch upsert (1-100).")
    parser.add_argument("--setup-properties", action="store_true", help="Create custom HubSpot contact properties idempotently first.")
    parser.add_argument("--dry-run", action="store_true", help="Verify checksum and build payloads without calling HubSpot.")
    parser.add_argument("--verify-delay", type=float, default=2.0, help="Seconds to wait before HubSpot search count check (live mode).")
    args = parser.parse_args(argv)

    return run(
        csv_path=args.csv_path,
        output_dir=args.out,
        profile=args.profile,
        source_tag=args.source_tag,
        batch_size=args.batch_size,
        setup_properties=args.setup_properties,
        dry_run=args.dry_run,
        verify_delay=0.0 if args.dry_run else args.verify_delay,
    )


if __name__ == "__main__":
    sys.exit(main())
