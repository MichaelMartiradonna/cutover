"""Ask a local model to draft a Cutover rules file and mapping file for a messy export.

    python -m ai.draft SOURCE.csv --target ai/targets/<layout>.yaml --name NAME --out NEW_DIRECTORY
                       [--model qwen2.5:7b] [--record RESPONSE.json | --replay RESPONSE.json]

What the model sees: the column profile from ai/profile.py and the target layout. Never a record.
What it may decide: which columns are required, which hold past dates, which hold a fixed list
of values, which columns together are unique, and how source columns map to the target.
What it may not decide: the exact source header and the target header. Those are copied from
the file and the layout, because they are facts, not judgment calls.

Output, in a new directory: NAME.rules.yaml, NAME.mapping.yaml (both carry an approval block
with approved: false, so Cutover refuses them until a person approves them) and NAME.profile.json
(exactly what the model was shown).

--record saves the model's raw reply; --replay uses a saved reply instead of calling the model,
and refuses if the prompt it would send today differs from the recorded one.

Exit codes: 0 drafts written; 1 drafts written but they break Cutover's file rules (the problems
are listed at the top of each file and approval will refuse them until fixed); 2 nothing usable
(bad input, model unreachable, unreadable reply, recording does not match).
"""

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import yaml

import map as cutover_map
import validate
from ai import ollama, profile


DEFAULT_MODEL = "qwen2.5:7b"

SYSTEM_PROMPT = """You draft configuration for Cutover, a data-migration tool that checks a CSV export against
rules a person has approved and then renames its columns into a target layout. Cutover never changes a
value: it only accepts or rejects records. A person will review and edit your draft before anything runs.

You are given a profile of the export's columns (never the records themselves) and the target layout.
Reply with JSON only, with these keys:

- required: source columns that must never be blank.
- dates: source columns that must hold a real calendar date written YYYY-MM-DD that is not later than
  the day the check runs. Leave out any date column whose values may legitimately be in the future.
- enums: for a column that must hold one of a fixed list of values, {"field": column, "allowed": [values]}.
  Values must match exactly, including case. Only list values that look correct.
- unique: lists of source columns whose combined values must not repeat, e.g. [["Employee Id"]].
- columns: {"from": source column, "to": target column} for every target column that comes from the export.
- constants: {"to": target column, "value": text} for a target column that gets the same value on every row.
- drop: source columns that must not be carried into the target (for example free-text notes).
- notes: short sentences explaining anything uncertain that the reviewer should check.

Every source column must appear exactly once in columns or in drop. Every target column must appear
exactly once in columns or in constants. Use column names exactly as given."""


def _string_array() -> dict:
    return {"type": "array", "items": {"type": "string"}}


RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "required": _string_array(),
        "dates": _string_array(),
        "enums": {"type": "array", "items": {"type": "object", "properties": {
            "field": {"type": "string"}, "allowed": _string_array()}, "required": ["field", "allowed"]}},
        "unique": {"type": "array", "items": _string_array()},
        "columns": {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": "string"}, "to": {"type": "string"}}, "required": ["from", "to"]}},
        "constants": {"type": "array", "items": {"type": "object", "properties": {
            "to": {"type": "string"}, "value": {"type": "string"}}, "required": ["to", "value"]}},
        "drop": _string_array(),
        "notes": _string_array(),
    },
    "required": ["required", "dates", "enums", "unique", "columns", "constants", "drop", "notes"],
}


class DraftError(RuntimeError):
    """Nothing usable could be drafted."""


def load_target(path: Path) -> list[dict]:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise DraftError(f"Cannot read target layout {path}: {error}") from error
    columns = document.get("columns") if isinstance(document, dict) else None
    if not isinstance(columns, list) or not all(isinstance(item, dict) and isinstance(item.get("name"), str) for item in columns):
        raise DraftError(f"Target layout {path} must have a columns list of {{name, description}} entries.")
    return [{"name": item["name"], "description": str(item.get("description", ""))} for item in columns]


def user_prompt(column_profile: dict, target: list[dict]) -> str:
    return ("Column profile of the export:\n" + json.dumps(column_profile, indent=2)
            + "\n\nTarget layout (column, meaning):\n" + json.dumps(target, indent=2))


def prompt_sha256(system: str, user: str) -> str:
    return hashlib.sha256(json.dumps([system, user]).encode("utf-8")).hexdigest()


def build_documents(reply: dict, header: list[str], target_header: list[str]) -> tuple[dict, dict]:
    """Turn the model's reply into Cutover's rules and mapping layouts. Headers come from the facts, not the model."""
    def strings(value: object) -> list:
        return value if isinstance(value, list) else []

    rules = {
        "header": list(header),
        "required": strings(reply.get("required")),
        "dates": [{"field": field, "max": "today"} for field in strings(reply.get("dates"))],
        "enums": [{"field": item.get("field"), "allowed": item.get("allowed")}
                  for item in strings(reply.get("enums")) if isinstance(item, dict)],
        "unique": strings(reply.get("unique")),
        "encoding": "utf-8-no-bom",
    }
    mapping = {
        "source_header": list(header),
        "target_header": list(target_header),
        "columns": [{"from": item.get("from"), "to": item.get("to")}
                    for item in strings(reply.get("columns")) if isinstance(item, dict)],
        "constants": [{"to": item.get("to"), "value": item.get("value")}
                      for item in strings(reply.get("constants")) if isinstance(item, dict)],
        "drop": strings(reply.get("drop")),
    }
    return rules, mapping


