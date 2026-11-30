# Caspar — High-Level Design

> **Status:** Approved Design Baseline (Stage 1, Rev 3 — Mode 1 Paired CSV+PDF, 2-Step Onboarding & Priority Hierarchy)  
> **Audience:** Human operator and AI coding agents  
> **Development Model:** `DESIGN.md` (vision & scope) → `SPEC.md` (authoritative behavioral source of truth) → Agent-generated implementation

---

## 1. Purpose, Priority Hierarchy & Mental Model

Caspar is a lightweight, local-first, single-household personal finance CLI operated by one user on behalf of a multi-person household ($n \ge 1$). Its design, ingestion workflow, and reporting are governed by an explicit **4-tier priority hierarchy**:

1. **(a) Current Balances & Positions (Priority 1):** What is our household net worth in USD right now, derived from the latest verified balance and position snapshots across checking, savings, credit cards, brokerages, retirement accounts (with cross-brokerage equity/ETF holdings rollup), native currencies, proportional member ownership, and manual physical assets & liabilities—with stale snapshots surfaced explicitly?
2. **(b) Cash Flow (Priority 2):** How much money flowed in and out over successive reporting periods (typically monthly), derived deterministically from CSV (or OFX/QFX) transaction records—excluding matched internal transfers and one-off life events, and remaining accurate by transaction sign even before categorization runs?
3. **(c) Categorization & Attribution (Priority 3):** How is operating cash flow categorized and attributed across household members using transparent deterministic rules (`config/rules.yaml`), authoritative human overrides (`config/overrides.yaml`, never clobbered), and optional offline AI batch classification?
4. **(d) Anomaly Detection (Priority 4):** Which categories or transactions deviate meaningfully from typical household behavior (rolling Median ± MAD baselines and optional qualitative AI review)?

All AI-assisted tasks—new-account CSV onboarding, PDF summary anchor extraction, long-tail categorization, assisted reconciliation, and qualitative monthly review—remain **deferred, optional, and zero-API-key** via offline file-in / file-out jobs, without ever trusting an LLM with arithmetic.

### Mental Model: Snapshot-Driven Balance Sheet + Cash Flow Lens
Caspar is deliberately **not** a double-entry accounting system. Instead, it separates two concerns cleanly:
- **Balance & Position Snapshots own Static State (Priority a):** Net worth is computed from periodic point-in-time balance and holding snapshots of institution accounts plus dated valuation entries inside two built-in virtual accounts—**`Assets`** (physical/manual assets such as a home or vehicle) and **`Liabilities`** (non-statement/manual debts)—not by summing transactions from day 1.
- **CSV / OFX Transactions own Cash Flow & Period Reconciliation (Priorities b–d):** Transactions cross-verify individual statements (`opening + sum(period txns) == closing`), measure operating inflows and outflows, support categorization, and feed anomaly detection.
- **Life Events bridge Big One-Offs:** A life event (e.g., buying a home) links a large bank cash outflow (so it does not distort monthly operating spending baselines) to initial dated entries in virtual **`Assets`** / **`Liabilities`** (or a statement-backed mortgage account) so Net Worth transitions smoothly.

