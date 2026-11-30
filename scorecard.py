"""Migration readiness scorecard: one self-contained HTML page that summarizes a validation run.

validate.py calls render() when it is given --report-html. The page is for the customer:
how many records passed, which faults block the handoff (grouped by rule), the SHA-256 of
every file involved, and a sign-off block. It is a summary of the run, never an approval
by itself: a rejected run produces a page that says "Not ready" and cannot be signed as
ready.
"""

import hashlib
from html import escape
from typing import NamedTuple


# Plain-English meaning of each rule ID that validate.py can report.
RULE_NAMES = {
    "F001": "File format: UTF-8 without BOM, standard quoting, and the exact agreed header",
    "F002": "The file has at least one data record",
    "F003": "Each record has exactly as many fields as the header",
    "R001": "Required field is not blank",
    "D001": "Date is a real calendar date written as YYYY-MM-DD",
    "D002": "Date is not later than the run date",
    "E001": "Value is one of the agreed allowed values",
    "U001": "No two records share the same unique key",
    "I001": "The file could be read and the outputs written",
}

# How many record numbers to list per rule, and how many fault rows to show in full.
RECORDS_PER_RULE = 15
FAULT_ROWS_SHOWN = 200


class Fault(NamedTuple):
    row: int
    rule: str
    why: str


class ManifestFile(NamedTuple):
    name: str
    role: str
    content: bytes


class Scorecard(NamedTuple):
    source_name: str
    rules_name: str
    run_name: str
    run_date: str
    record_count: int | None  # None when a file-level fault stopped the count
    faults: list[Fault]
    files: list[ManifestFile]


def valid_row_rate(record_count: int | None, faults: list[Fault]) -> tuple[int | None, str]:
    """Return (valid records, rate text). A file-level fault (row 0) means rows were not measured."""
    if record_count is None or any(fault.row == 0 for fault in faults):
        return None, "not measured"
    if record_count == 0:
        return 0, "no records"
    valid = record_count - len({fault.row for fault in faults})
    # Round down, so a file with even one bad record never shows 100.0%.
    tenths = valid * 1000 // record_count
    return valid, f"{tenths // 10}.{tenths % 10}%"


def _faults_by_rule(faults: list[Fault]) -> list[tuple[str, list[Fault]]]:
    groups: dict[str, list[Fault]] = {}
    for fault in faults:
        groups.setdefault(fault.rule, []).append(fault)
    # Most faults first; ties in rule-ID order, so the page is the same every run.
    return sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))


def _record_list(faults: list[Fault]) -> str:
    rows = sorted({fault.row for fault in faults})
    shown = ", ".join("file" if row == 0 else str(row) for row in rows[:RECORDS_PER_RULE])
    if len(rows) > RECORDS_PER_RULE:
        shown += f", and {len(rows) - RECORDS_PER_RULE} more"
    return shown


def _tile(label: str, value: str, note: str = "") -> str:
    note_html = f'<span class="tile-note">{escape(note)}</span>' if note else ""
    return f'<div class="tile"><span class="tile-label">{escape(label)}</span><span class="tile-value">{escape(value)}</span>{note_html}</div>'


def _signature_lines(fields: list[str]) -> str:
    return "".join(f'<div class="sign-line"><span>{escape(field)}</span></div>' for field in fields)


