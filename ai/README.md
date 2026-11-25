# AI in a box: the model drafts, a person approves, the rules decide

A local model reads a column profile of a messy export and drafts the two files Cutover needs: the validation rules and the column mapping. Nothing runs until a named person has reviewed the drafts and approved them. From then on Cutover's ordinary, deterministic pipeline does the work, and the approval is tied to the exact content: change one rule afterwards and Cutover refuses the file again.

The worked example is a synthetic, hospital-style HR/staffing export. The setup is designed for HIPAA-style environments: the model runs on this machine (no cloud API, and the client refuses any host that isn't this machine), and it is shown a profile of the columns, never a record. This is a design choice, not a compliance certification.

```text
 messy export ──► ai/profile.py ──► column profile ──► local model ──► ai/draft.py ──► draft rules + draft mapping
 (records stay       (names, counts,     (no records)      (Ollama,          (headers from the        (approved: false)
  on disk)            shapes, short                         qwen2.5:7b)       file, not the model)            │
                      repeated lists)                                                                         ▼
                                                                                          a person reviews and edits
                                                                                                              │
                                                                                     python -m ai.approve FILE --by NAME
                                                                                                              │
                                        validate.py ◄── approval gate (approval.py): approved? content hash unchanged?
                                        map.py      ◄──        refused with exit 2 and a clear message otherwise
                                        reconcile.py◄──
```

## What each part does

| File | Job |
|---|---|
| `tools/make_hr_example.py` | Seeded generator for `data/examples/hr_staffing_120.csv` (120 rows, 10 planted faults) and its reviewed copy. Names like "Placeholder, Quinn" are obviously invented. |
| `ai/profile.py` | Builds what the model may see: per column, blank and distinct counts, value shapes (date, number, code, text), and the values themselves only for a short repeated list such as a status (at most 12 values, each used about five times or more). Names, IDs, dates and notes never appear. |
| `ai/ollama.py` | Standard-library client for a local Ollama server. Refuses any host other than this machine. Temperature 0 and a fixed seed. |
| `ai/draft.py` | Sends the profile and the target layout, asks for JSON in a fixed schema, and writes `NAME.rules.yaml` and `NAME.mapping.yaml` with `approved: false`. The exact source header and target header are copied from the file and the layout, not taken from the model. Each draft is checked with Cutover's own strict parsers; problems are written at the top of the file. `--record` saves the model's raw reply; `--replay` reuses it and refuses if the prompt has changed. |
| `ai/approve.py` | `python -m ai.approve FILE --by "Name"`. Refuses a file Cutover couldn't use, or a file with no approval block. Otherwise records the name, the date and the SHA-256 of the content, rewriting only the approval block. |
| `approval.py` (repository root) | The gate, called by `validate.py`, `map.py` and `reconcile.py` on every rules or mapping file. No approval block: a hand-written file, passed through. Approval block: refused unless `approved: true`, a name, a date, and a content hash that matches the content now. |

What the hash covers: the parsed content without the approval block, as canonical JSON. Comments and layout can change after approval; any value, rule or column cannot.

What the gate does not do: stop a person from deleting the approval block and taking ownership of the file by hand. That is the same as writing the rules by hand, a deliberate human act that the customer review in [RUNBOOK.md](../RUNBOOK.md) covers. The gate makes sure a model's draft can't run by accident or be quietly edited after someone signed off on it.

## Try it (PowerShell, from the repository root)

**Without a model.** Replay the reply `qwen2.5:7b` actually gave on 2026-11-25. It reproduces `ai/examples/drafted/` exactly:

```powershell
python -m ai.draft data/examples/hr_staffing_120.csv --target ai/targets/hr_staffing_import.yaml --name hr_staffing --out output/drafts --replay ai/examples/hr_staffing.reply.json
```

**With a model.** Install [Ollama](https://ollama.com), run `ollama pull qwen2.5:7b` (4.7 GB), then drop `--replay ...` (add `--record FILE` to keep the reply). On a laptop with a GTX 1660 Ti (6 GB) the first call took 208 seconds, including loading the model, and a second call 18 seconds.

**Review, approve, run.** Copy the reviewed drafts somewhere writable, approve them, and run the pipeline:

```powershell
$run = "output/hr-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory $run | Out-Null
Copy-Item ai/examples/reviewed/*.yaml $run
python validate.py data/examples/hr_staffing_120.csv --rules "$run/hr_staffing.rules.yaml" --out "$run/raw"   # exit 2: not approved
python -m ai.approve "$run/hr_staffing.rules.yaml" --by "Your Name"
python -m ai.approve "$run/hr_staffing.mapping.yaml" --by "Your Name"
python validate.py data/examples/hr_staffing_120.csv --rules "$run/hr_staffing.rules.yaml" --out "$run/raw"   # exit 1: 11 faults
python validate.py data/examples/hr_staffing_120_reviewed.csv --rules "$run/hr_staffing.rules.yaml" --out "$run/ok"
python map.py "$run/ok/clean.csv" --mapping "$run/hr_staffing.mapping.yaml" --out "$run/ok"
python reconcile.py "$run/ok/clean.csv" "$run/ok/target.csv" --key EmpNo --mapping "$run/hr_staffing.mapping.yaml" --out "$run/ok"
```

## Results (run on 2026-11-25)

**What the model drafted.** `qwen2.5:7b` mapped all nine data columns correctly, dropped the free-text `Badge Notes`, added a `source_system` constant, and kept `License Exp` out of the "no future dates" rule (licences expire in the future). It also made two mistakes:

| Model's draft | Problem | Reviewer's change |
|---|---|---|
| `Emp Status` allowed: Active, Per Diem, Leave, Terminated, **active, LOA** | It accepted the two odd values it saw in the profile. Each appears once, and they are faults. | Removed `active` and `LOA`. |
| Unique key: **EmpNo + Emp Name** | Weaker than it looks: two people sharing one employee number would pass if their names differ. | Unique key: `EmpNo` alone. |

The mapping was accepted as drafted. The edits, with a `REVIEW:` comment on each, are in `ai/examples/reviewed/`.

**What each version catches** in `hr_staffing_120.csv`, which has 10 planted faults:

| Rules | Exit | Rejections | Missed |
|---|---|---|---|
| Draft, not approved | 2 | none: refused before any output | n/a |
| Model's draft, approved without review | 1 | 7 | records 54 and 63 (`active`, `LOA`) and 71/72 (one employee number on two people) |
| Reviewed draft, approved | 1 | 11 (every planted fault; the duplicate counts twice) | none |

The gate in action: refused before approval, approved, refused again when someone adds `LOA` to the allowed statuses afterwards, and run once the approved content is back:

![Captured terminal output: an unapproved draft refused, approved, refused after an edit, then run](../docs/ai-in-a-box-gate.png)

The reviewed export then passes the whole chain: validate exit 0, map exit 0, reconcile `Verdict: PASS (24 checks, 0 failed)`.

**Tests:** `tests/test_approval.py` (12: refused before approval, runs after, edits after approval refused in validate, map and reconcile, hand-set approvals refused, comments may change, unusable drafts can't be approved), `tests/test_ai_draft.py` (11: the profile never contains a record, only local hosts, request shape, replay checks, headers come from the file), `tests/test_ai_example.py` (6: the replay reproduces the committed drafts byte for byte, and the table above). None of them needs a model.

**Repeatability:** a second live call with the same prompt returned an identical reply (and identical draft files). Models can still vary across versions or machines, which is why the recorded reply, not a fresh call, is the evidence the tests use.