def problems_with(rules: dict, mapping: dict) -> tuple[list[str], list[str]]:
    """Check the drafts with Cutover's own strict parsers, the same ones the pipeline uses."""
    rule_problems, mapping_problems = [], []
    try:
        validate.parse_rules(rules)
    except validate.RulesError as error:
        rule_problems.append(str(error))
    try:
        parsed = cutover_map.parse_mapping(mapping)
        mapping_problems += [why for _, _, why in cutover_map.mapping_problems(parsed)]
    except validate.RulesError as error:
        mapping_problems.append(str(error))
    return rule_problems, mapping_problems


def render_draft(kind: str, document: dict, drafted_by: str, drafted_on: str, source_name: str,
                 notes: list[str], problems: list[str]) -> str:
    """Write a draft file: a warning header, the approval block (unapproved), then the content."""
    lines = [
        f"# DRAFT {kind} for {source_name}, written by {drafted_by} from a column profile (no records).",
        "# Cutover refuses to use this file until a person reviews every line, fixes anything wrong, and approves it:",
        '#   python -m ai.approve THIS_FILE --by "Your Name"',
        "# Changing any rule or column after approval cancels the approval until it is approved again.",
    ]
    lines += [f"# MODEL NOTE: {' '.join(str(note).split())}" for note in notes]
    lines += [f"# PROBLEM (must be fixed before approval): {' '.join(problem.split())}" for problem in problems]
    block = {"approval": {"drafted_by": drafted_by, "drafted_on": drafted_on, "approved": False,
                          "approved_by": "", "approved_on": "", "content_sha256": ""}}
    body = yaml.safe_dump(block, sort_keys=False, default_flow_style=False, allow_unicode=True)
    body += yaml.safe_dump(document, sort_keys=False, default_flow_style=None, allow_unicode=True, width=120)
    return "\n".join(lines) + "\n" + body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draft Cutover rules and a mapping with a local model.")
    parser.add_argument("source", type=Path, help="The messy export (CSV).")
    parser.add_argument("--target", type=Path, required=True, help="Target layout YAML (columns: [{name, description}]).")
    parser.add_argument("--name", required=True, help="Base name for the draft files.")
    parser.add_argument("--out", type=Path, required=True, help="New directory for the drafts; must not exist.")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama model (default {DEFAULT_MODEL}).")
    parser.add_argument("--host", default=ollama.DEFAULT_HOST, help="Local Ollama address (only this machine is allowed).")
    recording = parser.add_mutually_exclusive_group()
    recording.add_argument("--record", type=Path, help="Save the model's raw reply here, for --replay later.")
    recording.add_argument("--replay", type=Path, help="Use a saved reply instead of calling the model.")
    args = parser.parse_args(argv)

    try:
        source_bytes = args.source.read_bytes()
        column_profile = profile.build(source_bytes, args.source.name)
        target = load_target(args.target)
        system, user = SYSTEM_PROMPT, user_prompt(column_profile, target)
        digest = prompt_sha256(system, user)

        if args.replay:
            recorded = json.loads(args.replay.read_text(encoding="utf-8"))
            if recorded.get("prompt_sha256") != digest:
                raise DraftError(f"{args.replay} was recorded for a different prompt (the export, the target layout or the "
                                 "instructions changed). Record a new reply with --record.")
            # A replay reproduces the original draft exactly, so it carries the original model and date.
            reply_text, model = recorded["reply"], recorded["model"]
            drafted_by, drafted_on = f"{model} (Ollama, local)", recorded["recorded_on"]
        else:
            if args.record and args.record.exists():
                raise DraftError(f"Refusing to overwrite {args.record}.")
            reply_text, model = ollama.chat(args.host, args.model, system, user, RESPONSE_SCHEMA), args.model
            drafted_by, drafted_on = f"{model} (Ollama, local)", date.today().isoformat()
            if args.record:
                args.record.write_text(json.dumps({"model": model, "recorded_on": drafted_on, "prompt_sha256": digest,
                                                   "reply": reply_text}, indent=2) + "\n", encoding="utf-8")
        try:
            reply = json.loads(reply_text)
        except json.JSONDecodeError as error:
            raise DraftError(f"The model's reply is not JSON: {error}") from error
        if not isinstance(reply, dict):
            raise DraftError("The model's reply is not a JSON object.")

        header = column_profile_header(source_bytes)
        rules, mapping = build_documents(reply, header, [column["name"] for column in target])
        rule_problems, mapping_problems = problems_with(rules, mapping)
        notes = [note for note in reply.get("notes", []) if isinstance(note, str)]

        args.out.mkdir(parents=True, exist_ok=False)
        files = {
            f"{args.name}.rules.yaml": render_draft("rules", rules, drafted_by, drafted_on, args.source.name, notes, rule_problems),
            f"{args.name}.mapping.yaml": render_draft("mapping", mapping, drafted_by, drafted_on, args.source.name, [], mapping_problems),
            f"{args.name}.profile.json": json.dumps(column_profile, indent=2) + "\n",
        }
        for name, text in files.items():
            with (args.out / name).open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
    except (DraftError, ollama.ModelError) as error:
        print(f"Draft error: {error}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError, ValueError, KeyError, IndexError) as error:
        print(f"Draft error: {error}", file=sys.stderr)
        return 2

    print(f"Drafts written to {args.out} (approved: false). Review them, then: python -m ai.approve FILE --by \"Your Name\"")
    for problem in rule_problems + mapping_problems:
        print(f"PROBLEM: {problem}", file=sys.stderr)
    return 1 if rule_problems or mapping_problems else 0


def column_profile_header(source_bytes: bytes) -> list[str]:
    """The exact header row, read the same strict way validate.py reads it."""
    records = validate._records(source_bytes.decode("utf-8"))
    header = next(records, None)
    if not header:
        raise DraftError("The export has no header row.")
    return header


if __name__ == "__main__":
    sys.exit(main())
