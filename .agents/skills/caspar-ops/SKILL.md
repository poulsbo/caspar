---
name: caspar-ops
description: Run, triage, onboard, ingest, categorize, backtest, and report Caspar household finances via the durable, PII-minimizing CLI workflow.
---

# Caspar Operations Runbook

Use this skill whenever operating Caspar's household finance workflow: triaging newly placed statements, onboarding new institutions/accounts, ingesting statements, solving redacted AI job bundles, backtesting changes, or generating monthly reports.

> **Privacy Policy & Guardrails:** See [`PRIVACY.md`](../../../PRIVACY.md) for the PII risk taxonomy, `agy` trust tiers (`Enable Telemetry = OFF`), accepted Tier B trade-offs, Antigravity `Deny` rules, and incident response. This runbook focuses strictly on the operational workflow and concrete PII-minimizing habits at each step.

---

## Core Operational Principles

1. **Enforce the Local vs. Redacted-Outbox Boundary:**
   - **Local Execution (Operator Terminal — or Verified On-Device Tier D Environment):** Run all CLI commands that touch `<data-dir>` or `<statements_dir>` (`doctor`, `scan`, `onboard start`/`finish`, `ingest`, `export-ai`, `import-ai`, `backtest`, `report`, `export-csv`, `inspect-csv`, `rule`, `override`, `payment-link`, `asset`, `liability`, `life-event`, `fx`) locally. Perform any raw CSV, PDF, `config/*.yaml`, or `$XDG_STATE_HOME/caspar/telemetry.jsonl` inspection strictly locally.
   - **Cloud AI Job Solving (`agy` with `Enable Telemetry = OFF`):** Cloud `agy` sessions act strictly as a **stateless solver at the redacted-outbox boundary**. They read **only** `ai_jobs/outbox/<job_id>.md` (or `.zip` contents) and produce strictly token-compliant JSON for `ai_jobs/inbox/<job_id>.json`. Cloud `agy` sessions MUST NOT read `statements_dir/`, `config/*.yaml`, `ledger/caspar.db`, `ops_log.jsonl`, `$XDG_STATE_HOME/caspar/telemetry.jsonl`, `reports/`, or `ai_jobs/.redaction_maps/`, and MUST NOT run live-workspace CLI commands whose `stdout`/`stderr` emit unredacted household data.
   - Confirm `Enable Telemetry = OFF` before handing any `ai_jobs/outbox/` bundle to `agy`.
   - *(Note: In a strictly on-device Tier D environment with zero outbound network transmission, raw workspace inspection remains inside the local trust boundary; all `--dry-run`, confirmation, and `ai_jobs/` JSON contracts still apply identically.)*
2. **Enforce `<statements_dir>/<source_dir>/<YYYY>/` Placement:**
   - Resolve workspace (`--data-dir` / `CASPAR_DATA_DIR` / `~/.config/caspar.yaml`) and `statements_dir` (`--statements-dir` / `CASPAR_STATEMENTS_DIR` / `~/.config/caspar.yaml` / `config/household.yaml`).
   - All CSV and PDF files belong under `<statements_dir>/<source_dir>/<YYYY>/` using the institution's original filenames (for example `chase/2026/`, `fidelity/2026/`, `fidelity_visa/2026/`).
   - Independent statement streams under the same parent brand MUST live in separate `<source_dir>/` directories via explicit `source_dir` on accounts and CSV profiles (e.g., `institution: "Fidelity"` with `source_dir: fidelity` for consolidated brokerage/CMA/IRA vs. `institution: "Fidelity"` with `source_dir: fidelity_visa` for the standalone Rewards Visa card).
   - Never ingest files outside `statements_dir`, at the bare root of `statements_dir`, or from a mismatched `<source_dir>/`. Caspar leaves statement files permanently in place and never moves or renames them.
