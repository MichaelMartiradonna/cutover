"""Approve a drafted rules or mapping file after reviewing it.

    python -m ai.approve FILE --by "Your Name"

Run this only after reading every line of FILE and fixing anything wrong. It refuses a file
that has no approval block (a hand-written file needs no approval), and a draft that Cutover
could not use (a broken rule, an unmapped column). Otherwise it records your name, today's
date and the SHA-256 of the file's content in the approval block. From then on validate.py,
map.py and reconcile.py accept the file, until any rule or column in it changes.

Only the approval block is rewritten; your comments and layout stay as they are.
"""

import argparse
import re
import sys
from datetime import date
from pathlib import Path

import yaml

import approval
import map as cutover_map
import validate


# The approval block as the drafter writes it: "approval:" then its indented lines.
BLOCK = re.compile(r"^approval:[ \t]*\n(?:[ \t]+\S.*\n)+", re.MULTILINE)


class ApproveError(RuntimeError):
    pass


def check_usable(content: dict) -> str:
    """Parse the content with the pipeline's own parsers. Return 'rules' or 'mapping'."""
    try:
        if "header" in content:
            validate.parse_rules(content)
            return "rules"
        if "source_header" in content:
            problems = cutover_map.mapping_problems(cutover_map.parse_mapping(content))
            if problems:
                raise ApproveError("Cutover would refuse this mapping: " + " ".join(why for _, _, why in problems))
            return "mapping"
    except validate.RulesError as error:
        raise ApproveError(f"Cutover would refuse this file: {error}") from error
    raise ApproveError("This is neither a rules file (no header key) nor a mapping file (no source_header key).")


def approve(path: Path, by: str, today: date) -> str:
    """Record the approval in place and return a one-line summary."""
    if not by.strip():
        raise ApproveError("--by must name the person approving.")
    text = path.read_text(encoding="utf-8")
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ApproveError(f"Cannot parse {path}: {error}") from error
    if not isinstance(document, dict) or approval.APPROVAL_KEY not in document:
        raise ApproveError(f"{path} has no approval block, so it is not a draft. Hand-written files need no approval.")
    try:
        block = approval.read_block(document)
    except approval.ApprovalError as error:
        raise ApproveError(str(error)) from error
    kind = check_usable(approval.content_of(document))
    digest = approval.content_hash(document)

    new_block = yaml.safe_dump({"approval": {
        "drafted_by": block["drafted_by"], "drafted_on": str(block["drafted_on"]), "approved": True,
        "approved_by": " ".join(by.split()), "approved_on": today.isoformat(), "content_sha256": digest,
    }}, sort_keys=False, default_flow_style=False, allow_unicode=True)
    updated, count = BLOCK.subn(lambda _: new_block, text, count=1)
    if count != 1:
        raise ApproveError(f"Cannot find the approval block in {path} in the form the drafter writes it "
                           "(an 'approval:' line followed by indented lines).")

    # Prove the rewritten file now passes the gate before saving it.
    try:
        approval.approved_content(yaml.safe_load(updated))
    except (approval.ApprovalError, yaml.YAMLError) as error:
        raise ApproveError(f"The approved file would not pass the gate: {error}") from error
    temporary = path.with_name(path.name + ".approving")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(updated)
    temporary.replace(path)
    return f"Approved {kind} file {path.name} by {' '.join(by.split())} on {today.isoformat()} (content SHA-256 {digest})."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Approve a drafted Cutover rules or mapping file after review.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--by", required=True, help="Name of the person approving.")
    args = parser.parse_args(argv)
    try:
        print(approve(args.file, args.by, date.today()))
    except (ApproveError, OSError, UnicodeError) as error:
        print(f"Not approved: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
