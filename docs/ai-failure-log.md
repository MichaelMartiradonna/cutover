# AI Failure Log

**"The AI drafts; deterministic rules decide."**

AI coding tools and local LLMs speed up scaffolding, test generation, and documentation—but they routinely miss edge cases, soften security boundaries, or overstate implementation details. This log records **real, verified cases** across this portfolio where AI-generated code, IaC, or documentation misfired, along with the deterministic check or review that caught each one and the permanent fix.

Zero invented entries. Every case below corresponds to a real commit or pre-push audit finding.

---

## Summary

| # | Date | Repo / Surface | What Misfired | Deterministic Gate / Audit | Permanent Fix |
|---|---|---|---|---|---|
| 1 | 2026-11-25 | `cutover` (`ai/`) | Local LLM-drafted YAML rules missed 4 of 10 planted HR data faults | Fail-closed approval gate (`approval.py`, exit 2) + fixture test suite | 2 human edits + SHA-256 hash-bound approval (`ai.approve`); 10/10 faults caught |
| 2 | 2026-11-25 | `intake-webhook` | Raw user fields written to CSV audit logs without formula-injection guards | Pre-push security review + disk-level CSV verifier | Escaped leading `=`, `+`, `-`, `@`, `\t`, `\r` cells; locked with Newman + `verify_csv_logs.js` |
| 3 | 2026-11-25 | `ames-housing-mlops` | Data-export parity checks used `assert`, silently skipped under `python -O` | Pre-push code audit | Replaced `assert` with explicit `check_parity()` raising `ParityError` + 2 `-O` tests |
| 4 | 2026-11-30 | `k8s-intake-service` | `SIGTERM` called `server.shutdown()` on serving thread; unbounded POST body; `/work` open by default | Independent hardening review | Off-thread shutdown + regression test; 64 KiB cap (`413`); `/work` disabled by default + `X-API-Key` |
| 5 | 2026-11-30 / 12-01 | `cutover` (`demo/`) | CRLF vs. LF checkout line endings caused SHA-256 hash drift on demo assets | Fresh Windows checkout test + cross-platform pre-push review | `.gitattributes` `-text` on `precomputed.json` (`9d26fdf`) + LF-normalized hashing in `build_demo_assets.py` (`b1e513a`) |
| 6 | 2026-12-01 | Public portfolio & docs | Compressed Salesforce + HubSpot destinations into "Salesforce and HubSpot API" / "200 contacts each" | Read-only cross-audit against committed code and screenshots | Corrected all surfaces to "Salesforce (Data Import Wizard) and HubSpot API loads" / "200 records each" |
| 7 | 2026-12-06 | 5 pinned repos (CI / IaC) | Mutable GitHub Action tags (`@v4`/`@v5`), missing CloudTrail log validation & SNS encryption, unvalidated `urllib` scheme | Automated Semgrep (`p/default`) + Trivy (`fs`) security gate rollout | SHA-pinned every action; added CloudTrail log validation, SNS/S3 encryption, `https://` check in `push_hubspot.py` |

---

## Detailed Entries

### 1. Local LLM-Drafted Rules Missed 4 of 10 Planted Data Faults (2026-11-25)
- **Where:** `cutover` — `ai/examples/drafted/hr_staffing.rules.yaml` vs. `ai/examples/reviewed/hr_staffing.rules.yaml` (merged at `468b926`).
- **What misfired:** Running local `qwen2.5:7b` (via Ollama) against a column profile of a 120-row synthetic HR staffing CSV produced a syntactically valid YAML ruleset—but it permitted bogus status values (`active`, `LOA`) and selected a weak uniqueness key. Running Cutover with that unreviewed draft rejected only 7 rows and let 4 invalid records pass into `clean.csv`.
- **What caught it:** Cutover's fail-closed approval gate (`approval.py`) refuses any rule or mapping file with `approved: false` (exit `2` before writing any output), forcing human review. Testing the draft against the 10-fault fixture (`tests/test_ai_example.py`) exposed the 4 missed faults immediately.
- **Fix:** Two human corrections to the YAML ruleset followed by `python -m ai.approve` (which records a content-bound SHA-256 digest so any subsequent edit invalidates approval). The reviewed ruleset caught all 10 planted faults and passed all 24 reconciliation checks.

### 2. Unescaped CSV Formula-Injection Risk in Webhook Audit Logs (2026-11-25)
- **Where:** `intake-webhook` — `workflow/intake-validation-workflow.json` (`459ded5`).
- **What misfired:** The initial n8n intake workflow appended raw user-supplied strings directly into `accepted_intakes.csv` and `rejected_intakes.csv`. Any field starting with `=`, `+`, `-`, `@`, `\t`, or `\r` (for example, `=CMD|'/C calc'!A0`) would be interpreted as an executable formula if an operator opened the CSV log in Excel.
- **What caught it:** Pre-push security review of the workflow code before publishing the repository.
- **Fix:** Added a CSV cell guard prefixing formula-triggering values (including leading whitespace before trigger characters) while leaving JSON API responses untouched. Locked the behavior down with a Postman/Newman test case and a disk-level verifier (`scripts/verify_csv_logs.js`) confirming `0` unguarded formula cells across 12 requests / 24 assertions in CI.