3. **Preview With `--dry-run`, Interpret Exit Codes, and Confirm Before Real Mutations:**
   - Before executing ANY state-mutating command (`onboard finish`, `ingest`, `import-ai`), run it with `--dry-run`, review the exact statements, accounts, period dates, balances, reconciliation status/deltas, categories, or YAML changes, and obtain explicit confirmation.
   - Check Caspar's global exit codes (`SPEC.md` §4.1): **`0`** = clean success; **`3`** = succeeded with borderline warnings (review finding codes before proceeding); **`2`** = usage/config error; **`10`** = workspace/integrity/SHA-256/placement error; **`11`** = duplicate statement or already-applied `job_id`; **`12`** = CSV profile/parse or encrypted/scanned PDF error; **`13`** = PDF grounding or AI schema/token error; **`14`** = reconciliation mismatch (rolled back); **`15`** = missing/invalid FX rate; **`16`** = backtest diff.
   - Only real (non-dry-run) mutating runs append to `ops_log.jsonl` (and archive applied AI JSON responses to `ai_jobs/applied/<job_id>.json`). `--dry-run`, `doctor`, `scan`, `backtest`, `report`, `export-csv`, and `export-ai` NEVER mutate `<data-dir>` or `ops_log.jsonl`; every invocation appends structured forensic telemetry to the external rotated log at `$XDG_STATE_HOME/caspar/telemetry.jsonl` (inspect locally by `run_id`, `job_id`, `statement_id`, or `input_set_hash` when diagnosing failures or warnings).
4. **Preserve Human Ownership:** Never hand-edit `config/overrides.yaml` to replace human overrides; use `override set` and `payment-link set` when requested.

---

## Standard Triage Workflow

### 1. Run Health Check (`doctor`) & Inbox Triage (`scan`) Locally First (Read-Only)

Always start in the local terminal:

```bash
uv run caspar doctor
uv run caspar --verbose scan
```

Use `--since <days>` with `doctor` to adjust the forensic telemetry lookback window (default `30` days), and `--source-dir <slug>` with `scan` when focusing on a single institution stream (e.g. `uv run caspar scan --source-dir fidelity_visa`).

Review `caspar doctor` first:

- **Exit `10` (`FAILING`):** Config/schema/FK violations, corrupt `ops_log.jsonl`, misplaced bare-root statement files, or missing/SHA-256-mismatched committed source files. Stop and resolve before proceeding.
- **Exit `3` (`BORDERLINE`):** Non-blocking warnings—orphaned unapplied `ai_jobs/`, non-`verified` statements, continuity gaps, stale/approaching-stale snapshots, elevated uncategorized shares, CC payment gaps, or telemetry log alerts (`RETRY_LOOP_DETECTED`, `RECENT_ERROR_SPIKE`, `PARSER_DRIFT_DETECTED`, `REDACTION_PASS2_HIT`). Inspect the listed `run_id`s locally in `$XDG_STATE_HOME/caspar/telemetry.jsonl` as needed.

Then review each work-queue section reported by `caspar scan`:

- **Misplaced Files:** Files at bare `statements_dir` (exit `10`). Move into `<source_dir>/<YYYY>/` before proceeding.
- **Needs Onboarding:** Unconfigured `<source_dir>` folders, unmatched CSVs, or unconfigured multi-account identifiers. Handle via Step 2.
- **Pending Extraction:** Unprocessed PDFs or CSV+PDF pairs (including brokerage `positions` + `activity` + PDF bundles). Handle via Step 3.
- **Ready for Deterministic Ingest:** Standalone CSVs ready for `caspar ingest` via Step 3A.
- **Already Ingested:** Files already committed (including multi-month CSVs reused across newly arrived monthly PDFs; partial consolidated-PDF coverage triggers exit `3`).

---

### 2. Onboarding a New Institution or Account

When `scan` identifies a new institution or a new account inside an existing `<source_dir>/`:

1. **Gather metadata locally:** Inspect the raw CSV header (`uv run caspar inspect-csv <csv>`) and PDF locally to identify the institution display name, `source_dir` slug, account type (`checking`, `savings`, `credit_card`, `brokerage`, `retirement`, `loan`), currency, ownership weights, and **every real account number and card last-4 suffix** (passing all of them via repeatable `--identifier` flags ensures Pass 1 redacts them cleanly).
2. **Export the redacted onboarding bundle locally:**
   ```bash
   # New account
   uv run caspar onboard start \
     --account-id <slug> --name "<Name>" --institution "<Institution>" \
     [--source-dir <source_dir>] --type <type> --currency USD \
     --ownership <member=weight> --default-member <shared|member_id> \
     --identifier "<acct_or_last4>" \
     [--csv <transactions_or_single.csv>] [--positions-csv <positions.csv>] --pdf <statement.pdf>

   # Or attach new CSV profiles to an existing account
   uv run caspar onboard start --account <existing_account_id> --csv <csv> --pdf <pdf>
   ```