STYLE = """
:root { color-scheme: light; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; color: #20332d; background: #f5f6f2; }
body { margin: 0; padding: 40px 24px; }
main { max-width: 1000px; margin: auto; background: #fcfcfb; padding: 36px 40px; border: 1px solid #dce2dc; }
header { border-bottom: 2px solid #315c48; padding-bottom: 18px; }
.eyebrow { text-transform: uppercase; letter-spacing: .1em; font-size: 12px; color: #496252; margin: 0 0 6px; }
h1 { font-size: 28px; margin: 0 0 10px; font-weight: 650; overflow-wrap: anywhere; }
h2 { font-size: 18px; margin: 0 0 12px; }
p { line-height: 1.55; margin: 0 0 10px; }
.meta { display: flex; flex-wrap: wrap; gap: 6px 24px; font-size: 14px; color: #536159; }
.meta b { color: #20332d; font-weight: 600; }
.code { font-family: ui-monospace, Consolas, monospace; font-size: 12.5px; overflow-wrap: anywhere; }
section { padding: 22px 0; border-bottom: 1px solid #ccd5cd; }
section:last-of-type { border-bottom: 0; }
.verdict { margin: 22px 0 4px; padding: 16px 18px; border: 1px solid #dce2dc; border-left: 6px solid; background: #fff; display: flex; gap: 14px; align-items: flex-start; }
.verdict.ready { border-left-color: #0ca30c; }
.verdict.blocked { border-left-color: #d03b3b; }
.verdict .icon { font-size: 22px; line-height: 1.2; font-weight: 700; }
.verdict.ready .icon { color: #0ca30c; }
.verdict.blocked .icon { color: #d03b3b; }
.verdict-title { font-size: 19px; font-weight: 650; margin: 0 0 4px; }
.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.tile { background: #fff; border: 1px solid #dce2dc; padding: 14px 16px; display: flex; flex-direction: column; gap: 4px; }
.tile-label { font-size: 13px; color: #536159; }
.tile-value { font-size: 28px; font-weight: 650; font-variant-numeric: tabular-nums; }
.tile-note { font-size: 12px; color: #536159; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; background: #fff; text-align: left; font-size: 14px; }
th { background: #e5ece5; font-size: 13px; font-weight: 600; }
th, td { padding: 10px 12px; border-bottom: 1px solid #dce2dc; vertical-align: top; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
.note { color: #536159; font-size: 13.5px; }
.sign { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px 32px; margin-top: 14px; }
.sign-line { border-bottom: 1px solid #20332d; height: 40px; display: flex; align-items: flex-end; }
.sign-line span { font-size: 12px; color: #536159; transform: translateY(18px); }
.sign-block { margin-top: 18px; padding-bottom: 18px; }
.sign-block h3 { font-size: 15px; margin: 0 0 4px; }
footer { margin-top: 24px; font-size: 12.5px; color: #536159; }
@media (max-width: 700px) { main { padding: 24px 18px; } .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); } .sign { grid-template-columns: 1fr; } }
@media print { :root, body { background: #fff; } body { padding: 0; } main { border: 0; padding: 0; } section, .verdict, table { break-inside: avoid; } }
"""


