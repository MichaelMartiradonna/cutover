"""The approval gate for rules and mapping files that a model drafted.

A drafted file carries an `approval:` block from the moment it is written:

    approval:
      drafted_by: qwen2.5:7b (Ollama, local)
      drafted_on: '2026-11-25'
      approved: false
      approved_by: ''
      approved_on: ''
      content_sha256: ''

validate.py, map.py and reconcile.py call approved_content() on every rules or mapping
document they load. A document with no approval block was written by a person and passes
through unchanged. A document with one is refused unless a named person approved it AND
the SHA-256 of its content still equals the hash recorded at approval. Change one rule
after approving and the file is refused again until someone re-approves it.

The hash covers the meaning of the file, not its layout: the parsed content without the
approval block, as canonical JSON. Comments, spacing and key order can change freely;
any changed value, column or rule cannot.
"""

import hashlib
import json
import re
from datetime import date


APPROVAL_KEY = "approval"
APPROVAL_FIELDS = {"drafted_by", "drafted_on", "approved", "approved_by", "approved_on", "content_sha256"}
HEX64 = re.compile(r"[0-9a-f]{64}")


class ApprovalError(ValueError):
    """A drafted file is unapproved, changed after approval, or has a malformed approval block."""


def content_of(document: dict) -> dict:
    return {key: value for key, value in document.items() if key != APPROVAL_KEY}


def content_hash(document: dict) -> str:
    """SHA-256 of the document's content (approval block excluded) as canonical JSON."""
    canonical = json.dumps(content_of(document), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_date(value: object) -> bool:
    if isinstance(value, date):
        return True
    try:
        date.fromisoformat(str(value))
    except ValueError:
        return False
    return True


def read_block(document: dict) -> dict:
    """Return the approval block after checking its shape; raise ApprovalError if it is malformed."""
    block = document[APPROVAL_KEY]
    if not isinstance(block, dict):
        raise ApprovalError("approval must be a block with keys " + ", ".join(sorted(APPROVAL_FIELDS)) + ".")
    unknown, missing = set(block) - APPROVAL_FIELDS, APPROVAL_FIELDS - set(block)
    if unknown:
        raise ApprovalError(f"approval has unknown key(s): {', '.join(sorted(map(str, unknown)))}.")
    if missing:
        raise ApprovalError(f"approval is missing key(s): {', '.join(sorted(missing))}.")
    if not isinstance(block["approved"], bool):
        raise ApprovalError("approval.approved must be true or false.")
    return block


def approved_content(document: object) -> object:
    """Return the document ready to parse, or raise ApprovalError if it is a draft that may not run."""
    if not isinstance(document, dict) or APPROVAL_KEY not in document:
        return document  # Written by a person; nothing to check.
    block = read_block(document)
    drafted_by = str(block["drafted_by"] or "a model")
    if block["approved"] is not True:
        raise ApprovalError(
            f"This file was drafted by {drafted_by} and no person has approved it. "
            "Review every line, edit anything that is wrong, then approve it with: "
            'python -m ai.approve FILE --by "Your Name"'
        )
    if not str(block["approved_by"] or "").strip():
        raise ApprovalError("approval.approved is true but approved_by is blank; approve it again with python -m ai.approve.")
    if not _is_date(block["approved_on"]):
        raise ApprovalError("approval.approved_on must be a YYYY-MM-DD date; approve it again with python -m ai.approve.")
    recorded = str(block["content_sha256"] or "")
    if not HEX64.fullmatch(recorded):
        raise ApprovalError("approval.content_sha256 is not a SHA-256 value; approve it again with python -m ai.approve.")
    actual = content_hash(document)
    if actual != recorded:
        raise ApprovalError(
            f"This file changed after {block['approved_by']} approved it on {block['approved_on']} "
            f"(approved content {recorded[:12]}..., current content {actual[:12]}...). "
            "Review the change, then approve it again."
        )
    return content_of(document)