3. **Pre-send local audit:** Watch for exit `3` (`REDACTION_PASS2_HIT` or `PDF_SPARSE_SUMMARY_YIELD`), then open `ai_jobs/outbox/<job_id>.md` locally and verify zero Category 2 data (unmasked account numbers, mailing addresses, unconfigured co-owner names) survived in the CSV sample or PDF summary text. If an unregistered identifier triggered Pass 2 (`NUM_XX`), add it via `--identifier` (or `config/accounts.yaml`) and re-export.
4. **Solve in `agy` (`Enable Telemetry = OFF`) strictly from the redacted outbox:**
   - Pass **only** `ai_jobs/outbox/<job_id>.md` to `agy` and save the tokenized JSON proposal to `ai_jobs/inbox/<job_id>.json`.
   - Keep proposed `filename_patterns` generic and scoped by `source_dir`—never embed real account numbers or card suffixes in profile regexes.
5. **Dry-run, confirm, and apply locally:**
   ```bash
   uv run caspar onboard finish ai_jobs/inbox/<job_id>.json --csv <csv> --pdf <pdf> --dry-run
   # After confirmation:
   uv run caspar onboard finish ai_jobs/inbox/<job_id>.json --csv <csv> --pdf <pdf>
   ```
   - If `--dry-run` fails (exits `10`–`14`), inspect the local diagnostics and `$XDG_STATE_HOME/caspar/telemetry.jsonl` locally; do **not** paste raw CSV rows, raw PDF pages, or raw telemetry log lines into cloud `agy`—pass only redacted diagnostic facts so the solver can revise `ai_jobs/inbox/<job_id>.json`.
   - `onboard finish` writes `config/accounts.yaml` and `config/csv_profiles/*.yaml` ONLY (orthogonal to `ledger/caspar.db`). Proceed to Step 3 to ingest the statement.

---

### 3. Ingesting Statements

#### A. Deterministic Standalone CSVs (Zero Cloud Exposure)
Run locally:
```bash
uv run caspar ingest [--source-dir <slug>] [<path>] --dry-run
# Review accounts, periods, txn counts, transfer links, and any exit-3 warnings -> confirm
uv run caspar ingest [--source-dir <slug>] [<path>]
```

#### B. Zero-AI Manual Paired CSV + PDF Fast Path (Zero Cloud Exposure)
Prefer this local path whenever the statement period and opening/closing balances are already in hand:
```bash
uv run caspar ingest --csv <csv> --pdf <pdf> \
  --period YYYY-MM-DD..YYYY-MM-DD --opening <amt> --closing <amt> --dry-run
# After confirmation:
uv run caspar ingest --csv <csv> --pdf <pdf> \
  --period YYYY-MM-DD..YYYY-MM-DD --opening <amt> --closing <amt>
```

#### C. Paired CSV + PDF / Brokerage Bundles / PDF-Only (`export-ai extract`)
1. **Export locally:**
   ```bash
   # Explicit pair, brokerage bundle, or consolidated multi-account PDF
   uv run caspar export-ai extract --pdf <pdf> [--csv <csv>] \
     [--positions-csv <pos_csv> --activity-csv <act_csv>] [--account <id> ...]
   # Or auto-discovered pairs
   uv run caspar export-ai extract [--source-dir <slug>]
   ```
2. **Pre-send local audit:** Note any exit `3` warnings (`REDACTION_PASS2_HIT`, `PDF_SPARSE_SUMMARY_YIELD`) and review `ai_jobs/outbox/<job_id>.md` locally (typically 1–2 pages of allowlist-filtered summary text) to verify zero Category 2 leakage and check for unexpected `NUM_XX` hits pointing to missing `account_identifiers`.
3. **Solve in `agy` (`Enable Telemetry = OFF`) strictly from `ai_jobs/outbox/<job_id>.md`:**
   - Extract `period_start`, `period_end`, `currency`, `opening_balance`, `closing_balance`, and optional `total_credits`/`total_debits` **solely from the redacted outbox text** using opaque tokens, and write `ai_jobs/inbox/<job_id>.json`.
   - Do **not** read raw PDFs or CSVs in `statements_dir` from a cloud `agy` session; Caspar's local verbatim PDF text-layer grounding and exact arithmetic reconciliation in `import-ai --dry-run` verify every number and date automatically.
