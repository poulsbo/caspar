# Caspar

Lightweight, local-first household personal finance CLI combining human-edited **YAML** config/overrides, an ACID **SQLite 3** ledger, durable in-place statement storage, offline PII-redacted AI batch jobs, backtest replay, and single-file **Markdown** reporting.

> **Behavioral Source of Truth:** [`SPEC.md`](SPEC.md) · **Privacy & PII Policy:** [`PRIVACY.md`](PRIVACY.md) · **Operations Runbook:** [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) · **Engineering & Verification Rules:** [`AGENTS.md`](AGENTS.md) · **Behavioral Test Suite:** [`TESTING.md`](TESTING.md)

---

## Architecture & Workflow

```mermaid
flowchart LR
    U["~/.config/caspar.yaml"] --> W["Workspace & Config (config/*.yaml)"]
    S["statements_dir/<source_dir>/<YYYY>/ (in-place CSV & PDF)"] --> T["caspar doctor / scan"]
    W --> T
    T -->|"New institution or account"| OB["caspar onboard start -> ai_jobs/outbox/ -> ai_jobs/inbox/ -> onboard finish"]
    T -->|"Deterministic CSV or manual pair"| ING["caspar ingest"]
    T -->|"CSV+PDF pair / brokerage / PDF-only"| EX["caspar export-ai -> ai_jobs/inbox/ -> import-ai"]
    OB --> W
    ING --> DB["ledger/caspar.db (ACID SQLite)"]
    EX --> DB
    ING --> LOG["ops_log.jsonl + ai_jobs/applied/"]
    EX --> LOG
    OB --> LOG
    DB --> BT["caspar backtest (sandboxed replay)"]
    S --> BT
    DB --> REP["caspar report / export-csv"]
```

---

## Privacy & AI Workflow

- **Local-First Household Workspace:** All CLI commands, raw statements, configs, the SQLite ledger, local redaction maps, reports, and the external forensic telemetry log stay strictly on the local machine.
- **Redacted-Outbox Boundary (`agy` with `Enable Telemetry = OFF`):** Optional AI batch jobs emit PII-redacted `ai_jobs/outbox/` bundles (`SPEC.md` §5.1) with zero raw PDFs and zero required LLM API keys or Cloud Billing. Solve `outbox/` bundles in `agy` (`Enable Telemetry = OFF`), place tokenized JSON in `ai_jobs/inbox/`, and verify locally via schema, verbatim PDF grounding, and exact `Decimal` arithmetic before any write.
- **Policy, Runbook & Local Models:** See [`PRIVACY.md`](PRIVACY.md) for the PII threat model, accepted Tier B trade-offs, and Antigravity `Deny` rules; [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) for the step-by-step operational workflow; and [`LOCAL_AGENT.md`](LOCAL_AGENT.md) for optional on-device Ollama benchmarks and evaluation plans.

---

## Workspace Directory Layout

```text
~/.config/caspar.yaml                       # User pointer: data_dir + optional statements_dir
~/.local/state/caspar/telemetry.jsonl       # External rotated forensic telemetry log (0600, all runs)

<data-dir>/
├── config/
│   ├── household.yaml                 # Household metadata, optional default statements_dir
│   ├── accounts.yaml                  # Institution accounts & optional source_dir slugs
│   ├── assets_liabilities.yaml        # Built-in virtual Assets and Liabilities entries
│   ├── categories.yaml                # System + custom spending/income/transfer categories
│   ├── rules.yaml                     # Household Memory deterministic matching rules
│   ├── overrides.yaml                 # Authoritative human txn overrides & manual CC links
│   ├── life_events.yaml               # One-off life events excluded from operating cash flow
│   ├── fx_rates.yaml                  # Cached non-USD to USD exchange rates
│   ├── privacy.yaml                   # Optional personal PII blocklist (Pass 1 redaction)
│   └── csv_profiles/
│       └── <profile_id>.yaml          # Declarative CSV parsing & optional source_dir scope
├── statements/                        # Default statements_dir (configurable independently)
│   └── <source_dir>/                  # Slug per statement stream (e.g., fidelity/, fidelity_visa/)
│       └── <YYYY>/
│           └── <institution-named CSV & PDF files>
├── ledger/
│   └── caspar.db                      # ACID SQLite ledger with deterministic record IDs
├── ops_log.jsonl                      # Append-only operation provenance log (real runs only)
├── ai_jobs/
│   ├── outbox/                        # Redacted AI job request bundles (.md / .zip)
│   ├── inbox/                         # AI response JSON files awaiting import/finish
│   ├── applied/                       # Archival copies of applied AI job responses
│   └── .redaction_maps/               # Local token -> PII de-redaction maps
└── reports/                           # Single-file GFM monthly reports
```

