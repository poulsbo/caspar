# Caspar — High-Level Design

> **Status:** Approved Design Baseline (Stage 1, Rev 2)  
> **Audience:** Human operator and AI coding agents  
> **Development Model:** `DESIGN.md` (vision & scope) → `SPEC.md` (authoritative behavioral source of truth) → Agent-generated implementation

---

## 1. Purpose & Mental Model

Caspar is a lightweight, local-first, single-household personal finance CLI operated by one user on behalf of a multi-person household ($n \ge 1$). It answers four questions with minimal maintenance and minimal engineering surface area:

1. **Static State:** What is our household net worth in USD, broken down by liquidity tier, account, native currency, proportional member ownership, cross-brokerage individual equity/ETF holdings, and manual physical assets & liabilities?
2. **Cash Flow & Behavior:** How much money flowed in and out each month, and how does each spending category compare to its typical rolling baseline—without internal transfers or one-off life events distorting the signal?
3. **Transparent Rules & Overrides:** What rules govern categorization and attribution, and how can any automated inference be overridden permanently without ever being clobbered?
4. **Deferred, Optional AI:** How can we leverage frontier AI models for messy tasks (PDF extraction, long-tail categorization, assisted reconciliation, qualitative monthly review) *without* API keys, vendor lock-in, or complex LLM orchestration—and without ever trusting an LLM with arithmetic?

### Mental Model: Snapshot-Driven Balance Sheet + Cash Flow Lens
Caspar is deliberately **not** a double-entry accounting system. Instead, it separates two concerns cleanly:
- **Balance Snapshots own Static State (Net Worth):** Net worth is computed from periodic point-in-time balance snapshots of institution accounts plus dated valuation entries inside two built-in virtual accounts—**`Assets`** (physical/manual assets such as a home or vehicle) and **`Liabilities`** (non-statement/manual debts)—not by summing transactions from day 1.
- **Transactions own Cash Flow & Period Reconciliation:** Transactions verify individual statements (`opening + sum(period txns) == closing`) and measure monthly operating cash flow and category spending behavior.
- **Life Events bridge Big One-Offs:** A life event (e.g., buying a home) links a large bank cash outflow (so it does not distort monthly operating spending baselines) to initial dated entries in virtual **`Assets`** / **`Liabilities`** (or a statement-backed mortgage account) so Net Worth transitions smoothly.

### Architectural Principles
- **Spec as Source of Truth:** `SPEC.md` defines all externally observable behavior, interfaces, invariants, and contracts. Code is the implementation artifact generated and maintained by AI coding agents from `SPEC.md`, leaving internal code structure and library choices unspecified unless they affect observable behavior.
- **YAML for Human State, SQLite for Machine Ledgers:** Small, human-authored configuration, rules, manual asset/liability valuations, and transaction overrides live in Git-diffable YAML files (`config/`). High-volume, engine-managed records (statements, balance snapshots, holdings, transactions, imported review digests) live in a single ACID SQLite 3 database (`ledger/caspar.db`) with zero external database dependencies.
- **Deterministic Math, Probabilistic Semantics:** Deterministic code computes *all* balances, FX conversions, holdings rollups, transfer matches, rolling medians and Median Absolute Deviations (MADs), and reconciliation checks using exact fixed-point decimal arithmetic. AI never performs authoritative arithmetic.
- **Offline Batch AI ("Export Job" ↔ "Import Job"):** AI is a completely decoupled, optional file-in / file-out plugin. Caspar exports a self-contained, PII-redacted job bundle; you upload or paste it into any AI chat interface (Claude, Gemini, ChatGPT, or a local LLM); and Caspar imports the structured output through a strict validation and mathematical reconciliation gate.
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
        CSV["Bank & Card CSVs"]
        OFX["Bank / Card / Brokerage OFX & QFX"]
        PDF["Bank & Brokerage PDFs"]
    end

    subgraph Engine["Caspar Python CLI (uv, Strictly Typed)"]
        Ingest["Deterministic Ingest & Dedup"]
        Reconcile["Math Reconciliation, Diagnostics, FX & Transfers"]
        RulesEngine["Deterministic Rules & Override Precedence"]
        AIExport["AI Job Exporter (Built-in PII Redaction)"]
        AIImport["AI Job Importer (Validation, De-Tokenization & Math Gate)"]
        Analytics["Net Worth, Holdings & Cash Flow Analytics"]
        ReportGen["Single-File Markdown Report Generator"]
    end

    subgraph Data["Private Data Directory (YAML Configs + SQLite Ledger)"]
        Config["config/ (YAML: household, accounts, assets_liabilities, categories, rules, overrides, life_events, fx_rates, csv_profiles)"]
        Ledger[("ledger/caspar.db (SQLite: statements, balances, holdings, transactions, digests)")]
        Jobs["ai_jobs/ (outbox/, inbox/, single-use local redaction maps)"]
        Reports["reports/ (single-file Markdown reports)"]
    end

    subgraph ExternalAI["Optional Offline AI Chat (Zero API Keys)"]
        Chat["Claude / Gemini / ChatGPT (Web or Mobile)"]
    end

    CSV --> Ingest
    OFX --> Ingest
    PDF --> AIExport
    Ingest --> Reconcile
    Reconcile --> RulesEngine
    RulesEngine <--> Config
    RulesEngine <--> Ledger
    Ledger --> AIExport
    Config --> AIExport
    AIExport --> Jobs
    Jobs -- "Upload .zip or paste .md" --> Chat
    Chat -- "Download result.json" --> Jobs
    Jobs --> AIImport
    AIImport --> Reconcile
    AIImport --> Ledger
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
├── pyproject.toml             # uv project, PEP 735 dev deps, ruff, mypy, pytest (Stage 3)
├── uv.lock                    # Reproducible lockfile (Stage 3)
├── src/                       # Agent-generated Python implementation (Stage 3)
├── tests/                     # Spec-driven conformance & regression test suite (Stage 3)
├── examples/                  # Synthetic sample household data & CSV profiles (Stage 3)
└── prototypes/
    └── phase0-web-ui/         # Archived Phase 0 React/TS UI prototype & Playwright suite
