"""Sync verbatim Cutover assets into demo/assets/ and precompute exact validate.py runs.

Keeps byte-for-byte parity between Cutover's real `validate.py`, sample CSVs,
and `demo/assets/`. Also generates `demo/assets/precomputed.json` by invoking the
real `validate._validate()` function across every rule-toggle combination (2^4 = 16)
for both committed synthetic AppFolio-style tenant exports.

Usage:
  python demo/build_demo_assets.py          # Sync files and regenerate precomputed.json
  python demo/build_demo_assets.py --check  # Verify parity without writing (for CI/review)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import itertools
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path


DEMO_DIR = Path(__file__).resolve().parent
REPO_ROOT = DEMO_DIR.parent
ASSETS_DIR = DEMO_DIR / "assets"

SYNC_PAIRS = [
    (REPO_ROOT / "validate.py", ASSETS_DIR / "validate.py"),
    (REPO_ROOT / "rules" / "tenants.yaml", ASSETS_DIR / "tenants.yaml"),
    (REPO_ROOT / "data" / "examples" / "tenants_appfolio_200.csv", ASSETS_DIR / "tenants_appfolio_200.csv"),
    (
        REPO_ROOT / "data" / "examples" / "tenants_appfolio_200_reviewed.csv",
        ASSETS_DIR / "tenants_appfolio_200_reviewed.csv",
    ),
]

# Core modules validate.py imports; synced and loaded into Pyodide when present.
OPTIONAL_PY_MODULES = [
    "approval.py",
    "scorecard.py",
]


def active_sync_pairs() -> list[tuple[Path, Path]]:
    pairs = list(SYNC_PAIRS)
    for mod in OPTIONAL_PY_MODULES:
        src = REPO_ROOT / mod
        if src.is_file():
            pairs.append((src, ASSETS_DIR / mod))
    return pairs

# Fixed reference run date matching the committed dataset snapshot so precomputed
# D002 checks are deterministic; Pyodide uses the browser's live local date (or same date).
REFERENCE_DATE = date(2026, 11, 25)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_precomputed() -> dict:
    sys.path.insert(0, str(REPO_ROOT))
    import validate  # noqa: PLC0415

    datasets = {
        "messy": {
            "label": "Messy Synthetic Export (AppFolio-style, 200 rows)",
            "filename": "tenants_appfolio_200.csv",
            "path": REPO_ROOT / "data" / "examples" / "tenants_appfolio_200.csv",
        },
        "reviewed": {
            "label": "Reviewed Synthetic Export (AppFolio-style, 200 rows)",
            "filename": "tenants_appfolio_200_reviewed.csv",
            "path": REPO_ROOT / "data" / "examples" / "tenants_appfolio_200_reviewed.csv",
        },
    }

    output: dict = {
        "engine": "Cutover validate.py (real Python output)",
        "reference_date": REFERENCE_DATE.isoformat(),
        # Hash with LF line endings so the value is the same on every checkout (Windows git may write CRLF).
        "validate_sha256": sha256_bytes((REPO_ROOT / "validate.py").read_bytes().replace(b"\r\n", b"\n")),
        "python_modules": ["validate.py"] + [m for m in OPTIONAL_PY_MODULES if (REPO_ROOT / m).is_file()],
        "datasets": {},
        "runs": {},
    }

    for key, info in datasets.items():
        raw = info["path"].read_bytes()
        text = raw.decode("utf-8")
        rows = list(csv.DictReader(io.StringIO(text, newline="")))
        status_counts = Counter(r["status"] for r in rows)
        output["datasets"][key] = {
            "label": info["label"],
            "filename": info["filename"],
            "row_count": len(rows),
            "sha256": sha256_bytes(raw),
            "status_counts": dict(sorted(status_counts.items())),
        }

        runs_for_dataset = {}
        for req_on, date_on, enum_on, uniq_on in itertools.product([True, False], repeat=4):
            combo_key = f"R{int(req_on)}_D{int(date_on)}_E{int(enum_on)}_U{int(uniq_on)}"
            rules = validate.Rules(
                header=["unit", "name", "move_in_date", "status"],
                required=["unit", "name"] if req_on else [],
                dates=[validate.DateRule("move_in_date", "today")] if date_on else [],
                enums=[validate.EnumRule("status", ["active", "notice", "vacant"])] if enum_on else [],
                unique=[["unit", "name"]] if uniq_on else [],
                encoding="utf-8-no-bom",
            )
            rejections = validate._validate(raw, REFERENCE_DATE, rules)
            by_rule = Counter(r.rule for r in rejections)
            fault_rows = {r.row for r in rejections if r.row > 0}
            exit_code = 1 if rejections else 0
            runs_for_dataset[combo_key] = {
                "exit_code": exit_code,
                "verdict": "PASS" if exit_code == 0 else "REJECT",
                "reject_count": len(rejections),
                "affected_rows": len(fault_rows),
                "valid_row_rate": round(((len(rows) - len(fault_rows)) / len(rows)) * 100, 1) if rows else 0.0,
                "sha256_emitted": sha256_bytes(raw) if exit_code == 0 else None,
                "by_rule": dict(sorted(by_rule.items())),
                "rejections": [{"row": r.row, "rule": r.rule, "why": r.why} for r in rejections],
            }
        output["runs"][key] = runs_for_dataset

    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify demo/assets/ parity without modifying files.")
    args = parser.parse_args(argv)

    precomputed_bytes = (json.dumps(build_precomputed(), indent=2) + "\n").encode("utf-8")
    precomputed_path = ASSETS_DIR / "precomputed.json"

    pairs = active_sync_pairs()
    if args.check:
        mismatches = []
        for src, dst in pairs:
            if not dst.is_file() or src.read_bytes() != dst.read_bytes():
                mismatches.append(f"{dst.relative_to(REPO_ROOT)} != {src.relative_to(REPO_ROOT)}")
        if not precomputed_path.is_file() or precomputed_path.read_bytes() != precomputed_bytes:
            mismatches.append(f"{precomputed_path.relative_to(REPO_ROOT)} is out of sync with validate.py")
        if mismatches:
            print("Demo asset check FAILED:\n  - " + "\n  - ".join(mismatches), file=sys.stderr)
            return 1
        print("Demo asset check PASS: verbatim validate.py, helper modules, CSVs, YAML, and precomputed.json match 100%.")
        return 0

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    for src, dst in pairs:
        dst.write_bytes(src.read_bytes())
    precomputed_path.write_bytes(precomputed_bytes)
    print(f"Synced {len(pairs)} verbatim files and generated {precomputed_path.relative_to(REPO_ROOT)}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