- **In-Place Statements:** Source CSV and PDF documents remain untouched inside `<statements_dir>/<source_dir>/<YYYY>/`. Caspar records portable POSIX paths relative to `statements_dir` alongside SHA-256 digests and never moves or renames files.
- **Deterministic Identifiers:** Rebuilding from archived statements preserves `statement_id`, `snapshot_id`, `holding_id`, and `txn_id` hashes so `config/overrides.yaml` and `config/life_events.yaml` links never break.

---

## Quick Start

Run all Caspar CLI commands in your local terminal; pass only redacted `ai_jobs/outbox/` files to `agy` (`Enable Telemetry = OFF`):

```bash
# Install dependencies (Python 3.12+ via uv)
uv sync

# Initialize a workspace and record ~/.config/caspar.yaml
uv run caspar init ~/caspar-data --statements-dir ~/caspar-statements

# Drop institution files under <statements_dir>/<source_dir>/<YYYY>/
# Example streams:
#   ~/caspar-statements/chase/2026/Chase1234_Activity.csv
#   ~/caspar-statements/fidelity/2026/Accounts_History_Q4.csv
#   ~/caspar-statements/fidelity_visa/2026/Fidelity_Visa_2026-11.pdf

# Check workspace health/integrity/telemetry forensics and triage newly placed files
uv run caspar doctor
uv run caspar scan

# Inspect a CSV or digital PDF locally (read-only, zero workspace config required)
uv run caspar inspect-csv <path.csv>
uv run caspar inspect-pdf <path.pdf>

# Preview deterministic CSV or zero-AI manual pair ingestion (--dry-run is never logged to ops_log.jsonl)
uv run caspar ingest --dry-run
uv run caspar ingest

# Onboard an unconfigured institution or account (export locally -> solve outbox/ in agy w/ Telemetry OFF -> finish locally)
uv run caspar onboard start --csv <path> --pdf <path> --institution "Amex" --account-id amex_gold --name "Amex Gold" --type credit_card --ownership alex=1.0
uv run caspar onboard finish ai_jobs/inbox/<job_id>.json --csv <path> --pdf <path> --dry-run
uv run caspar onboard finish ai_jobs/inbox/<job_id>.json --csv <path> --pdf <path>

# Export / import offline PII-redacted AI jobs (extract, categorize, reconcile, review)
uv run caspar export-ai extract --pdf <path> --csv <path>
uv run caspar import-ai ai_jobs/inbox/<job_id>.json --dry-run
uv run caspar import-ai ai_jobs/inbox/<job_id>.json

# Replay committed statements in memory to detect parsing, balance, or matching drift
uv run caspar backtest --all

# Generate a single-file Markdown report or portable CSV export
uv run caspar report --month 2026-11
uv run caspar export-csv ~/caspar-backup-csv
```

---

## Development & Verification Gates

Caspar follows a spec-first workflow governed by [`SPEC.md`](SPEC.md) and [`AGENTS.md`](AGENTS.md). All four checks must pass cleanly before committing:

```bash
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run mypy src tests
uv run pytest -v
```