4. **Dry-run, confirm, and import locally:**
   ```bash
   uv run caspar import-ai ai_jobs/inbox/<job_id>.json --dry-run
   # After confirmation:
   uv run caspar import-ai ai_jobs/inbox/<job_id>.json
   ```
   - Use `--accept-mismatch` ONLY with explicit approval to commit a non-zero reconciliation delta as `manual` (exits `3` with `RECON_MANUAL_COMMIT`).
   - If `--dry-run` exits `13` (grounding/schema error) or `14` (reconciliation mismatch), inspect details locally in `$XDG_STATE_HOME/caspar/telemetry.jsonl` by `job_id` and share only redacted diagnostics with `agy` (or commit as `manual` with `--accept-mismatch` and export a redacted `export-ai reconcile` bundle).

---

### 4. Categorization, Reconciliation & Monthly Review

All three workflows follow the same **local export → local pre-send check → `agy` (`Enable Telemetry = OFF`) solve on `outbox/` only → local `--dry-run` → confirm → local `import-ai`** boundary:

- **Uncategorized transactions (`categorize`):**
  1. **Keep sensitive descriptions local first:** Before running `export-ai categorize`, classify sensitive or identifying transactions (medical/legal providers, personal P2P payees, employer payroll strings) locally via `uv run caspar override set ...` or `uv run caspar rule add ...`. Because `export-ai categorize` exports **only** transactions with no override, no active rule match, and not marked as internal transfers, those descriptions never enter `outbox/`.
  2. Export locally (`uv run caspar export-ai categorize [--month YYYY-MM]`), check `ai_jobs/outbox/<job_id>.md`, solve in `agy` (`Enable Telemetry = OFF`) to `ai_jobs/inbox/<job_id>.json`, then run `import-ai --dry-run` and `import-ai` locally.
  3. **Shrink future exposure:** After import, graduate recurring `proposed_rules[]` into `config/rules.yaml` with `uv run caspar rule add ...` so subsequent months export progressively fewer descriptions.
- **Reconciliation mismatch (`reconcile`):**
  - Run `uv run caspar export-ai reconcile --statement <statement_id>` locally → inspect `ai_jobs/outbox/<job_id>.md` → solve patch JSON in `agy` (`Enable Telemetry = OFF`) to `ai_jobs/inbox/<job_id>.json` → local `import-ai --dry-run` → confirm → `import-ai`.
- **Qualitative monthly review (`review`):**
  - Keep `config/life_events.yaml` titles and `config/assets_liabilities.yaml` names generic (no street addresses or VINs).
  - Run `uv run caspar export-ai review --month YYYY-MM` locally → inspect `ai_jobs/outbox/<job_id>.md` → solve narrative JSON in `agy` (`Enable Telemetry = OFF`) to `ai_jobs/inbox/<job_id>.json` → local `import-ai --dry-run` → confirm → `import-ai`.

---

### 5. Post-Change Health & Backtest Verification (Local)

After **any change** to Caspar's source code (`src/`), `config/csv_profiles/*.yaml`, `config/accounts.yaml`, or `config/rules.yaml` (or after completing a monthly ingestion batch), run local non-mutating health and historical replay checks:

```bash
uv run caspar doctor
uv run caspar backtest --all
```

Scoped replay checks are also available:

```bash
uv run caspar backtest --source-dir fidelity --period 2026-10
uv run caspar backtest --institution "Chase"
uv run caspar backtest --statement <statement_id>
```

Remember: `doctor` checks current integrity, ledger health, and recent telemetry forensics without re-parsing historical PDFs; `backtest` is the orthogonal historical replay oracle (exiting `16` on any diff). Investigate and resolve any reported findings or diffs locally before running new ingestion jobs.

---

### 6. Reporting & Portable Backups (Local)

```bash
uv run caspar report --month YYYY-MM [--member <member_id|shared|everyone>]
uv run caspar export-csv <backup-out-dir>
```

Keep generated `reports/*.md`, CSV backups, and `$XDG_STATE_HOME/caspar/telemetry.jsonl` strictly local (see [`PRIVACY.md`](../../../PRIVACY.md) for backup encryption, `Deny` rules, and `.gitignore` hygiene).
