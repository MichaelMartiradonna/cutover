"""Build the column profile a model is allowed to see. It describes columns, never records.

For each column the profile holds: its name, how many values are blank, how many are
distinct, whether every value is distinct, and the shape of the values (date, number,
code, text). Actual values appear only for a short repeated list, such as a status or
department column: at most 12 distinct values, each used about five times or more on
average. A name, an ID, a date or a free-text note is never copied into the profile.
"""

import csv
import io
import re
from collections import Counter


MAX_LISTED_VALUES = 12
MIN_AVERAGE_REPEATS = 5

SHAPES = [
    ("date YYYY-MM-DD", re.compile(r"\d{4}-\d{2}-\d{2}")),
    ("date with slashes", re.compile(r"\d{1,2}/\d{1,2}/\d{2,4}")),
    ("whole number", re.compile(r"-?\d+")),
    ("decimal number", re.compile(r"-?\d+\.\d+")),
    ("code (letters and digits)", re.compile(r"[A-Za-z]{1,4}[-_]?\d+")),
]


def shape_of(value: str) -> str:
    for name, pattern in SHAPES:
        if pattern.fullmatch(value):
            return name
    return "text"


def build(source_bytes: bytes, file_name: str) -> dict:
    """Profile a CSV export. Records with the wrong number of fields are counted, not profiled."""
    text = source_bytes.decode("utf-8-sig")
    records = list(csv.reader(io.StringIO(text, newline="")))
    header, data = records[0], records[1:]
    well_formed = [row for row in data if len(row) == len(header)]
    columns = []
    for position, name in enumerate(header):
        values = [row[position] for row in well_formed]
        filled = [value for value in values if value.strip()]
        counts = Counter(filled)
        column = {
            "name": name,
            "blank_values": len(values) - len(filled),
            "distinct_values": len(counts),
            "every_value_distinct": bool(filled) and len(counts) == len(filled),
            "value_shapes": dict(Counter(shape_of(value) for value in filled).most_common()),
        }
        if counts and len(counts) <= MAX_LISTED_VALUES and len(counts) * MIN_AVERAGE_REPEATS <= len(filled):
            column["listed_values"] = dict(counts.most_common())
        columns.append(column)
    return {
        "file": file_name,
        "data_records": len(data),
        "records_with_wrong_field_count": len(data) - len(well_formed),
        "columns": columns,
    }
