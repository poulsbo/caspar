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
| `test_ingest_csv_ofx_transfers_dedup_and_ambiguous_profile` | Multi-profile CSV match rejection, CSV + OFX/QFX (credit card & brokerage holdings) ingestion, derived statement unit pricing, duplicate SHA-256 rejection, legitimate same-day duplicate preservation, cross-account transfer pairing, and clean PDF detection. |
| `test_reconciliation_diagnostics_and_ai_reconcile_job` | Mismatch rejection & diagnostics, `--accept-mismatch` manual commit, `export-ai reconcile` PII redaction, atomic rollback on a still-mismatched patch, retry commit on the same `job_id`, and duplicate `job_id` rejection. |
| `test_offline_ai_pii_redaction_few_shot_and_override_non_clobber` | Non-switchable two-pass PII redaction (`MEMBER_*`, `ACCT_*`, `EMAIL_01`, `PHONE_01`, `NUM_01`), single-use redaction maps, post-override `few_shot_examples[]`, fenced-JSON Markdown import, unknown-token rollback, non-auto-activated proposed rules, and untouched `config/overrides.yaml`. |
| `test_virtual_accounts_life_events_mad_report_and_export_csv` | Built-in virtual `Assets` & `Liabilities` entries with proportional ownership and stale `>90d` flags, Life Event one-off isolation (`--include-one-offs` toggle), rolling Median ± MAD `Above Band` detection, de-tokenized `monthly_review` digest, single-file Markdown report output, and `export-csv`. |