### 3. `assert`-Based Parity Checks Silently Skipped Under `python -O` (2026-11-25)
- **Where:** `ames-housing-mlops` — `scripts/export_tableau_data.py` (`6657ea8`).
- **What misfired:** The Tableau dataset export script used four `assert` statements to verify that exported CSV figures matched the trained model's holdout metrics. Because Python strips `assert` statements when invoked with `-O` (optimized mode), a mismatched export could succeed silently.
- **What caught it:** Pre-push code audit of the export script.
- **Fix:** Replaced all four `assert` statements with an explicit `check_parity()` function raising `ParityError` and exiting `1` before writing any CSVs, plus 2 unit tests verifying that forced mismatches still fail under `python -O`.

### 4. Container `SIGTERM` Deadlock Risk, Unbounded Request Bodies & Open Load Endpoint (2026-11-30)
- **Where:** `k8s-intake-service` — `app/server.py`, `k8s/configmap.yaml` (`8b56bd0`, `c7b628f`).
- **What misfired:** The initial Python HTTP server called `server.shutdown()` directly inside its `SIGTERM` signal handler (which can deadlock when executed on the serving thread), accepted unbounded `POST` bodies, and left the CPU load-testing route (`/work`) enabled by default without API-key protection.
- **What caught it:** Pre-push container and Kubernetes hardening review.
- **Fix:** Moved `server.shutdown()` onto a separate thread (covered by a regression test), enforced a `64 KiB` request-body limit (`HTTP 413`) and strict numeric query parsing (`HTTP 400`), disabled `/work` by default in `ConfigMap`, and required `X-API-Key` when enabled (`12/12` tests + live `kind` CI green).

### 5. Cross-Platform CRLF vs. LF Line-Ending SHA-256 Hash Drift (2026-11-30 & 2026-12-01)
- **Where:** `cutover` — `.gitattributes`, `demo/build_demo_assets.py` (`9d26fdf`, `b1e513a`).
- **What misfired:** The Pyodide browser demo asset builder hashed `validate.py` and checked `demo/assets/precomputed.json` against raw checkout bytes without normalizing line endings or locking `.gitattributes`. A fresh Windows checkout rewrote `precomputed.json` with CRLF, failing `demo/test_demo_assets.py`; and hashing raw checkout bytes meant `--check` would fail on Linux CI runners after a Windows build.
- **What caught it:** Fresh-checkout test execution and pre-push cross-platform review.
- **Fix:** Marked `demo/assets/precomputed.json` as `-text` in `.gitattributes` (`9d26fdf`) and normalized `validate.py` line endings to LF before computing `validate_sha256` (`b1e513a`), keeping all 84 automated tests green across Windows and Linux CI.

### 6. Overstated Documentation Copy: Salesforce "API" vs. Data Import Wizard (2026-12-01)
- **Where:** Portfolio site, GitHub profile README, and resume summaries (`f0a7705`, `a6e4790`).
- **What misfired:** While summarizing Cutover's two CRM destinations, AI-drafted copy compressed them into *"live Salesforce and HubSpot API destinations"* and *"200 contacts each"*. In reality, only HubSpot used a REST API (`destinations/hubspot/push_hubspot.py`); Salesforce used the **Data Import Wizard** to load 200 custom `Tenant_Lease__c` records (not Contacts).
- **What caught it:** Independent read-only cross-audit verifying every public claim directly against committed repository files and screenshots.
- **Fix:** Updated every surface to *"live Salesforce (Data Import Wizard) and HubSpot API loads"* and *"200 records each"*.

### 7. Mutable CI Action Tags, Missing IaC Hardening & Unvalidated `urllib` Scheme (2026-12-06)
- **Where:** `.github/workflows/*.yml` across 5 pinned repos; `aws-cloud-guardrail/terraform/main.tf`; `cutover/destinations/hubspot/push_hubspot.py`.
- **What misfired:**
  - All 5 repositories referenced GitHub Actions via mutable version tags (`@v4`, `@v5`, `@v3`, `@v1.12.0`) rather than immutable commit SHAs.
  - `aws-cloud-guardrail/terraform/main.tf` omitted CloudTrail log file validation (`AWS-0016`), omitted SNS topic encryption (`AWS-0095`), and relied on implicit S3 bucket default encryption.
  - `cutover/destinations/hubspot/push_hubspot.py`'s `urllib_transport()` relied on caller-side URL construction rather than enforcing `https://` directly before calling `urllib.request.urlopen()` (which otherwise supports `file://`).
- **What caught it:** Rolling out automated **Gitleaks** (secrets), **Semgrep** (`p/default` SAST), and **Trivy** (`vuln,misconfig,secret`) security gates across all 5 repositories.
- **Fix:** Pinned every third-party GitHub Action to a full 40-character commit SHA with version comments; enabled `enable_log_file_validation = true`, `kms_master_key_id = "alias/aws/sns"`, and explicit SSE-S3 (`AES256`) in Terraform; enforced `url.startswith("https://")` inside `urllib_transport()`; and documented legitimate false-positive / ephemeral-demo KMS CMK cost trade-offs inline.
