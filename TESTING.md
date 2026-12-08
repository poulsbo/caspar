# Testing Caspar

Caspar keeps its test suite intentionally minimal and **purely behavioral**. Tests exercise the public CLI entrypoint (`caspar.cli.run_cli`) against isolated temporary workspaces and real YAML/SQLite files—avoiding brittle "change-detection" tests tied to internal code structure.

## Running Tests & Static Gates

```bash
uv run pytest -v                        # Behavioral CLI test suite
uv run mypy                             # Strict static type check (+ pydantic.mypy)
uv run ruff check src/ tests/           # Lint & typing-style rules
uv run ruff format --check src/ tests/  # Formatting check
```

## Behavioral Test Inventory ([`tests/test_cli_flows.py`](tests/test_cli_flows.py))

| Test | Core Flows & Invariants Verified |
| :--- | :--- |
| `test_config_resolution_init_and_no_cwd_fallback` | Workspace resolution strictly via `--data-dir` / `CASPAR_DATA_DIR` / `~/.config/caspar.yaml` (verifies exit `2` with no CWD fallback), idempotent `init`, and `validate`. |
| `test_ingest_csv_transfers_dedup_holdings_and_ambiguous_profile` | Multi-profile CSV match rejection, bank/card/brokerage-holdings CSV ingestion, derived statement unit pricing, duplicate SHA-256 rejection, legitimate same-day duplicate preservation, cross-account transfer pairing, and clean PDF detection. |
| `test_reconciliation_diagnostics_and_ai_reconcile_job` | Mismatch rejection & diagnostics, `--accept-mismatch` manual commit, `export-ai reconcile` PII redaction, atomic rollback on a still-mismatched patch, retry commit on the same `job_id`, and duplicate `job_id` rejection. |
| `test_offline_ai_pii_redaction_few_shot_and_override_non_clobber` | Non-switchable two-pass PII redaction (`MEMBER_*`, `ACCT_*`, `EMAIL_01`, `PHONE_01`, `NUM_01`), single-use redaction maps, post-override `few_shot_examples[]`, fenced-JSON Markdown import, unknown-token rollback, non-auto-activated proposed rules, and untouched `config/overrides.yaml`. |
| `test_virtual_accounts_life_events_mad_report_and_export_csv` | Out-of-order monthly ingestion (`2026-10` → `2026-08` → `2026-11` → `2026-09`), built-in virtual `Assets` & `Liabilities` entries with proportional ownership and stale `>90d` flags, Life Event one-off isolation (`--include-one-offs` toggle), rolling Median ± MAD `Above Band` detection, de-tokenized `monthly_review` digest, single-file Markdown report output, and `export-csv` (including with malformed config YAML). |
| `test_onboard_two_step_orthogonal_and_pii_redaction` | 2-step orthogonal `caspar onboard start` → `finish` creating a new account via CLI flags with non-matching CSV/PDF names, PII redaction (zero raw PDFs attached), failed-reconciliation zero-write retry, verified config YAML creation with **zero** DB writes and **zero** inbox moves, and single-use job enforcement. |
| `test_paired_csv_pdf_extract_brokerage_grounding_and_manual_fast_path` | Paired CSV + PDF ingestion (`export-ai extract --format md` → `import-ai`) for credit-card (`Debit`/`Credit` + banners/footers) and auto-discovered brokerage Positions + Activity pairs (`transfer_row_patterns` auto-tagging + `CASH` normalization), mandatory verbatim PDF text-layer grounding (cannot be bypassed by `--accept-mismatch`), `inspect-csv`, zero-AI manual paired `ingest`, and encrypted (`qpdf`) / scanned (`ocrmypdf`) PDF rejection. |
| `test_report_sign_safe_uncategorized_stale_statements_and_coverage_note` | Sign-safe cash flow routing for uncategorized inflows/outflows (preventing negative outflows or negative `Uncategorized` spend), `Stale >45d` detection on statement-backed accounts (with Data Health Banner count), and Option A mid-month statement coverage disclosures. |
| `test_credit_card_statement_payment_auto_and_manual_linking` | Automatic 1-payment and 2-payment prepayment matching of credit card statement closing balances to funding bank outflows (marking linked payments as internal transfers before the next card statement arrives), refusal to guess on partial post-close refund discrepancies (`Unpaid >35d`), manual `caspar payment-link set/list/remove` in `config/overrides.yaml`, report table rendering, `validate`, and `statement_payment_links.csv` export. |
| `test_multi_account_csv_consolidated_pdf_and_coarse_pdf_only` | Multi-account CSV (`account_column`) + consolidated multi-account PDF onboarding and paired extraction (`export-ai extract --pdf ... --csv/--positions-csv ... --account ...`), duplicate `--account`/`pair_id` rejection, hyphenated vs. unhyphenated account identifier matching & Pass 1 middle-initial PII redaction, core money-market reinvestment sweep exclusion on `checking`, investment reconciliation without historical holdings, coarse PDF-only spousal IRA tracking, standalone multi-account Positions CSV (`--account`/`--as-of`), and atomic per-account `(account_id, file_sha256)` duplicate guards. |
| `test_multi_section_csv_non_ticker_holdings_prior_date_grounding_and_pdf_redaction` | Multi-section stacked CSV onboarding previews across all `table_section`s, rotated non-upright PDF text filtering (blocking reversed mailing addresses), Pass 1 full middle-name redaction and Pass 2 decimal-safe numeral preservation, prior-period closing-date grounding (`period_start - 1 day`), non-ticker 401(k) holdings without `symbol_column`, and account-scoped multi-section & `account_column` dual-table CSV profile disambiguation across `onboard finish`, `export-ai extract`, and `ingest`. |
| `test_unlinked_likely_credit_card_payments_missing_statement` | Missing credit card statement detection from funding-account (`brokerage`) bill-pay outflows—including autopays ruled `Internal Transfer` and unconfigured cards—while excluding already-linked payments, non-card bills, brokerage sweeps, and non-transfer overrides. |
