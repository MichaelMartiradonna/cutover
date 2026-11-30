# HubSpot API Destination (CRM v3 Contacts Batch Upsert & Count Reconciliation)

This folder pushes validated Cutover CSV exports into a **HubSpot Developer test account** via the HubSpot CRM v3 REST API (`POST /crm/v3/objects/contacts/batch/upsert`), enforces Cutover's fail-closed `.sha256` checksum contract before any network call, proves **idempotent re-runs** with zero duplicate contacts, records per-record API failures (`HTTP 207`), and reconciles landed totals and status breakdowns directly against the HubSpot Search API (`POST /crm/v3/objects/contacts/search`).

Zero third-party Python packages are required — `push_hubspot.py` uses Python's standard library (`urllib.request`, `hashlib`, `csv`, `json`).

## 1. Fail-Closed & Idempotency Guarantees

- **Checksum gate before HTTP:** `push_hubspot.py` verifies `<input>.sha256` matches the CSV byte for byte before sending any request. Missing or modified files exit `2` with zero records pushed.
- **Native idempotent upsert:** Batches of up to 100 records call `POST /crm/v3/objects/contacts/batch/upsert` keyed on `idProperty`:
  - `--profile tenants` (AppFolio-style tenant dataset): keyed on custom unique property `cutover_unit`.
  - `--profile intake` (Client intake webhook dataset): keyed on `email`.
  Running the exact same validated file a second time updates existing records (`new: false`) and creates **0 duplicates**.
- **Rate-limit and partial-failure handling:** Retries `HTTP 429` using the `Retry-After` header; records `HTTP 207` partial failures in `hubspot_failures.json` and exits `1`.
- **Independent post-load reconciliation:** Queries `POST /crm/v3/objects/contacts/search` filtered on `cutover_source_tag` (and per-status counts for `tenants`) to verify that the exact expected number of records landed in HubSpot.

## 2. Contact Property Mapping

Running with `--setup-properties` idempotently creates the custom contact properties below (`409 Conflict` is treated as already present):

| Source Column (`tenants`) | HubSpot Contact Property | Notes |
|---|---|---|
| `unit` | `cutover_unit` | Required, **Unique** (`hasUniqueValue: true`, `idProperty`) |
| `name` | `firstname`, `lastname` | Split on first space for CRM display |
| `move_in_date` | `cutover_move_in_date` | Validated `YYYY-MM-DD` string |
| `status` | `cutover_lease_status` | Enumeration (`active`, `notice`, `vacant`) |
| *(batch tag)* | `cutover_source_tag` | Links every record in the run for Search API verification |

## 3. Private App Setup (Free HubSpot Developer Account)

1. Sign in to your free HubSpot Developer account and open a Developer Test Account.
2. Go to **Settings → Integrations → Private Apps → Create a private app**.
3. Grant four CRM Contact scopes:
   - `crm.objects.contacts.read`
   - `crm.objects.contacts.write`
   - `crm.schemas.contacts.read`
   - `crm.schemas.contacts.write`
4. Copy the generated Private App access token into your local shell (never commit it):

```powershell
$env:HUBSPOT_ACCESS_TOKEN = "pat-na1-..."
```

## 4. Running the Pipeline End-to-End

```powershell
# 1. Validate the synthetic AppFolio-style 200-row tenant file with Cutover
python validate.py data/examples/tenants_appfolio_200_reviewed.csv --out output/hubspot_stage1

# 2. First push: create custom properties, upsert 200 contacts in 2 batches, verify 200 landed
python destinations/hubspot/push_hubspot.py output/hubspot_stage1/clean.csv `
  --out output/hubspot_run1 `
  --profile tenants `
  --source-tag cutover-tenants-200 `
  --setup-properties

# 3. Idempotent re-run: confirm 0 created, 200 updated, 0 failed, 200 total landed
python destinations/hubspot/push_hubspot.py output/hubspot_stage1/clean.csv `
  --out output/hubspot_run2 `
  --profile tenants `
  --source-tag cutover-tenants-200
```

Dry-run mode (verifies checksum and builds batch payloads without contacting HubSpot):

```powershell
python destinations/hubspot/push_hubspot.py output/hubspot_stage1/clean.csv --out output/hubspot_dry --dry-run
```

## 5. Automated Unit Tests

Run the offline mock-API test suite (8 tests covering checksum gate, batch chunking, create + idempotent re-run, `HTTP 207` partial failure, `HTTP 429` `Retry-After` backoff, per-status Search API eventual-consistency retry, `intake` profile, and `--dry-run`):

```powershell
python -m unittest discover -s destinations/hubspot -p "test_*.py" -v
```

## 6. Verified HubSpot Developer Test Account Run (2026-11-30)

Executed end-to-end against a free HubSpot Developer Test Account (`Cutover Sandbox`) using a scoped Private App (`crm.objects.contacts.read/write`, `crm.schemas.contacts.read/write`):

- **Custom Properties (`--setup-properties`):** Idempotently created all 4 Contact properties via `POST /crm/v3/properties/contacts` (`cutover_unit` unique, `cutover_move_in_date`, `cutover_lease_status` dropdown enumeration, `cutover_source_tag`).
  ![Custom Contact properties created via HubSpot CRM v3 API](screenshots/02-custom-properties.png)
- **Run 1 (initial 200-row upsert):** Validated `data/examples/tenants_appfolio_200_reviewed.csv` with `validate.py`, verified `.sha256` sidecar, and upserted all **200** synthetic AppFolio-style contacts in 2 batches (`200` created, `0` updated, `0` failed, `200` total landed). Caught real HubSpot CRM Search index eventual consistency right after bulk create (`notice` briefly indexed `34/44` before settling), prompting bounded per-status search retry while preserving the fail-closed `exit 1` gate.
- **Run 2 (idempotent re-run):** Re-ran the identical `clean.csv` — **`0` created, `200` updated (`new: false`), `0` failed, `200` total verified** with exact status parity (**`109 active`**, **`44 notice`**, **`47 vacant`**), `Verdict: PASS` (`exit 0`).
  ![200 verified synthetic contacts filtered by cutover-tenants-200 in HubSpot CRM](screenshots/01-contacts-200-landed.png)
- **Live failure reporting (negative test):** Submitted a 1-row CSV with `status = bogus_status` → HubSpot rejected with `HTTP 400 VALIDATION_ERROR` (`INVALID_OPTION` on `cutover_lease_status`), `0` contacts created, structured error written to `hubspot_failures.json`, `exit 1`.
