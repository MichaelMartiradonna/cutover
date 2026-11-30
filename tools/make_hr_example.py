"""Generate the synthetic hospital-style HR/staffing export used by the AI-in-a-box example.

Seeded and deterministic: the same seed always produces the same bytes. Every name,
employee number and note is invented. Surnames are deliberately unreal
(Placeholder, Notreal, Fakeworth...) so nobody mistakes a row for a real person.
Nothing here is, or is derived from, real employee or patient data.

The export imitates what a legacy HR or staffing system hands over: terse column
names, "Last, First" names that need CSV quoting, a free-text notes column, and
licence-expiry dates that are legitimately in the future.

It ships in two forms:

- `hr_staffing_120.csv`           the raw export with 10 deliberate faults
- `hr_staffing_120_reviewed.csv`  the same 120 rows after a (pretend) human review
                                  replaced every faulty value with its pre-fault value

Deliberate faults in the raw file (record numbers are CSV records; the header is 1):

    record 9    blank EmpNo
    record 18   blank Emp Name
    record 27   Hire Dt in US format 03/14/2019
    record 36   impossible Hire Dt 2021-02-30
    record 45   future Hire Dt 2099-07-01
    record 54   Emp Status "active" (lower case)
    record 63   Emp Status "LOA" (not a status the system uses)
    record 72   EmpNo repeated from record 71
    record 81   Emp Name written without quotes, so the record has 11 fields
    record 90   blank Dept

Which of these Cutover reports depends on the rules a person approves. The reject
counts for the approved example rules are documented in ai/README.md.

Usage (from the repository root):

    python tools/make_hr_example.py              # refuses to overwrite existing files
    python tools/make_hr_example.py --overwrite  # regenerate in place
"""

import argparse
import csv
import io
import random
import sys
from datetime import date, timedelta
from pathlib import Path


SEED = 20261125
ROWS = 120
OUT = Path(__file__).resolve().parents[1] / "data" / "examples"
HEADER = ["EmpNo", "Emp Name", "Dept", "Job Code", "Hire Dt", "Emp Status", "FTE", "Shift", "License Exp", "Badge Notes"]

FIRST_NAMES = ["Avery", "Jordan", "Riley", "Casey", "Morgan", "Quinn", "Taylor", "Drew", "Jamie", "Reese",
               "Skyler", "Rowan", "Parker", "Emerson", "Hayden", "Sawyer", "Finley", "Kendall", "Logan", "Blair"]
LAST_NAMES = ["Placeholder", "Notreal", "Fakeworth", "Sampleton", "Mockridge", "Testcase", "Dummyfield",
              "Fictionson", "Inventa", "Pretendale", "Madeupton", "Stubbsworth"]
# Department -> job codes that work there. Licensed roles carry a licence-expiry date.
DEPARTMENTS = {
    "ICU": ["RN-II", "RN-III", "CNA"],
    "Emergency": ["RN-II", "RN-III", "CNA", "RT"],
    "Med-Surg": ["RN-II", "CNA"],
    "Pediatrics": ["RN-II", "RN-III", "CNA"],
    "Respiratory": ["RT"],
    "Pharmacy": ["PHARM-TECH"],
    "Environmental Services": ["EVS-1"],
}
LICENSED = {"RN-II", "RN-III", "CNA", "RT", "PHARM-TECH"}
STATUSES = ["Active"] * 14 + ["Per Diem"] * 3 + ["Leave"] * 2 + ["Terminated"] * 1
SHIFTS = ["Day", "Day", "Evening", "Night"]
NOTES = ["temp badge issued", "badge reprinted", "parking pass only", "needs ID photo retake"]


def _date_between(rng: random.Random, first: date, last: date) -> str:
    return (first + timedelta(days=rng.randrange((last - first).days + 1))).isoformat()


def _row(rng: random.Random, number: int, name: str) -> list[str]:
    department = rng.choice(sorted(DEPARTMENTS))
    job = rng.choice(DEPARTMENTS[department])
    status = rng.choice(STATUSES)
    fte = "0.0" if status == "Per Diem" else rng.choice(["1.0", "1.0", "0.9", "0.6"])
    licence = _date_between(rng, date(2027, 1, 1), date(2029, 12, 31)) if job in LICENSED else ""
    note = rng.choice(NOTES) if rng.random() < 0.12 else ""
    return [f"E{number:05d}", name, department, job, _date_between(rng, date(2008, 1, 1), date(2026, 6, 30)),
            status, fte, rng.choice(SHIFTS), licence, note]


def _csv_line(fields: list[str]) -> str:
    buffer = io.StringIO(newline="")
    csv.writer(buffer, lineterminator="\n").writerow(fields)
    return buffer.getvalue()


def hr_staffing(rng: random.Random) -> tuple[bytes, bytes]:
    names = [f"{last}, {first}" for last in LAST_NAMES for first in FIRST_NAMES]
    rng.shuffle(names)
    rows = [_row(rng, 10001 + index, names[index]) for index in range(ROWS)]
    reviewed = [_csv_line(row) for row in rows]

    raw_rows = [list(row) for row in rows]
    column = {name: position for position, name in enumerate(HEADER)}

    def fault(record: int, field: str, value: str) -> None:
        raw_rows[record - 2][column[field]] = value

    fault(9, "EmpNo", "")
    fault(18, "Emp Name", "")
    fault(27, "Hire Dt", "03/14/2019")
    fault(36, "Hire Dt", "2021-02-30")
    fault(45, "Hire Dt", "2099-07-01")
    fault(54, "Emp Status", "active")
    fault(63, "Emp Status", "LOA")
    fault(72, "EmpNo", raw_rows[71 - 2][column["EmpNo"]])
    fault(90, "Dept", "")
    raw = [_csv_line(row) for row in raw_rows]
    # Record 81: the name written without quotes, as a careless export would, so its comma splits the field.
    raw[81 - 2] = ",".join(raw_rows[81 - 2]) + "\n"

    header = _csv_line(HEADER)
    return (header + "".join(raw)).encode("utf-8"), (header + "".join(reviewed)).encode("utf-8")


def generate(seed: int = SEED) -> dict[str, bytes]:
    raw, reviewed = hr_staffing(random.Random(seed))
    return {"hr_staffing_120.csv": raw, "hr_staffing_120_reviewed.csv": reviewed}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the synthetic HR/staffing example CSVs.")
    parser.add_argument("--out", type=Path, default=OUT, help="Folder to write into (default: data/examples).")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing files; otherwise refuse.")
    args = parser.parse_args(argv)
    files = generate()
    existing = [name for name in files if (args.out / name).exists()]
    if existing and not args.overwrite:
        print(f"Refusing to overwrite existing file(s) in {args.out}: {', '.join(existing)} (use --overwrite).",
              file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (args.out / name).write_bytes(content)
    return 0


if __name__ == "__main__":
    sys.exit(main())
