# Caspar

A lightweight, local-first, single-household personal finance CLI built around human-edited YAML configuration, an ACID SQLite ledger, Mode 1 Paired CSV + PDF ingestion with verbatim text-layer grounding, deterministic reconciliation, optional offline batch AI jobs (with built-in PII redaction and zero raw binary PDFs exported), and single-file Markdown reporting.

## Documentation

- **[`SPEC.md`](SPEC.md)** — Authoritative behavioral and interface specification (*what* Caspar does; edited first on every behavioral change).
- **[`AGENTS.md`](AGENTS.md)** — Spec-first workflow, coding philosophy, static-typing gates, and testing discipline (*how* Caspar is built and maintained).
- **[`TESTING.md`](TESTING.md)** — Brief inventory of the behavioral CLI test suite.
- **[`prototypes/phase0-web-ui/`](prototypes/phase0-web-ui/README.md)** — Archived Phase 0 React/TypeScript web UI mockup and Playwright E2E suite.

---

## System Overview

```mermaid
flowchart TD
    subgraph Inputs["Raw Periodic Statements"]
        CSV["Bank, Card & Brokerage CSVs (Transactions / Positions)"]
        PDF["Digital Statement PDFs (Authoritative Summary Anchors)"]
    end

    subgraph Engine["Caspar Python CLI (uv, Strictly Typed)"]
        PdfText["Local Digital PDF Text Layer & Grounding Index"]
        Ingest["Deterministic CSV Ingest, Mode 1 Pairing & Dedup"]
        Reconcile["Verbatim Grounding, Math Reconciliation, Diagnostics, FX & Transfers"]
        RulesEngine["Deterministic Rules & Override Precedence"]
        AIExport["AI Job Exporter (Built-in PII Redaction, Zero Raw PDFs)"]
        AIImport["AI Job Importer & Onboard Finisher (Schema + Grounding + Math Gate)"]
        Analytics["Balances/Positions, Cash Flow, Categorization & Anomalies"]
        ReportGen["Single-File Markdown Report Generator"]
    end

    subgraph Data["Private Data Directory (YAML Configs + SQLite Ledger)"]
        Config["config/ (YAML: household, accounts, assets_liabilities, categories, rules, overrides, life_events, fx_rates, csv_profiles)"]
        Ledger[("ledger/caspar.db (SQLite: statements, balances, holdings, transactions, payment links, digests)")]
        Jobs["ai_jobs/ (outbox/, inbox/, single-use local redaction & grounding maps)"]
        Reports["reports/ (single-file Markdown reports)"]
    end

    subgraph ExternalAI["Optional Offline AI Chat (Zero API Keys)"]
        Chat["Claude / Gemini / ChatGPT (Web or Mobile)"]
    end

    CSV --> Ingest
    CSV --> AIExport
    PDF --> PdfText
    PdfText --> AIExport
    PdfText --> Ingest
    Ingest --> Reconcile
    Reconcile --> RulesEngine
    RulesEngine <--> Config
    RulesEngine <--> Ledger
    Ledger --> AIExport
    Config --> AIExport
    AIExport --> Jobs
    Jobs -- "Paste .md or upload .zip (Text Only)" --> Chat
    Chat -- "Save result.json" --> Jobs
    Jobs --> AIImport
    AIImport --> Reconcile
    AIImport -- "onboard finish (Config Only)" --> Config
    AIImport -- "import-ai (Ledger + Archive)" --> Ledger
    Ledger --> Analytics
    Config --> Analytics
    Analytics --> ReportGen
    ReportGen --> Reports
```

---

## Quick Start