```

### Private Household Data Directory (`caspar-data/`, outside the code repository)
Located via `--data-dir`, `CASPAR_DATA_DIR`, or a user config file at `~/.config/caspar.yaml` (`$XDG_CONFIG_HOME/caspar.yaml`):

```text
caspar-data/
├── config/                    # Human-owned, Git-diffable YAML (configs, virtual Assets/Liabilities, rules, overrides, FX, CSV profiles)
├── inbox/                     # Drop raw CSV, OFX, QFX, and PDF statements here
├── archive/                   # Processed statements auto-filed by YYYY-MM/
├── ledger/
│   └── caspar.db              # Single ACID SQLite 3 database (statements, balances, holdings, transactions, review digests)
├── ai_jobs/                   # Exported outbox bundles, downloaded inbox results, single-use local redaction maps
└── reports/                   # Generated single-file Markdown reports
```

Putting all human-owned files in `config/*.yaml` and all high-volume engine-managed records in `ledger/caspar.db` enforces a clean ownership boundary: automated runs never clobber human edits, multi-record updates are truly atomic, and an optional plain-text CSV export command preserves full data portability.

---

## 4. Core Capabilities

### 4.1 Statement Ingestion & Reconciliation
- **CSV (Deterministic):** Parsed locally using declarative institution profiles (column mappings, date formats, signed vs. split debit/credit conventions, skipped header/footer rows). Zero or multiple profile matches fail fast rather than guessing.
- **OFX & QFX (Deterministic):** Parsed locally for checking, savings, credit-card, and brokerage statements.
- **PDF (Offline AI Job First, Deterministic Escape Hatch):**
  - PDFs are handled via the `extract_statement` offline AI job.
  - Because deterministic parsers and AI extraction jobs share the same canonical ingestion contract, a targeted local PDF parser can be added later for any specific institution without altering downstream behavior.
- **Automated Deterministic Reconciliation & AI-Assisted Reconciliation:**
  - Every statement ingest checks bank/card balances (`opening + sum(txns) == closing`) and brokerage holdings (`sum(market_value) == closing` and `qty * price ≈ market_value`).
  - When a mismatch occurs, deterministic diagnostics automatically localize candidate root causes (sign inversions, single missing/duplicate rows, date-boundary cutoffs, running-balance divergence row, or missing brokerage cash sweep).
  - For stubborn mismatches, an optional **`reconcile`** offline AI job exports the statement context and deterministic diagnostics, and validates any AI-proposed patches against the exact same deterministic math gate before committing.

### 4.2 Static State & Cash Flow Analytics
- **Static State (USD Fixed Pivot):** Net Worth and MoM/YoY deltas across financial accounts plus the two built-in virtual accounts (**`Assets`** and **`Liabilities`**), liquidity tiers (Liquid Cash, Taxable Investments, Retirement, Real/Manual Assets, Liabilities), proportional member ownership (`everyone`, `shared`, or individual member), native-currency preservation, stale-valuation indicators, and cross-brokerage holdings rollup by symbol.
- **Statement-Authoritative Holding Prices:** Equity, ETF, fund, and bond prices are inferred strictly from periodic brokerage statements—never fetched from external quote feeds—preserving exact reconciliation with brokerage closing balances.
- **Cash Flow & Behavior:** Operating inflows, outflows, net cash flow, and savings rate excluding matched internal transfers and one-off life events (with an opt-in flag to include one-offs), plus anomalies-first Category Behavior comparing active-month spend against rolling historical median ± MAD bands.
- **Reporting Output:** Terminal summary plus a **single-file GitHub-Flavored Markdown report** with a computed **Needs Attention** section (no separate review queue state).

### 4.3 Offline AI Job Protocol & Built-In PII Redaction
Four optional, stateless job types cover all AI responsibilities:
1. **`extract` (`extract_statement`):** Extracts balances, holdings, and transactions from PDF statements.
2. **`categorize` (`categorize_batch`):** Classifies only transactions not already resolved by human overrides or active deterministic rules, supplying curated post-override few-shot examples from prior categorizations alongside active rules.
3. **`reconcile` (`reconcile_statement`):** Assists in diagnosing and proposing structured patches for statements that fail deterministic mathematical reconciliation, with every proposed patch verified deterministically before commit.
4. **`review` (`monthly_review`):** Produces a calm narrative digest and optional semantic anomaly flags from pre-computed deterministic summaries.

**Built-In, Non-Switchable PII Redaction:**
- PII redaction is **always on** and has no opt-out switch.
- Known configured entities are replaced with deterministic typed opaque tokens (`MEMBER_01`, `ACCT_CHECKING_01`, `ASSET_01`, `LIABILITY_01`, `TXN_000142`, `RULE_003`, `EVENT_001`, `STMT_01`); unrecognized PII patterns appearing in free text are replaced with distinct typed numbered tokens (`EMAIL_01`, `PHONE_01`, `NUM_01`).
- Every exported job generates a **fresh, single-use local redaction map** (never reused across different jobs and never placed inside exported bundles). AI responses refer unambiguously to tokens; Caspar resolves them deterministically on import.
- *(Transparency note for PDF extraction: Caspar redacts all exported metadata and prompts, while raw binary PDFs uploaded by the user still visually contain whatever text the issuing bank printed inside the PDF.)*

---

## 5. Type Annotations & Static Analysis Strategy

Because AI agents generate and maintain the codebase from `SPEC.md`, strict static typing and strict runtime validation at all file/AI boundaries are mandatory:

- **Runtime & Environment:** Python 3.12+, managed exclusively with **`uv`** (`pyproject.toml` + committed `uv.lock`).
- **Single Authoritative Static Type Checker:** **`mypy` in strict mode** (including strict explicit-`Any` bans, unreachable-code checks, strict equality, and strict boundary schema plugin support), paired with **`ruff`** for formatting and typing/lint enforcement.
  - All type annotations must use **standard Python typing PEPs** (PEP 484, 585, 604, 695, 735) so the codebase stays drop-in compatible with other conformant checkers (`basedpyright`, `pyrefly`, `ty`) without dual-checker churn.
- **Build-Time Type Assertions:** Enforce closed-domain exhaustiveness checks (`assert_never`) and boundary narrowing assertions (`assert_type`) verified at static-check time.
- **Zero Escape Hatches:** No explicit `Any`, no unchecked type casts, and no inline suppression comments (`# type: ignore`, `# noqa`) in core domain, analytics, or AI-job logic (any untyped third-party parser boundary is isolated in a thin adapter immediately validated into strict domain structures).
- **Exact Financial Arithmetic:** All monetary values, quantities, unit prices, and FX rates use exact fixed-point decimal arithmetic—never binary floating point.

---

## 6. Potential Future Enhancements (Out of Scope for v1)

- **Automatic PDF Page-Chunking:** Splitting long (>8–10 page) PDF statements into indexed chunks inside `extract_statement` AI jobs to prevent LLM output truncation on very large credit card statements.
- **Optional Automated LLM API Runner:** A plug-in command that feeds the exact same exported AI job bundle to an LLM API and pipes the JSON directly into the importer, keeping the offline file contract unchanged.
- **Targeted Deterministic PDF Parsers:** Pluggable per-institution local PDF extractors emitting the same canonical statement contract if any recurring PDF issuer proves noisy.