def render(card: Scorecard) -> bytes:
    """Build the scorecard page. Every value from a file or rules set is HTML-escaped."""
    ready = not card.faults
    valid, rate = valid_row_rate(card.record_count, card.faults)
    fault_records = len({fault.row for fault in card.faults})
    records_text = "unknown" if card.record_count is None else f"{card.record_count:,}"
    valid_text = "unknown" if valid is None else f"{valid:,}"

    page = [
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>Readiness scorecard | {escape(card.source_name)}</title>",
        f"<style>{STYLE}</style></head><body><main>",
        '<header><p class="eyebrow">Cutover · Migration readiness scorecard</p>',
        f"<h1>{escape(card.source_name)}</h1>",
        '<div class="meta">',
        f"<span>Run date <b>{escape(card.run_date)}</b></span>",
        f'<span>Rules <b class="code">{escape(card.rules_name)}</b></span>',
        f'<span>Run directory <b class="code">{escape(card.run_name)}</b></span>',
        "</div></header>",
    ]

    if ready:
        page.append(
            '<div class="verdict ready" role="status"><span class="icon" aria-hidden="true">&#10003;</span><div>'
            '<p class="verdict-title">Ready for mapping</p>'
            "<p>Every record passed every agreed rule. The clean file and its checksum were written, "
            "unchanged from the source.</p></div></div>"
        )
    else:
        page.append(
            '<div class="verdict blocked" role="status"><span class="icon" aria-hidden="true">&#10005;</span><div>'
            '<p class="verdict-title">Not ready: the handoff is blocked</p>'
            f"<p>{len(card.faults):,} fault{'s' if len(card.faults) != 1 else ''} in "
            f"{'the file itself' if valid is None else f'{fault_records:,} record' + ('s' if fault_records != 1 else '')}. "
            "Every fault blocks the whole file, so no clean file was written, not even for the records that passed. "
            "Fix each fault in a reviewed copy of the export and run validation again.</p></div></div>"
        )

    page.append('<section aria-labelledby="summary"><h2 id="summary">Summary</h2><div class="tiles">')
    page.append(_tile("Data records", records_text))
    page.append(_tile("Valid records", valid_text, "no fault on any rule"))
    page.append(_tile("Valid-row rate", rate, "rounded down"))
    page.append(_tile("Blocking faults", f"{len(card.faults):,}", "each one blocks the file" if card.faults else ""))
    page.append("</div></section>")

    page.append('<section aria-labelledby="by-rule"><h2 id="by-rule">Blocking faults by rule</h2>')
    if ready:
        page.append('<p class="note">None. Every rule passed.</p>')
    else:
        page.append('<div class="table-wrap"><table><thead><tr><th scope="col">Rule</th><th scope="col">What it checks</th>'
                    '<th scope="col" class="num">Faults</th><th scope="col">CSV records</th></tr></thead><tbody>')
        for rule, group in _faults_by_rule(card.faults):
            page.append(
                f'<tr><td class="code">{escape(rule)}</td><td>{escape(RULE_NAMES.get(rule, "Other check"))}</td>'
                f'<td class="num">{len(group):,}</td><td>{escape(_record_list(group))}</td></tr>'
            )
        page.append("</tbody></table></div>")
        page.append('<p class="note">Record numbers are CSV records: the header is record 1, the first data row is record 2. '
                    '"file" means a fault in the file as a whole.</p>')
    page.append("</section>")

    if not ready:
        page.append('<section aria-labelledby="faults"><h2 id="faults">Every fault</h2>')
        page.append('<div class="table-wrap"><table><thead><tr><th scope="col" class="num">Record</th>'
                    '<th scope="col">Rule</th><th scope="col">Why</th></tr></thead><tbody>')
        for fault in card.faults[:FAULT_ROWS_SHOWN]:
            page.append(f'<tr><td class="num">{"file" if fault.row == 0 else fault.row}</td>'
                        f'<td class="code">{escape(fault.rule)}</td><td>{escape(fault.why)}</td></tr>')
        page.append("</tbody></table></div>")
        if len(card.faults) > FAULT_ROWS_SHOWN:
            page.append(f'<p class="note">First {FAULT_ROWS_SHOWN} of {len(card.faults):,} shown. '
                        "The full list is in rejects.csv (listed in the manifest below).</p>")
        page.append("</section>")

    page.append('<section aria-labelledby="manifest"><h2 id="manifest">SHA-256 manifest</h2>')
    page.append("<p>The exact bytes this run read and wrote. If any file's hash differs later, it is not the file this page describes.</p>")
    page.append('<div class="table-wrap"><table><thead><tr><th scope="col">File</th><th scope="col">Role</th>'
                '<th scope="col" class="num">Bytes</th><th scope="col">SHA-256</th></tr></thead><tbody>')
    for item in card.files:
        page.append(
            f'<tr><td class="code">{escape(item.name)}</td><td>{escape(item.role)}</td>'
            f'<td class="num">{len(item.content):,}</td><td class="code">{hashlib.sha256(item.content).hexdigest()}</td></tr>'
        )
    page.append("</tbody></table></div>")
    page.append('<p class="note">To check a file yourself in PowerShell: <span class="code">Get-FileHash -Algorithm SHA256 FILE</span>. '
                "This page cannot list its own hash; record it separately if you file it.</p></section>")

    page.append('<section aria-labelledby="signoff"><h2 id="signoff">Sign-off</h2>')
    if ready:
        page.append("<p>Signing confirms that the rules above are the ones the customer agreed to and that this file may go on "
                    "to mapping and reconciliation. It is not go-live approval: that needs every later stage to pass and the "
                    "sign-off in RUNBOOK.md.</p>")
        page.append('<div class="sign-block"><h3>Customer: approved to proceed to mapping</h3>'
                    f'<div class="sign">{_signature_lines(["Name", "Role", "Signature", "Date"])}</div></div>')
    else:
        page.append("<p>This run cannot be approved. Signing below only confirms that the customer received the fault list "
                    "and will supply corrections.</p>")
        page.append('<div class="sign-block"><h3>Customer: fault list received</h3>'
                    f'<div class="sign">{_signature_lines(["Name", "Role", "Signature", "Date"])}</div></div>')
    page.append('<div class="sign-block"><h3>Implementation lead</h3>'
                f'<div class="sign">{_signature_lines(["Name", "Signature", "Date", "Next step agreed"])}</div></div>')
    page.append("</section>")

    page.append("<footer>Generated by Cutover's validate.py. This scorecard covers the validation stage only. "
                "It summarizes rejects.csv and never overrides it.</footer></main></body></html>\n")
    return "\n".join(page).encode("utf-8")