### Prerequisites
- Python **3.12+**
- [`uv`](https://docs.astral.sh/uv/)

### Install & Initialize
```bash
uv sync
uv run caspar init ~/caspar-data
```

`caspar init` creates the workspace directory tree (`config/`, `inbox/`, `archive/`, `ledger/caspar.db`, `ai_jobs/`, `reports/`) and points `~/.config/caspar.yaml` (`$XDG_CONFIG_HOME/caspar.yaml`) to it so subsequent commands work from any directory:

```bash
# Validate all YAML configs and SQLite ledger integrity
uv run caspar validate

# Read-only CSV inspection (banners, headers, table sections, head/tail rows)
uv run caspar inspect-csv ~/caspar-data/inbox/statement.csv
```

### 2-Step Orthogonal Account Onboarding
Prove a CSV + PDF pair reconciles before writing `config/accounts.yaml` and `config/csv_profiles/*.yaml` (zero ledger writes, zero inbox moves):

```bash
# Step 1: Export a PII-redacted CSV sample + local PDF summary text bundle (.md)
uv run caspar onboard start \
  --account-id amex_gold --name "Amex Gold" --institution "American Express" \
  --type credit_card --ownership alex=1.0 --default-member alex \
  --csv ~/caspar-data/inbox/amex_nov.csv --pdf ~/caspar-data/inbox/Statement_Nov.pdf

# Step 2: Paste bundle into AI chat, save JSON response, prove reconciliation & save config
uv run caspar onboard finish ~/caspar-data/ai_jobs/inbox/onboard_result.json \
  --csv ~/caspar-data/inbox/amex_nov.csv --pdf ~/caspar-data/inbox/Statement_Nov.pdf
```

### Ingest Statements & Generate Reports
```bash
# Deterministic ingest of standalone CSVs (detects Mode 1 CSV+PDF pairs in inbox/)
uv run caspar ingest
uv run caspar ingest Portfolio_Positions_Nov-30-2026.csv --as-of 2026-11-30

# Zero-AI Mode 1 fast path for a CSV + PDF pair when typing summary balances directly
uv run caspar ingest --csv card_nov.csv --pdf card_nov.pdf \
  --period 2026-11-01..2026-11-30 --opening -200.00 --closing -350.00

# Generate single-file GitHub-Flavored Markdown report + terminal summary
uv run caspar report
uv run caspar report --month 2026-11 --member alex --include-one-offs
```

### Offline Batch AI Jobs (Zero API Keys, Zero Raw PDFs Exported)
All AI jobs apply **built-in, non-switchable two-pass PII redaction** with single-use local redaction & grounding maps (`ai_jobs/.redaction_maps/<job_id>.json`):

```bash
# 1. Export a PII-redacted bundle (.md or .zip)
uv run caspar export-ai extract                          # Mode 1 CSV+PDF pairs in inbox/ (default: .md)
uv run caspar export-ai extract --csv a.csv --pdf b.pdf  # Explicit non-matching CSV + PDF pair
uv run caspar export-ai extract --pdf oct.pdf --csv history.csv --account cma --account spouse_ira  # Consolidated PDF + coarse PDF-only account
uv run caspar export-ai categorize --format md           # Unmatched txns + post-override few-shot examples
uv run caspar export-ai reconcile --statement <stmt_id>  # AI-assisted reconciliation for mismatched statements
uv run caspar export-ai review --month 2026-11           # Optional calm monthly narrative digest

# 2. Paste/upload the bundle into any AI chat (Claude, Gemini, ChatGPT) and save the JSON response

# 3. Validate, verify verbatim PDF grounding & math reconciliation, and import atomically
uv run caspar import-ai ~/caspar-data/ai_jobs/inbox/result.json
```

### Managing Overrides, Payment Links, Rules, Virtual Accounts & FX
```bash
uv run caspar override set <txn_id> --category dining --member alex --one-off false
uv run caspar payment-link list
uv run caspar payment-link set <statement_id> --txn <txn_id> --notes "Post-close refund"
uv run caspar payment-link remove <statement_id>
uv run caspar rule add --type merchant_map --pattern "TRADER JOE" --category groceries --member shared
uv run caspar asset set primary_home --name "Primary Residence" --category real_estate --value 650000 --date 2026-06-15 --ownership alex=0.5,jordan=0.5
uv run caspar liability set family_loan --name "Private Note" --category mortgage --value -200000 --date 2026-06-15 --ownership alex=0.5,jordan=0.5
uv run caspar life-event add --title "Home Purchase" --date 2026-06-15 --type home_purchase --txn <txn_id> --virtual-entry primary_home
uv run caspar fx set --from EUR --to USD --date 2026-11-01 --rate 1.09
uv run caspar export-csv ./backup-csvs
```

---

## Development & Verification Gates

See [`AGENTS.md`](AGENTS.md) for engineering standards and [`TESTING.md`](TESTING.md) for the behavioral test inventory:

```bash
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run mypy src tests
uv run pytest -v
```
