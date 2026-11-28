# Caspar

A lightweight, local-first, single-household personal finance CLI built around human-edited YAML configuration, an ACID SQLite ledger, deterministic financial reconciliation, optional offline batch AI jobs (with built-in PII redaction), and single-file Markdown reporting.

## Specification & Design

- **[`DESIGN.md`](DESIGN.md)** — High-level architecture, dual-track mental model, and static-typing strategy.
- **[`SPEC.md`](SPEC.md)** — Authoritative behavioral and interface specification (source of truth).
- **[`prototypes/phase0-web-ui/`](prototypes/phase0-web-ui/README.md)** — Archived Phase 0 React/TypeScript web UI mockup and Playwright E2E suite.

---

## Quick Start

### Prerequisites
- Python **3.12+**
- [`uv`](https://docs.astral.sh/uv/)

### Install & Run
```bash
uv sync
uv run caspar init ~/caspar-data
```

`caspar init` creates the workspace directory tree (`config/`, `inbox/`, `archive/`, `ledger/caspar.db`, `ai_jobs/`, `reports/`) and points `~/.config/caspar.yaml` (`$XDG_CONFIG_HOME/caspar.yaml`) to it so subsequent commands work from any directory:

```bash
# Validate all YAML configs and SQLite ledger integrity
uv run caspar validate

# Drop CSV / OFX / QFX (or PDF) statements into ~/caspar-data/inbox/, then:
uv run caspar ingest

# Generate a single-file GitHub-Flavored Markdown report + terminal summary
uv run caspar report
uv run caspar report --month 2026-11 --member alex --include-one-offs
```

### Offline Batch AI Jobs (Zero API Keys Required)
All AI jobs apply **built-in, non-switchable two-pass PII redaction** with single-use per-job local redaction maps (`ai_jobs/.redaction_maps/<job_id>.json`):

```bash
# 1. Export a PII-redacted bundle (.zip or single-file .md)
uv run caspar export-ai extract                          # PDF statements in inbox/ -> .zip
uv run caspar export-ai categorize --format md           # Unmatched txns + post-override few-shot examples
uv run caspar export-ai reconcile --statement <stmt_id>  # AI-assisted reconciliation for mismatched statements
uv run caspar export-ai review --month 2026-11           # Optional calm monthly narrative digest

# 2. Upload/paste the bundle into any AI chat (Claude, Gemini, ChatGPT) and save the JSON response

# 3. Validate, de-tokenize, deterministically verify, and atomically import
uv run caspar import-ai ~/caspar-data/ai_jobs/inbox/result.json
```

### Managing Rules, Overrides, Virtual Accounts & FX
```bash
uv run caspar override set <txn_id> --category dining --member alex --one-off false
uv run caspar rule add --type merchant_map --pattern "TRADER JOE" --category groceries --member shared
uv run caspar asset set primary_home --name "Primary Residence" --category real_estate --value 650000 --date 2026-06-15 --ownership alex=0.5,jordan=0.5
uv run caspar liability set family_loan --name "Private Note" --category mortgage --value -200000 --date 2026-06-15 --ownership alex=0.5,jordan=0.5
uv run caspar life-event add --title "Home Purchase" --date 2026-06-15 --type home_purchase --txn <txn_id> --virtual-entry primary_home
uv run caspar fx set --from EUR --to USD --date 2026-11-01 --rate 1.09
uv run caspar export-csv ./backup-csvs
```

---

## Development & Verification Gates

See [`TESTING.md`](TESTING.md) for a brief overview of the behavioral CLI test suite.

```bash
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run mypy
uv run pytest -v
```