### Architectural Principles
- **Spec as Source of Truth:** `SPEC.md` defines all externally observable behavior, interfaces, invariants, and contracts. Code is the implementation artifact generated and maintained by AI coding agents from `SPEC.md`, leaving internal code structure and library choices unspecified unless they affect observable behavior.
- **YAML for Human State, SQLite for Machine Ledgers:** Small, human-authored configuration, CSV profiles, rules, manual asset/liability valuations, and transaction overrides live in Git-diffable YAML files (`config/`). High-volume, engine-managed records (statements, companion-file provenance, balance snapshots, holdings, transactions, imported review digests) live in a single ACID SQLite 3 database (`ledger/caspar.db`) with zero external database dependencies.
- **Deterministic Math, Probabilistic Semantics:** Deterministic code parses every CSV/OFX/QFX row and computes *all* balances, FX conversions, holdings rollups, transfer matches, rolling medians and Median Absolute Deviations (MADs), verbatim PDF text-layer grounding checks, and reconciliation checks using exact fixed-point decimal arithmetic. AI never performs authoritative arithmetic.
- **Mode 1 Paired CSV + PDF Ingestion (Zero Raw PDFs Exported):** Institutions routinely change layouts and omit opening/closing balances from CSVs, while full PDF transaction table extraction is error-prone. Mode 1 pairs **deterministic CSV parsing** (transactions and/or brokerage positions) with **authoritative digital PDF summary anchors** (period dates, opening/closing balance, optional printed totals). Caspar extracts the PDF text layer locally, redacts all PII before exporting any AI job, and enforces **mandatory Verbatim PDF Text-Layer Grounding** so fabricated digits are rejected deterministically.
- **Orthogonal CLI Operations:** Account/profile onboarding (`caspar onboard start` ↔ `caspar onboard finish`) proves CSV+PDF reconciliation and writes configuration YAML *only*—never writing to `ledger/caspar.db` or moving files from `inbox/`. Ingestion (`ingest` / `export-ai extract` ↔ `import-ai`) owns ledger mutations and archival.
- **Offline Batch AI ("Export Job" ↔ "Import Job"):** AI is a completely decoupled, optional file-in / file-out plugin. Caspar exports a self-contained, PII-redacted `.md` or `.zip` job bundle; you paste or upload it into any AI chat interface (Claude, Gemini, ChatGPT, or a local LLM); and Caspar imports the structured JSON output through strict schema, verbatim-grounding, and mathematical reconciliation gates.
- **Single-Language Simplicity:** One Python 3.12+ CLI codebase managed with `uv`, zero web server, zero frontend build chain, zero cloud sync, and strict static type checking.

### Explicit Non-Goals
- No web UI, HTML report generator, or Google Sheets integration (output is terminal summary + a single-file Markdown report).
- No live bank aggregation (Plaid / Yodlee / Finicity).
- No reporting base-currency switcher (reporting is fixed to **USD**; foreign-currency figures are preserved in native currency and converted to USD via cached FX rates).
- No real-time stock quotes, external market price feeds, intraday portfolio tracking, or tax-lot / capital-gains accounting.
- No double-entry accounting UI or zero-based envelope budgeting.
- No mandatory LLM API keys or always-on background daemon.
- No multi-user authentication, permissions, or per-member privacy ACLs.

---

## 2. System Overview

```mermaid
flowchart TD
    subgraph Inputs["Raw Periodic Statements"]
        CSV["Bank, Card & Brokerage CSVs (Transactions / Positions)"]
        OFX["Bank / Card / Brokerage OFX & QFX"]
        PDF["Digital Statement PDFs (Authoritative Summary Anchors)"]
    end

    subgraph Engine["Caspar Python CLI (uv, Strictly Typed)"]
        PdfText["Local Digital PDF Text Layer & Grounding Index"]
        Ingest["Deterministic CSV/OFX Ingest, Mode 1 Pairing & Dedup"]
        Reconcile["Verbatim Grounding, Math Reconciliation, Diagnostics, FX & Transfers"]
        RulesEngine["Deterministic Rules & Override Precedence"]
        AIExport["AI Job Exporter (Built-in PII Redaction, Zero Raw PDFs)"]
        AIImport["AI Job Importer & Onboard Finisher (Schema + Grounding + Math Gate)"]
        Analytics["Balances/Positions, Cash Flow, Categorization & Anomalies"]
        ReportGen["Single-File Markdown Report Generator"]
    end

    subgraph Data["Private Data Directory (YAML Configs + SQLite Ledger)"]
        Config["config/ (YAML: household, accounts, assets_liabilities, categories, rules, overrides, life_events, fx_rates, csv_profiles)"]
        Ledger[("ledger/caspar.db (SQLite: statements, balances, holdings, transactions, digests)")]
        Jobs["ai_jobs/ (outbox/, inbox/, single-use local redaction & grounding maps)"]
        Reports["reports/ (single-file Markdown reports)"]
    end

    subgraph ExternalAI["Optional Offline AI Chat (Zero API Keys)"]
        Chat["Claude / Gemini / ChatGPT (Web or Mobile)"]
    end

    CSV --> Ingest
    CSV --> AIExport
    OFX --> Ingest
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

## 3. Repository vs. Private Data Separation

### GitHub Repository (`poulsbo/caspar`)
```text
caspar/
├── README.md                  # Project overview & quick orientation
├── DESIGN.md                  # High-level design baseline (this document)
├── SPEC.md                    # Authoritative behavioral specification (source of truth)
├── TESTING.md                 # Concise inventory of behavioral CLI tests
├── pyproject.toml             # uv project, PEP 735 dev deps, ruff, mypy, pytest
├── uv.lock                    # Reproducible lockfile
├── src/                       # Agent-generated Python implementation
├── tests/                     # Minimal behavioral CLI test suite
└── prototypes/
    └── phase0-web-ui/         # Archived Phase 0 React/TS UI prototype & Playwright suite
