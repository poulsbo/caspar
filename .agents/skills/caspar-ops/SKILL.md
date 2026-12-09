---
name: caspar-ops
description: Run, triage, onboard, ingest, categorize, backtest, and report Caspar household finances via the durable CLI workflow.
---

# Caspar Operations Runbook

Use this skill whenever the user wants to inspect newly placed financial statements, run Caspar ingestion/onboarding/AI batches, verify changes against historical runs, or generate household financial reports ("do your thing").

---

## Core Operational Principles

1. **Raw Statement Access Is Permitted:** You MAY read raw CSV files, inspect PDF text layers, and read YAML configs or `ai_jobs/` artifacts directly under `statements_dir` and `<data-dir>` to verify account identifiers, statement periods, balances, and `source_dir` placement. Keep PII strictly inside local workspace files and obey Caspar's PII-redacted `ai_jobs/` JSON contracts when writing AI results.
2. **Enforce `<statements_dir>/<source_dir>/<YYYY>/` Placement:**
   - Resolve workspace (`--data-dir` / `CASPAR_DATA_DIR` / `~/.config/caspar.yaml`) and `statements_dir` (`--statements-dir` / `CASPAR_STATEMENTS_DIR` / `~/.config/caspar.yaml` / `config/household.yaml`).
   - All CSV and PDF files belong under `<statements_dir>/<source_dir>/<YYYY>/` using the institution's original filenames (for example `chase/2026/`, `fidelity/2026/`, `fidelity_visa/2026/`).
   - Independent statement streams under the same parent brand MUST live in separate `<source_dir>/` directories via explicit `source_dir` on accounts and CSV profiles (e.g., `institution: "Fidelity"` with `source_dir: fidelity` for consolidated brokerage/CMA/IRA vs `institution: "Fidelity"` with `source_dir: fidelity_visa` for the standalone Rewards Visa card).
   - Never suggest ingesting files outside `statements_dir`, at the bare root of `statements_dir`, or from a mismatched `<source_dir>/`. Caspar leaves statement files permanently in place and never moves or renames them.
3. **Preview With `--dry-run` and Confirm Before Real Mutations:**
   - Before executing ANY state-mutating command (`onboard finish`, `ingest`, `import-ai`), run it with `--dry-run`, summarize the exact statements, accounts, period dates, balances, reconciliation status/deltas, categories, or YAML changes, and obtain explicit confirmation from the user.
   - Only non-dry-run mutating runs append to `ops_log.jsonl` (and archive applied AI JSON responses to `ai_jobs/applied/<job_id>.json`). `--dry-run`, `validate`, `scan`, `backtest`, `report`, `export-csv`, and `export-ai` NEVER write to `ops_log.jsonl`.
4. **Preserve Human Ownership:** Never hand-edit `config/overrides.yaml` to replace human overrides; rely on `override set` and `payment-link set` when requested.

---

## Standard Triage Workflow

### 1. Validate & Scan First (Read-Only)

Always start with:

```bash
uv run caspar validate
uv run caspar --verbose scan
```

Use `--source-dir <slug>` when focusing on a single institution stream (e.g. `uv run caspar scan --source-dir fidelity_visa`).

Review each section reported by `caspar scan`:

- **Integrity Issues:** Missing or modified committed files, or invalid `ops_log.jsonl` lines. Stop and report to the user before proceeding.
- **Placement / Unmatched Errors:** Files at bare `statements_dir`, unsupported formats, or unmapped CSVs/PDFs. Verify folder placement `<source_dir>/<YYYY>/` or whether a new account/profile must be onboarded.
- **Pending Onboarding / Unconfigured Accounts:** Runs cleanly once onboarded via Step 2 below.
- **Pending AI Extraction:** CSV+PDF pairs, brokerage bundles (`positions` + `activity` + PDF), or PDF-only statements. Handle via Step 3 below.
- **Ready Standalone CSVs:** Deterministic CSV-only accounts ready for `caspar ingest`.
- **Already Ingested:** Files already committed (including multi-month CSVs partially covering committed PDF periods alongside newly arrived PDFs).

---

### 2. Onboarding a New Institution or Account

When `scan` identifies files for a new institution or a new account inside an existing `<source_dir>/`:

1. Inspect the raw CSV header/sample and PDF statement text to identify the exact institution display name, `source_dir` slug (if different from slugified institution), account type (`checking`, `savings`, `credit_card`, `brokerage`, `retirement`, `loan`), currency, ownership weights, and account identifiers.
2. Run `caspar onboard start`:
   ```bash
   # New account
   uv run caspar onboard start \
     --account-id <slug> --name "<Name>" --institution "<Institution>" \
     [--source-dir <source_dir>] --type <type> --ownership <member=weight> \
     [--csv <transactions_or_single.csv>] [--positions-csv <positions.csv>] --pdf <statement.pdf>

   # Or attach new CSV profiles to an existing account
   uv run caspar onboard start --account <existing_account_id> --csv <csv> --pdf <pdf>
   ```