```

### Private Household Data Directory (`caspar-data/`, outside the code repository)
Located via `--data-dir`, `CASPAR_DATA_DIR`, or a user config file at `~/.config/caspar.yaml` (`$XDG_CONFIG_HOME/caspar.yaml`):

```text
caspar-data/
├── config/                    # Human-owned, Git-diffable YAML (configs, virtual Assets/Liabilities, rules, overrides, FX, CSV profiles)
├── inbox/                     # Drop raw CSV, OFX, QFX, and paired PDF statements here
├── archive/                   # Processed statements (and paired PDFs) auto-filed by YYYY-MM/
├── ledger/
│   └── caspar.db              # Single ACID SQLite 3 database (statements, balances, holdings, transactions, review digests)
├── ai_jobs/                   # Exported outbox bundles, downloaded inbox results, single-use local redaction & grounding maps
└── reports/                   # Generated single-file Markdown reports
```

Putting all human-owned files in `config/*.yaml` and all high-volume engine-managed records in `ledger/caspar.db` enforces a clean ownership boundary: automated runs never clobber human edits, multi-record updates are truly atomic, and an optional plain-text CSV export command preserves full data portability.

---

## 4. Core Capabilities

### 4.1 Mode 1 Ingestion, 2-Step Onboarding & Reconciliation
- **Hardened Declarative CSV Engine (Deterministic):**
  - Parses both `transactions` and brokerage `holdings` CSVs via declarative YAML profiles in `config/csv_profiles/`.
  - Handles real-world bank/brokerage quirks deterministically: pre-header banners (`header_row_pattern`, `skip_rows`), trailing disclaimers/totals (`stop_at_blank_row`, `stop_row_pattern`), multi-table CSV sections (`table_section`), multi-account exports (`account_column`), settlement-adjusted dates (`date_extract_regex`), all three amount sign conventions (standard signed, negated card-style, split `debit`/`credit` columns), money-market cash normalization (`cash_row_patterns`), and brokerage internal trade/sweep auto-tagging (`transfer_row_patterns`, preserving every row for auditability while flagging internal trades as `Internal Transfer`).
  - Zero or multiple profile matches fail fast rather than guessing. A read-only `caspar inspect-csv <path>` helper exposes table framing, sections, and head/tail rows.
- **Mode 1 Paired CSV + PDF Ingestion (Primary Statement Path):**
  - Auto-pairs matching filename stems in `inbox/` (`<stem>.csv` + `<stem>.pdf`, or `<stem>_positions.csv` [+ `<stem>_activity.csv`] + `<stem>.pdf`) and supports explicit CLI pairing for non-matching filenames (`--csv` / `--positions-csv` / `--activity-csv` + `--pdf`).
  - Extracts the digital PDF text layer locally (rejecting encrypted PDFs with `qpdf --decrypt` guidance and scanned image-only PDFs with `ocrmypdf` guidance), redacts all PII, and exports only compact summary-page text to `export-ai extract` (default `--format md`).
  - Supports a **zero-AI manual fast path** (`caspar ingest --csv ... --pdf ... --period ... --opening ... --closing ...`) when typing two balances from a PDF is faster than pasting into AI chat.
  - Archives all paired CSV(s) and the original PDF together under `archive/YYYY-MM/` and deduplicates by both primary and companion SHA-256 digests.
- **2-Step Orthogonal Account Onboarding (`caspar onboard start` ↔ `caspar onboard finish`):**
  - Onboards a new account (configured via CLI flags) or attaches new CSV profile(s) to an existing account using a real sample CSV + PDF pair.
  - Step 1 (`onboard start`) exports PII-redacted CSV head/tail samples and local PDF summary text; Step 2 (`onboard finish`) requires the exact same file pair (SHA-256 verified), enforces Verbatim PDF Text-Layer Grounding, proves full CSV+PDF reconciliation to the penny, and atomically writes **only** `config/accounts.yaml` (if new) and `config/csv_profiles/*.yaml`—never mutating `ledger/caspar.db` or moving files from `inbox/`.
- **OFX & QFX (Deterministic):** Parsed locally for checking, savings, credit-card, and brokerage statements.
- **Verbatim Grounding, Mathematical Reconciliation & Deterministic Diagnostics:**
  - Every AI-extracted PDF monetary anchor and date must pass **Verbatim PDF Text-Layer Grounding** (cannot be bypassed by `--accept-mismatch`).
  - Every statement checks bank/card balances (`opening + sum(txns) == closing`, optional printed `total_credits`/`total_debits`, per-row running-balance chains, and dormant 0-transaction periods) and brokerage holdings (`sum(market_value) == closing` and `qty * price ≈ market_value`).
  - On mismatch, deterministic diagnostics localize candidate root causes (global/single-row sign inversions, missing/duplicate/subtotal rows, ±3-day date-boundary cutoffs, running-balance divergence row, or omitted brokerage cash sweep) and feed cleanly into an optional `reconcile` offline AI job whose patches must pass the exact same grounding and math gates before commit.
- **Credit Card Statement-to-Payment Linking (Automatic + Manual Override):**
  - Links each credit card statement's closing balance (`closing_balance < 0`) to the payment transaction(s) from the associated bank/brokerage account (or card-side payment leg if the funding bank is untracked) within a 35-day settlement window—handling both single autopay payments and multi-payment prepayments (`<= 3` payments summing to the closing balance) without guessing on partial or ambiguous amounts.
  - Authoritative manual links live in human-owned `config/overrides.yaml` (`caspar payment-link set/remove/list`) so post-close refunds, partial payments, or unusual memos can always be linked explicitly without ever being clobbered by subsequent ingests. Linked payments are immediately treated as internal transfers so paying a card never inflates operating expenses even before the next card statement arrives.

### 4.2 Analytics & Reporting (Aligned to Priorities a → d)
- **Current Balances & Positions (Priority a — USD Fixed Pivot):** Net Worth and MoM deltas across institution accounts plus built-in virtual accounts (**`Assets`** and **`Liabilities`**), liquidity tiers (Liquid Cash, Taxable Investments, Retirement, Real/Manual Assets, Liabilities), proportional member ownership (`everyone`, `shared`, or individual member), native-currency preservation, stale-snapshot indicators across **both** statement-backed accounts and manual/virtual entries, and statement-authoritative cross-brokerage holdings rollup by symbol (never externally re-priced).
- **Cash Flow (Priority b):** Calendar-month (`YYYY-MM`) operating inflows, outflows, net cash flow, and savings rate derived from CSV/OFX/QFX transactions—excluding matched internal transfers (including linked credit card statement payments) and one-off life events (with an opt-in `--include-one-offs` toggle), with sign-based inflow/outflow fallback for `Uncategorized` transactions so headline cash flow stays accurate even before categorization runs, and a concise coverage note whenever an active statement-backed account's latest statement closed before month-end.
- **Categorization & Anomaly Detection (Priorities c & d):** Strict precedence (`Human Override > Active Deterministic Rule > AI Classification > Uncategorized`), anomalies-first Category Behavior comparing active-month spend against rolling historical median ± MAD bands, and a **single-file GitHub-Flavored Markdown report** with computed **Needs Attention** tables (including credit card statement payment settlement status) and optional de-tokenized `monthly_review` narrative/anomalies.

### 4.3 Offline AI Job Protocol & Built-In PII Redaction
Five optional, stateless job types cover all AI responsibilities:
1. **`onboard` (`onboard_account`):** Proposes declarative CSV profile(s) and verifies initial PDF summary anchors for a new or existing account (config-only, strictly orthogonal to ledger ingestion).
2. **`extract` (`extract_statement`):** Extracts authoritative PDF summary anchors (period dates, opening/closing balances, optional printed credit/debit totals) from locally extracted, redacted digital PDF text layers for Mode 1 CSV+PDF pairs.
3. **`categorize` (`categorize_batch`):** Classifies only transactions not already resolved by human overrides or active deterministic rules, supplying curated post-override few-shot examples alongside active rules.
4. **`reconcile` (`reconcile_statement`):** Assists in diagnosing and proposing structured patches for statements that fail deterministic mathematical reconciliation, with every proposed patch verified against verbatim grounding and math gates before commit.
5. **`review` (`monthly_review`):** Produces a calm narrative digest and optional semantic anomaly flags from pre-computed deterministic summaries.

**Built-In, Non-Switchable PII Redaction (Zero Raw Binary PDFs Exported):**
- PII redaction is **always on** and has no opt-out switch.
- **Zero raw binary PDFs are ever exported** in Mode 1. All PDF summary text is extracted locally and scrubbed through the exact same two-pass redaction pipeline as structured metadata and CSV samples.
- Known configured entities (including pending new-account metadata during `onboard start`) are replaced with deterministic typed opaque tokens (`MEMBER_01`, `ACCT_CHECKING_01`, `ASSET_01`, `LIABILITY_01`, `TXN_000142`, `RULE_003`, `EVENT_001`, `STMT_01`); unrecognized PII patterns in free text are replaced with typed numbered tokens (`EMAIL_01`, `PHONE_01`, `NUM_01`).
- Every exported job generates a **fresh, single-use local redaction & grounding map** (never reused across jobs and never placed inside exported bundles). AI responses refer unambiguously to tokens; Caspar resolves them deterministically on import.

---

## 5. Type Annotations & Static Analysis Strategy

Because AI agents generate and maintain the codebase from `SPEC.md`, strict static typing and strict runtime validation at all file/AI boundaries are mandatory:

- **Runtime & Environment:** Python 3.12+, managed exclusively with **`uv`** (`pyproject.toml` + committed `uv.lock`).
- **Single Authoritative Static Type Checker:** **`mypy` in strict mode** (including strict explicit-`Any` bans, unreachable-code checks, strict equality, and strict boundary schema plugin support), paired with **`ruff`** for formatting and typing/lint enforcement.
  - All type annotations must use **standard Python typing PEPs** (PEP 484, 585, 604, 695, 735) so the codebase stays drop-in compatible with other conformant checkers (`basedpyright`, `pyrefly`, `ty`) without dual-checker churn.
- **Build-Time Type Assertions:** Enforce closed-domain exhaustiveness checks (`assert_never`) and boundary narrowing assertions (`assert_type`) verified at static-check time.
- **Zero Escape Hatches:** No explicit `Any`, no unchecked type casts, and no inline suppression comments (`# type: ignore`, `# noqa`) in core domain, reconciliation, analytics, redaction, or reporting code (any untyped third-party parser boundary is isolated in a thin adapter immediately validated into strict domain structures).
- **Exact Financial Arithmetic:** All monetary values, quantities, unit prices, and FX rates use exact fixed-point decimal arithmetic—never binary floating point.

---

## 6. Potential Future Enhancements (Out of Scope for Mode 1)

- **Deterministic Transaction-Level Anomaly Flagging:** Lightweight statistical/rule-based transaction-level anomaly detection (e.g., potential duplicate charges within a short window, single-transaction merchant/category outliers, or sudden recurring subscription jumps) surfaced directly in `caspar report` without requiring an AI review run.
- **PDF-Only Full Statement Extraction (Mode 3):** Full transaction-table and holdings-table extraction from redacted digital PDF text layers for PDF-only institutions or history older than bank CSV download windows (still gated by verbatim text-layer grounding and penny reconciliation).
- **Opt-In Scanned / Raw PDF Visual Fallback:** Explicit opt-in attachment of image-only PDFs (with privacy warning) when local OCR is unavailable.
- **Automatic PDF Page-Chunking:** Splitting long (>8–10 page) PDF statements into indexed chunks during full PDF extraction to prevent LLM output truncation on very large credit card statements.
- **Optional Automated LLM API Runner:** A plug-in command that feeds the exact same exported AI job bundle to an LLM API and pipes the JSON directly into `import-ai` / `onboard finish`, keeping the offline file contract unchanged.
- **Targeted Local PDF Parsers:** Pluggable per-institution deterministic local PDF extractors emitting the same canonical statement summary contract.