3. Inspect the redacted job bundle in `ai_jobs/outbox/<job_id>.md` (or `.zip`) and draft the proposal JSON in `ai_jobs/inbox/<job_id>.json`. If PII tokens appear in redacted text, respect the token schema; `onboard finish` resolves tokens deterministically.
4. Dry-run first, present exact proposed account/profile config and reconciliation check to the user, confirm, then apply:
   ```bash
   uv run caspar onboard finish ai_jobs/inbox/<job_id>.json --csv <csv> --pdf <pdf> --dry-run
   # After user confirmation:
   uv run caspar onboard finish ai_jobs/inbox/<job_id>.json --csv <csv> --pdf <pdf>
   ```
   Remember: `onboard finish` updates `config/accounts.yaml` and `config/csv_profiles/*.yaml` ONLY (orthogonal to `ledger/caspar.db`). Proceed to Step 3 or 4 to ingest the statement.

---

### 3. Ingesting Statements (Deterministic CSV or AI Extraction)

#### A. Deterministic Standalone CSVs
```bash
uv run caspar ingest [--source-dir <slug>] [<path>] --dry-run
# Present summary (accounts, periods, txn counts, transfer links) -> wait for confirmation
uv run caspar ingest [--source-dir <slug>] [<path>]
```

#### B. Paired CSV + PDF / Brokerage Bundles / PDF-Only (`extract`)
1. Export the redacted extraction bundle:
   ```bash
   # Explicit pair or brokerage bundle
   uv run caspar export-ai extract --pdf <pdf> [--csv <csv>] [--positions-csv <pos_csv> --activity-csv <act_csv>]
   # Or auto-discovered pairs
   uv run caspar export-ai extract
   ```
2. Read `ai_jobs/outbox/<job_id>.md` (or `.zip`) and cross-check the raw PDF/CSV in `statements_dir` so every balance, period date, total credits/debits, opening/closing balance, holdings position, and PDF transaction line has **exact verbatim grounding**.
3. Write `ai_jobs/inbox/<job_id>.json`, then dry-run and confirm before importing:
   ```bash
   uv run caspar import-ai ai_jobs/inbox/<job_id>.json --dry-run
   # After user confirmation:
   uv run caspar import-ai ai_jobs/inbox/<job_id>.json
   ```
   Use `--accept-mismatch` ONLY if the user explicitly approves committing a non-zero reconciliation delta as `manual`.

#### C. Zero-AI Manual Paired CSV + PDF Fast Path
When the user provides exact PDF opening/closing balances directly:
```bash
uv run caspar ingest --csv <csv> --pdf <pdf> --period YYYY-MM-DD..YYYY-MM-DD --opening <amt> --closing <amt> --dry-run
```

---

### 4. Categorization, Reconciliation & Monthly Review

- **Reconciliation mismatch:** Run `uv run caspar export-ai reconcile --account <account_id> --period YYYY-MM` -> write patch JSON in `ai_jobs/inbox/` -> `--dry-run` -> confirm -> `import-ai`.
- **Uncategorized transactions:** Run `uv run caspar export-ai categorize [--month YYYY-MM]` -> produce `ai_jobs/inbox/<job_id>.json` -> `--dry-run` -> confirm -> `import-ai`. Offer durable `caspar rule add ...` commands for recurring patterns.
- **Qualitative review:** Run `uv run caspar export-ai review --month YYYY-MM` -> produce `ai_jobs/inbox/<job_id>.json` -> `--dry-run` -> confirm -> `import-ai`.

---

### 5. Post-Change Backtesting & Verification

After **any change** to Caspar's source code (`src/`), `config/csv_profiles/*.yaml`, `config/accounts.yaml`, or `config/rules.yaml`, always run a non-mutating regression check across committed history:

```bash
uv run caspar validate
uv run caspar backtest --all
```

Scoped checks are also available:

```bash
uv run caspar backtest --source-dir fidelity --period 2026-10
uv run caspar backtest --institution "Chase"
uv run caspar backtest --statement <statement_id>
```

Investigate and report any reported per-statement balance, transaction, holding, or cross-statement transfer/payment-link diffs before running new ingestion jobs.

---

### 6. Reporting & Portable Backups

```bash
uv run caspar report --month YYYY-MM [--member <member_id|shared|everyone>]
uv run caspar export-csv <backup-out-dir>
```
