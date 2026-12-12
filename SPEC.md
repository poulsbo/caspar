# Caspar — Behavioral & Interface Specification

> **Document Status:** Authoritative Behavioral Specification  
> **Role:** Single source of truth for Caspar's externally observable behavior, interfaces, data contracts, mathematical rules, and behavioral acceptance criteria. All behavioral changes start here first.  
> **Audience:** Human operator and AI coding agents implementing or maintaining Caspar.  
> **Normative Rule:** This document specifies *what* Caspar must do, not *how* internal code is structured. Internal module layout, class hierarchies, function/method names, internal SQL table DDL, and third-party library choices are intentionally unspecified unless explicitly required as an external interface. See [`AGENTS.md`](AGENTS.md) for coding philosophy, workflow rules, and static verification gates, and [`PRIVACY.md`](PRIVACY.md) for the PII threat model, risk taxonomy, and operational privacy policy.

The key words **MUST**, **MUST NOT**, **SHOULD**, **SHOULD NOT**, and **MAY** are used normatively.

---

## 1. Scope, Mental Model & Fixed Conventions

### 1.1 Purpose & Priority Hierarchy
Caspar is a local-first, single-household personal finance CLI governed by an explicit four-tier priority order:
- **(a) Current Balances & Positions (Priority 1):** Latest verified account balances, cross-brokerage equity/ETF holdings, and manual virtual `Assets`/`Liabilities` valuations in USD, with stale-snapshot visibility.
- **(b) Cash Flow (Priority 2):** Calendar-month operating inflows, outflows, net cash flow, and savings rate derived from CSV transactions—with matched transfers and one-off life events excluded, sign-based routing for uncategorized items, and transparent statement-coverage notes when an account's latest statement closed before month-end.
- **(c) Categorization & Attribution (Priority 3):** Deterministic rules, non-clobbered human overrides, and optional offline AI batch classification.
- **(d) Anomaly Detection (Priority 4):** Rolling category baselines using median and **Median Absolute Deviation (MAD)** plus optional qualitative AI monthly review.

To deliver these priorities, Caspar:
1. Maintains a durable household data workspace combining small, human-edited **YAML** configuration/override files with a single ACID **SQLite 3** ledger database.
2. Deterministically parses periodic **CSV** exports (transaction activity and brokerage positions) from banks, credit cards, and brokerages, and cross-reconciles them against authoritative **paired PDF statement summaries**.
3. Defers **2-step new-account onboarding**, **PDF summary extraction** (via locally extracted, PII-redacted digital text layers), **unmatched transaction categorization**, **AI-assisted reconciliation**, and **qualitative monthly review** to an optional, stateless **Offline Batch AI Job** protocol (`onboard` and `export-ai` ↔ `import-ai`) with built-in, non-switchable PII redaction, verbatim source-text grounding, and mandatory deterministic reconciliation.
4. Emits a concise terminal summary and a **single-file GitHub-Flavored Markdown report**.

### 1.2 Conceptual Mental Model (Not Double-Entry)
Caspar is deliberately **not** a double-entry ledger. Its behavioral model consists of two decoupled tracks linked only during per-statement reconciliation and one-off life-event tagging:
- **Static State (Net Worth) is Snapshot-Driven:** Net worth is computed strictly from point-in-time balance snapshots of financial accounts plus dated valuation entries inside two built-in virtual accounts—**`Assets`** (non-statement/physical assets such as a home or vehicle) and **`Liabilities`** (non-statement/manual debts). Net worth is **never** computed by summing transactions since day 1.
- **Cash Flow & Behavior is Transaction-Driven:** Transactions serve two purposes: (1) verifying the arithmetic of an individual statement period (`opening + sum(period txns) == closing`), and (2) measuring monthly operating inflows, outflows, and category spending trends.
- **Big Purchases & Life Events:** When the household acquires a physical asset (for example, buying a `$650,000` home with a `$130,000` down payment and a `$520,000` mortgage), the checking statement reflects the `-$130,000` balance change and wire transaction; the virtual **`Assets`** account holds a dated valuation entry for the home (`+$650,000`); the mortgage is tracked either as a statement-backed `loan` account or as a dated entry in virtual **`Liabilities`** (`-$520,000`); and a **Life Event** tags the `-$130,000` wire so operating cash flow and spending baselines remain undistorted while Net Worth transitions smoothly. Future value updates simply add a new dated valuation entry (no synthetic appreciation transactions).

### 1.3 Fixed Conventions
- **Reporting Currency:** Fixed to **USD**. Caspar MUST NOT provide a base-currency switching feature. Foreign-currency balances, holdings, manual asset/liability valuations, and transactions MUST preserve their native ISO-4217 currency and native amounts alongside USD conversions.
- **Exact Arithmetic:** All monetary values, share quantities, unit prices, ownership weights, and FX rates MUST use exact fixed-point decimal arithmetic. Binary floating-point arithmetic MUST NOT be used for any financial value.
- **Dates & Periods:** Calendar dates MUST use ISO-8601 `YYYY-MM-DD`. Accounting months MUST use `YYYY-MM`. Timestamps MUST use UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
- **Sign Convention:**
  - Account balances and virtual account entries: assets are positive (`>= 0`); liabilities (credit cards, statement-backed loans, and virtual `Liabilities` entries) are negative (`<= 0`).
  - Transactions: inflows (deposits, income, refunds, dividends) are positive (`> 0`); outflows (purchases, expenses, fees) are negative (`< 0`).

### 1.4 Explicit Non-Goals
Caspar MUST NOT implement:
- Any web server, web UI, HTML report generator, or Google Sheets integration.
- Live bank aggregation (Plaid, Yodlee, Finicity, screen scraping).
- Real-time market price feeds, external equity/ETF quote lookups, intraday valuations, or tax-lot / realized capital-gains accounting.
- Double-entry journal UI or zero-based envelope budgeting.
- Multi-user authentication, roles, or per-member privacy ACLs.
- Mandatory outbound LLM API calls or required API keys.

---

## 2. Conceptual Domain Model & Invariants

This section defines the domain entities and invariants that Caspar MUST enforce regardless of internal representation.

### 2.1 Household Members
- Fields: `member_id` (unique slug, e.g. `alex`), `name` (display name), `role` (`adult` | `dependent`).
- Invariant: At least one member MUST exist. `member_id` MUST NOT be the reserved filter keywords `everyone` or `shared` (case-insensitive).

### 2.2 Financial Accounts (Institution / Statement-Backed)
- Fields:
  - `account_id` (unique slug, e.g. `chase_checking`)
  - `name` (human display name)
  - `institution` (bank/brokerage name)
  - `source_dir` (optional lowercase slug `[a-z0-9_-]` identifying the account's top-level directory under `statements_dir`; defaults to the slugified `institution` name when omitted—allowing accounts such as `institution: "Fidelity"` with `source_dir: fidelity_visa` to keep independent statement streams separated)
  - `type`: `checking` | `savings` | `credit_card` | `brokerage` | `retirement` | `loan`
  - `subtype` (optional free text)
  - `account_identifiers` (optional list of known account numbers, masked suffixes, or card last-4 digits used for matching statements—normalizing hyphens and whitespace so hyphenated PDF numbers and unhyphenated CSV numbers match identically—and for Pass 1 PII redaction per Section 5.1)
  - `currency` (ISO-4217 3-letter uppercase code, e.g., `USD`, `EUR`, `GBP`, `CAD`)
  - `ownership`: map of `member_id -> decimal weight` (each weight `> 0` and `<= 1`)
  - `default_member_attribution`: `shared` or a valid `member_id`
  - `active`: boolean (default `true`)
- Invariants:
  - Every `member_id` in `ownership` MUST reference a defined household member.
  - The sum of weights in `ownership` MUST equal `1.0` exactly.
  - `account_id` MUST NOT collide with the reserved virtual account identifiers `assets` or `liabilities` (case-insensitive).
  - An account is considered **joint/shared** if and only if `ownership` contains more than one member.

### 2.3 Built-In Virtual Accounts: `Assets` and `Liabilities`
Caspar defines two built-in virtual accounts—**`Assets`** and **`Liabilities`**—to hold non-statement, manually valued balance-sheet items without creating artificial institution accounts:
- **`Assets` (Virtual Account):** Contains zero or more named physical or manual asset entries (e.g., primary residence, vehicles, private holdings, receivables).
  - Entry fields: `entry_id` (unique slug), `name`, `category` (e.g., `real_estate` | `vehicle` | `other`), `currency` (ISO-4217), `ownership` (map of `member_id -> decimal weight` summing to `1.0`), `active` (boolean, default `true`), `life_event_id` (optional), and `valuations[]` (non-empty list of dated valuation records: `as_of_date`, `value >= 0` in native currency, `source`: `manual` | `life_event`, optional `notes`).
- **`Liabilities` (Virtual Account):** Contains zero or more named non-statement / manual debt entries (e.g., private/family loans, mortgages or auto loans whose lenders do not provide downloadable statements).
  - Entry fields: `entry_id` (unique slug), `name`, `category` (e.g., `mortgage` | `auto_loan` | `personal_loan` | `other`), `currency` (ISO-4217), `ownership` (map of `member_id -> decimal weight` summing to `1.0`), `active` (boolean, default `true`), `life_event_id` (optional), and `valuations[]` (non-empty list of dated valuation records: `as_of_date`, `value <= 0` in native currency, `source`: `manual` | `life_event`, optional `notes`).
- Invariants:
  - Virtual accounts do NOT ingest statement files and do NOT hold transactions; their balance as of month `M` is the USD sum of the latest valuation (`as_of_date <= end_of_month(M)`) of each active entry, weighted by entry ownership.
  - Each `entry_id` MUST be unique across `Assets` and `Liabilities`.
  - A given debt MUST be modeled either as a statement-backed `loan` account in `accounts.yaml` OR as an entry in virtual `Liabilities` (never both).
  - Setting an entry's valuation to `0` on a disposition/payoff date (or marking `active: false` after disposal) cleanly removes its value from subsequent months while preserving historical Net Worth for prior months.

### 2.4 Categories
- Fields: `category_id` (unique slug), `name`, `kind` (`income` | `expense` | `savings_investment` | `transfer`), `is_system_default` (boolean).
- Default Categories (14): Caspar `init` MUST seed at least the following system categories:
  - `income`: `Income`
  - `expense`: `Housing`, `Groceries`, `Dining & Coffee`, `Utilities & Bills`, `Transportation`, `Healthcare`, `Childcare & Education`, `Shopping`, `Travel`, `Entertainment & Subscriptions`, `Giving/Gifts`, `Uncategorized`
  - `savings_investment`: `Investments & Savings`
  - `transfer`: `Internal Transfer`
- Invariant: `Uncategorized` and `Internal Transfer` MUST always exist and MUST NOT be deleted.

### 2.5 Statements (Ingestion Provenance)
- Fields: `statement_id`, `account_id`, `source_file` (POSIX relative path rooted at `statements_dir`, e.g., `fidelity/2026/Accounts_History.csv`), `source_format` (`csv` | `csv_pdf_pair` | `pdf_ai`), `file_sha256`, optional `companion_files[]` (additional POSIX relative paths under `statements_dir` and SHA-256 digests for paired CSV+PDF or multi-CSV brokerage bundles), `period_start`, `period_end`, `currency`, `opening_balance` (optional if source format omits it), `closing_balance` (optional if source format omits it), optional `total_credits` and `total_debits` (if printed on the statement summary), `reconciliation_status` (`verified` | `mismatch` | `manual` | `unverified_no_balance`), `reconciliation_delta` (decimal in native currency, `0.00` when verified), `provenance` (e.g., deterministic profile ID(s) or AI job IDs), `ingested_at`.
- Invariants:
  - **In-Place Source Immutability:** Statement source files reside permanently under `statements_dir` and MUST NEVER be moved or renamed by Caspar. Every committed `source_file` and `companion_files[].path` records its exact POSIX path relative to `statements_dir`.
  - **Deterministic Record IDs:** `statement_id` MUST be derived deterministically from `(account_id, file_sha256, period_end, companion_files[].sha256)` so replaying or rebuilding the ledger from archived source documents reproduces identical `statement_id` values and preserves manual payment links in `config/overrides.yaml`.
  - PDF SHA-256 digests (primary PDF-only statements and companion PDFs of paired statements) MUST be unique per account across all committed statements (`(account_id, pdf_sha256)`). CSV `file_sha256` digests MUST be unique per `(account_id, file_sha256, period_end)` so a single multi-month/quarterly CSV (such as a quarterly brokerage activity download) MAY be paired against multiple distinct monthly PDFs while attempting to re-ingest the same CSV for the same account and period (or any previously ingested PDF for the same account) MUST be rejected without mutating the ledger.
  - `period_start <= period_end`.
  - **Order-Independent Historical Loading:** Statement periods MAY be ingested in any chronological order (for example, `2026-10`, then `2026-08`, then `2026-09`); resulting IDs, balances, holdings, deduplicated transactions, cross-account transfers, credit card statement payment links, and monthly reports MUST be identical to chronological loading.

### 2.6 Balance Snapshots
- Fields: `snapshot_id` (deterministically derived from `(account_id, statement_id, as_of_date, source)`), `account_id`, `statement_id` (nullable for manual balance snapshots on institution accounts), `as_of_date`, `balance` (signed decimal in native currency), `currency`, `source` (`statement` | `manual`), `notes` (optional).
- Invariant: `currency` MUST match the referenced account's `currency`.

### 2.7 Holding Snapshots & Statement-Authoritative Pricing
- Fields: `holding_id` (deterministically derived from `(account_id, statement_id, as_of_date, symbol, occurrence)`), `account_id`, `statement_id` (nullable), `as_of_date`, `symbol` (normalized uppercase ticker, or `CASH`), `name`, `asset_class` (`etf` | `equity` | `mutual_fund` | `bond` | `cash` | `other`), `quantity` (decimal `>= 0`), `unit_price` (decimal `>= 0`, native currency), `price_source` (`statement` | `derived_from_statement` | `manual`), `market_value` (decimal `>= 0`, native currency), `currency`.
- Pricing & Reconciliation Invariants:
  - **Statement-Authoritative Pricing:** Equity, ETF, mutual fund, and bond prices MUST be sourced exclusively from periodic brokerage statements (brokerage position CSVs or `extract_statement` PDF AI jobs) as of each statement's `as_of_date`. Caspar MUST NOT fetch external market quotes and MUST NOT retroactively re-price a statement's holdings using prices from another statement or date, so holdings always reconcile strictly to the brokerage statement's printed closing balance.
  - **Derived Unit Price:** If a brokerage statement reports `quantity` (`> 0`) and `market_value` but omits an explicit `unit_price`, Caspar MUST derive `unit_price = market_value / quantity` (in high-precision decimal arithmetic) and record `price_source = derived_from_statement`.
  - Holdings from a statement snapshot represent the complete position set for that account on `as_of_date`.

### 2.8 Transactions
- Fields:
  - Identity & source: `txn_id` (stable unique ID deterministically derived from `(account_id, dedup_fingerprint)`), `account_id`, `statement_id`, `posted_date`, `dedup_fingerprint`
  - Amounts: `amount` (signed decimal in native currency), `currency`, `settled_usd_amount` (optional exact signed USD amount if printed by the statement)
  - Descriptions: `raw_description`, `normalized_merchant`, `card_member_hint` (optional)
  - Transfer & event links: `is_internal_transfer` (boolean), `transfer_pair_id` (nullable `txn_id`), `life_event_id` (nullable `event_id`)
  - Automated classification: `rule_id` (nullable `rule_id`), `auto_category_id` (nullable), `auto_member_ids` (nullable: `shared` or list of `member_id`s), `ai_category_id` (nullable), `ai_member_ids` (nullable), `ai_confidence` (nullable decimal in `[0, 1]`), `ai_job_id` (nullable)
- Invariants:
  - `txn_id` MUST be immutable once created and deterministic across full ledger rebuilds so overrides in `config/overrides.yaml`, life-event links in `config/life_events.yaml`, transfer pairs, and AI job results never lose referential integrity.
  - Duplicate transactions within the same account sharing an identical `dedup_fingerprint` MUST NOT be double-inserted across overlapping statement periods. Identical same-day/same-amount/same-merchant charges appearing multiple times within a *single* statement MUST be distinguished by an occurrence index within that statement so legitimate duplicate charges are preserved.

### 2.9 Human Overrides & Manual Payment Links (Physically Separate YAML & Authoritative)
- **Transaction Override Fields** (per overridden `txn_id` in `config/overrides.yaml`): `txn_id` (unique key), `override_category_id` (nullable), `override_member_ids` (nullable: `shared` or list of `member_id`s), `is_one_off_exception` (boolean, default `false`), `override_life_event_id` (nullable), `notes` (optional), `updated_at`.
- **Manual Credit-Card Statement Payment Links** (optional `statement_payment_links[]` list in `config/overrides.yaml`): `statement_id` (unique key referencing a `credit_card` statement), `txn_ids[]` (non-empty list of distinct payment `txn_id`s), `notes` (optional), `updated_at`.
- Invariants:
  - Every `txn_id` and `statement_id` MUST reference an existing record in `ledger/caspar.db`; each manual payment link's `statement_id` MUST belong to a `credit_card` account, and `txn_ids[]` MUST NOT include both legs of the same transfer pair (`transfer_pair_id`).
  - Automated ingestion, rule re-application, and AI job imports MUST NEVER overwrite, clear, or delete any entry in `config/overrides.yaml`.
  - Negative outflows MUST NOT be assigned a category with `kind == "income"`. Positive inflows MAY be assigned `income`, `expense` (representing refunds/credits), `savings_investment`, or `transfer`.

### 2.10 Household Memory Rules
- Fields: `rule_id`, `rule_type` (`merchant_map` | `card_member_hint` | `account_default` | `recurring_series` | `general_fact`), `pattern` (case-insensitive substring or exact key depending on type), `category_id` (nullable for `general_fact` / `card_member_hint`), `member_ids` (nullable: `shared` or list of `member_id`s), `expected_amount_min` / `expected_amount_max` / `cadence` (optional for `recurring_series`), `active` (boolean), `source` (`user_created` | `user_confirmed` | `user_override`), `notes`, `updated_at`.
- Invariant: Paused rules (`active: false`) MUST NOT be applied during deterministic classification and MUST NOT be included in exported AI categorization payloads.

### 2.11 Cached FX Rates
- Fields: `from_currency`, `to_currency`, `rate_date`, `rate` (decimal strictly `> 0` and `<= 1_000_000`, where `1 from_currency = rate * to_currency`), `source` (`statement` | `manual` | `auto`).
- Invariants:
  - `from_currency != to_currency`.
  - Zero, negative, NaN, infinite, or out-of-bounds (`< 0.000001` or `> 1_000_000`) rates MUST be rejected.
  - All non-USD currencies used by any account, virtual `Assets`/`Liabilities` entry, holding, transaction, or life event MUST have a valid conversion path to `USD` on or before the relevant date.

### 2.12 Life Events
- Fields: `event_id`, `title`, `event_date`, `event_type` (`home_purchase` | `vehicle` | `windfall` | `renovation` | `other`), `notes`, optional linked `virtual_entry_ids` (entries in virtual `Assets`/`Liabilities`), optional linked `account_ids` (e.g., a statement-backed mortgage account), and optional `linked_txn_ids`.
- Invariant: Transactions linked to a life event (either via `life_events.yaml` or `overrides.yaml`) MUST be excluded from operating cash flow and category rolling baselines by default, and included only when `--include-one-offs` is specified.

---

## 3. Configuration & Data Workspace Contract

### 3.1 User-Level Config & Workspace Resolution
Caspar separates **user-level pointer configuration** from the **household data directory** and **statement source directory** so commands work seamlessly from any working directory without passing `--data-dir` or `--statements-dir` on every call.

- **User Config File:** Located at `$XDG_CONFIG_HOME/caspar.yaml` if `XDG_CONFIG_HOME` is set and non-empty, otherwise `~/.config/caspar.yaml`.
  - Minimal YAML schema:
    ```yaml
    data_dir: ~/caspar-data
    statements_dir: ~/caspar-statements  # optional
    ```
  - Supports `~` home-directory expansion and relative paths resolved relative to the config file's parent directory.
  - If an unrecognized key is present in `~/.config/caspar.yaml`, Caspar MUST fail validation loudly (exit `2`) rather than silently ignoring typos.
- **Workspace Resolution Precedence (highest to lowest):**
  1. Explicit `--data-dir <path>` CLI option.
  2. `CASPAR_DATA_DIR` environment variable (if set and non-empty).
  3. `data_dir` in `$XDG_CONFIG_HOME/caspar.yaml` / `~/.config/caspar.yaml`.
  4. Otherwise exit `2` with an actionable error advising the user to run `caspar init <data-dir>` or set `data_dir` in `~/.config/caspar.yaml`.
- **Statements Root Resolution Precedence (highest to lowest):**
  1. Explicit `--statements-dir <path>` CLI option.
  2. `CASPAR_STATEMENTS_DIR` environment variable (if set and non-empty).
  3. `statements_dir` in `$XDG_CONFIG_HOME/caspar.yaml` / `~/.config/caspar.yaml` (if set and non-empty).
  4. `statements_dir` in `config/household.yaml` (defaults to `statements`, resolved relative to `<data-dir>`).

### 3.2 Workspace Directory Layout & Statements Source Tree
```text
<data-dir>/
├── config/
│   ├── household.yaml
│   ├── accounts.yaml
│   ├── assets_liabilities.yaml
│   ├── categories.yaml
│   ├── rules.yaml
│   ├── overrides.yaml
│   ├── life_events.yaml
│   ├── fx_rates.yaml
│   ├── privacy.yaml             # optional personal PII blocklist
│   └── csv_profiles/
│       └── <profile_id>.yaml
├── statements/                  # default statements_dir (configurable)
│   └── <source_dir>/
│       └── <YYYY>/
│           └── <institution-named CSV & PDF files>
├── ledger/
│   └── caspar.db
├── ops_log.jsonl
├── ai_jobs/
│   ├── outbox/
│   ├── inbox/
│   ├── applied/
│   └── .redaction_maps/
└── reports/
```

- **Statements Tree Organization (`<statements_dir>/<source_dir>/[<YYYY>/]<file>`):**
  - Each top-level directory beneath `statements_dir` is a lowercase slug `<source_dir>` representing one statement stream (for example, `fidelity/` for shared consolidated Fidelity accounts, `fidelity_visa/` for the independent Fidelity Rewards Visa card, or `chase/` for Chase accounts).
  - Beneath `<source_dir>/`, files are typically organized by year (`2026/`, `2027/`, etc.; optional nested subfolders such as `2026/10/` are supported when an institution reuses static filenames), retaining the institution's original filenames.
  - **Strict Containment Invariant:** Statement files passed to `onboard`, `ingest`, `export-ai extract`, `import-ai`, `scan`, and `backtest` MUST reside strictly inside `<statements_dir>/<source_dir>/`. Files located outside `statements_dir`, directly at the bare root of `statements_dir`, or under a different account's `<source_dir>/` MUST be rejected with exit `10`.

### 3.3 Storage, Format & Ownership Guarantees
- **Human-Owned YAML (`config/`):**
  - All files under `config/` are UTF-8 YAML (no BOM), human-editable, and Git-diffable.
  - `ingest`, `export-ai`, `import-ai`, `onboard start`, `doctor`, `scan`, `backtest`, and `report` MUST NEVER overwrite or strip user entries in `config/`.
  - `config/privacy.yaml` is optional (defaulting to empty lists when absent; workspace remains valid without it), validated strictly when present, and strictly excluded from all exported `ai_jobs/outbox/` bundles (never echoed raw in `outbox/`).
  - Explicit human-edit CLI helpers (`onboard finish`, `override set`, `payment-link set`/`remove`, `rule add`/`toggle`, `asset set`, `liability set`, `life-event add`, `fx set`) MUST write YAML files atomically (temporary file in same directory + atomic rename).
  - **Strict Orthogonality for Onboarding:** `onboard finish` MUST ONLY write configuration files (`config/accounts.yaml` and `config/csv_profiles/<profile_id>.yaml`), mark the onboarding job applied, and copy the applied onboarding JSON to `ai_jobs/applied/`; it MUST NOT write to `ledger/caspar.db` and MUST NOT modify or move files under `statements_dir`.
- **Engine-Managed SQLite Ledger (`ledger/caspar.db`):**
  - `ledger/caspar.db` MUST be a standard SQLite 3 database storing statements, balance snapshots, holding snapshots, transactions, imported AI monthly review digests, and committed AI job IDs.
  - Monetary and numeric columns MUST be stored losslessly without binary floating-point rounding (e.g., exact decimal text representation).
  - Foreign-key integrity MUST be enforced on every connection.
  - Every command that writes to `ledger/caspar.db` (`ingest`, `import-ai`, and `payment-link set`/`remove` when refreshing derived statement payment links and transfer flags) MUST execute its ledger writes inside a single ACID SQLite transaction so any validation or reconciliation error rolls back cleanly with **zero partial writes**.
  - Schema versioning MUST be recorded in the database so incompatible schema versions fail cleanly rather than silently corrupting data; schema upgrades use forward-only one-time migrations.
- **Durable Operation Log (`ops_log.jsonl`):**
  - `<data-dir>/ops_log.jsonl` is an append-only UTF-8 JSON Lines log written atomically after every successful, real state-mutating CLI command (`init`, `onboard finish`, `ingest` when committing one or more statements, `import-ai`, `override set`, `payment-link set`/`remove`, `rule add`/`toggle`, `asset set`, `liability set`, `life-event add`, `fx set`).
  - Each entry records: unique `op_id`, UTC `timestamp`, `caspar_version`, `git_commit` (when available), `command`, exact CLI `argv`, `inputs[]` (`role`, relative `path`, `sha256`), produced `statement_ids[]`, `job_id`, `applied_result_file` (`ai_jobs/applied/<job_id>.json` written atomically on real `onboard finish` and `import-ai`), and a concise `summary`.
  - `--dry-run` invocations, read-only commands (`doctor`, `scan`, `backtest`, `inspect-csv`, `inspect-pdf`, `report`, `export-csv`, `payment-link list`, `rule list`), export-only commands (`onboard start`, `export-ai`), `ingest` runs that commit zero statements, and failed commands MUST NOT append to `ops_log.jsonl` or write to `ai_jobs/applied/`.
- **External Forensic Telemetry Log (`telemetry.jsonl`, Outside `<data-dir>`):**
  - Distinct from `ops_log.jsonl`, Caspar writes structured, machine-readable operational telemetry for **every** CLI invocation—including read-only commands, `--dry-run` previews, exports, and failed runs—to a rotated JSON Lines file located **outside** `<data-dir>` (default `$XDG_STATE_HOME/caspar/telemetry.jsonl`, fallback `~/.local/state/caspar/telemetry.jsonl`; see Section 8).
  - Because the telemetry log lives outside `<data-dir>`, `config/`, `statements_dir`, `ledger/caspar.db`, and `ops_log.jsonl`, appending to it preserves `<data-dir>`'s strict zero-mutation guarantee for read-only, `--dry-run`, and failed commands.
- **Plain-Text Portability:** `caspar export-csv <out-dir>` MUST be able to dump all ledger tables from `ledger/caspar.db` into clean, deterministically sorted RFC 4180 UTF-8 CSV files at any time—without requiring valid `config/*.yaml` files—for ad-hoc inspection or plain-text backup.

#### Command × Workspace Data-Store Matrix
**Legend:** `R` = Reads · `W` = Writes atomically / creates · `R/W` = Reads & writes · `A` = Appends atomically (skipped under `--dry-run`) · `—` = No access / **MUST NOT** mutate  
*(Note: Every command additionally appends operational telemetry to the external rotated `telemetry.jsonl` outside `<data-dir>` unless `--no-log` or empty `CASPAR_LOG_FILE` is set; `doctor` also reads `telemetry.jsonl`.)*

| Command | `~/.config/caspar.yaml` | `config/*` (excl. overrides) | `config/overrides.yaml` | `ledger/caspar.db` | `statements_dir` | `ai_jobs/` | `ops_log.jsonl` | `reports/` / `<out-dir>` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `init` | `W`¹ | `W`¹ | `W`¹ | `W`¹ | `W`¹ | `W`¹ | `A` | `W`¹ |
| `doctor` | `R` | `R` | `R` | `R` | `R` | `R` | `R` | `—` |
| `scan` | `R` | `R` | `R` | `R` | `R` | `—` | `—` | `—` |
| `backtest` | `R` | `R` | `R` | `R` | `R` | `R` | `—` | `—` |
| `inspect-csv` \| `inspect-pdf` | `—` | `—` | `—` | `—` | `R`² | `—` | `—` | `—` |
| `onboard start` | `R` | `R` | `R` | `—` | `R`² | `W` | `—` | `—` |
| `onboard finish` | `R` | `R/W`³ | `R` | `—` | `R`² | `R/W`³ | `A`³ | `—` |
| `ingest` | `R` | `R` | `R` | `R/W`⁴ | `R` | `—` | `A`⁴ | `—` |
| `export-ai extract` | `R` | `R` | `R` | `R` | `R` | `W` | `—` | `—` |
| `export-ai categorize\|review` | `R` | `R` | `R` | `R` | `—` | `W`⁵ | `—` | `—` |
| `export-ai reconcile` | `R` | `R` | `R` | `R` | `R`⁶ | `W` | `—` | `—` |
| `import-ai` | `R` | `R` | `R` | `R/W`⁴ | `R`⁷ | `R/W`⁴ | `A`⁴ | `—` |
| `report` | `R` | `R` | `R` | `R` | `—` | `—` | `—` | `W` |
| `export-csv` | `R` | `—` | `—` | `R` | `—` | `—` | `—` | `W`⁸ |
| `override set` | `R` | `R` | `R/W` | `R` | `—` | `—` | `A` | `—` |
| `payment-link set\|remove` | `R` | `R` | `R/W` | `R/W`⁹ | `—` | `—` | `A` | `—` |
| `rule add\|toggle`, `asset set`, `liability set`, `life-event add`, `fx set` | `R` | `R/W`¹⁰ | `R` | `R`¹¹ | `—` | `—` | `A` | `—` |
| `payment-link list`, `rule list` | `R` | `R` | `R` | `R` | `—` | `—` | `—` | `—` |

1. `init` creates missing files/directories only (no overwrites without `--force`; `~/.config/caspar.yaml` updated only if absent or `--set-default`).
2. Reads the explicitly supplied file path(s) without moving or modifying them (`onboard` requires paths inside `<statements_dir>/<source_dir>/`; `inspect-csv` and `inspect-pdf` read any supplied CSV or PDF path without resolving workspace config).
3. Writes **only** `config/accounts.yaml` (if new account), `config/csv_profiles/<profile_id>.yaml`, applied job metadata (`ai_jobs/applied/`), and `ops_log.jsonl` (all skipped under `--dry-run`).
4. Skips all writes under `--dry-run`; ledger mutations execute in a single ACID transaction; `ingest` appends to `ops_log.jsonl` only when at least one statement commits.
5. `export-ai categorize` writes nothing if zero transactions need categorization.
6. Reads PDF text from `statements_dir` when the mismatched statement is PDF-backed.
7. Reads paired CSV/PDF files from `statements_dir` for `extract_statement` jobs only; `categorize`, `reconcile`, and `review` do not access `statements_dir`.
8. Writes RFC 4180 CSV dumps to `<out-dir>` only.
9. Atomically updates `config/overrides.yaml` and refreshes derived `statement_payment_links` / transfer flags in `ledger/caspar.db` in one ACID transaction.
10. Each helper atomically writes only its own YAML file (`rules.yaml`, `assets_liabilities.yaml`, `life_events.yaml`, or `fx_rates.yaml`).
11. Read for cross-store validation where applicable.

### 3.4 Declarative CSV Ingestion Profiles (`config/csv_profiles/<profile_id>.yaml`)
Caspar uses **one general declarative CSV engine** configured by per-account YAML profiles (no per-institution hardcoded parsing branches). Each profile MUST declaratively specify:
- **Identity & Account Routing:**
  - `profile_id` (unique slug)
  - `kind`: `transactions` (default) | `holdings`
  - `source_dir` (optional lowercase slug scoping filename matching to CSVs inside `<statements_dir>/<source_dir>/`, preventing generic institution filenames such as `activity.csv` from colliding across institutions)
  - Either a fixed `account_id` (single-account CSV) OR `account_column` (multi-account CSV, matching each row's account string against `config/accounts.yaml` `account_identifiers` and failing with exit `12` on unknown or ambiguous accounts)
  - `filename_patterns` (list of glob/regex patterns used to auto-match files under `statements_dir`)
- **Table Framing (Real-World Bank & Brokerage Noise):**
  - `delimiter` (default `,`), `skip_rows` (default `0`), `has_header` (default `true`)
  - Optional `header_row_pattern` (regex to scan past variable leading blank lines or account-banner rows until the real header appears)
  - Optional `stop_at_blank_row` (boolean, default `false`) and/or `stop_row_pattern` (regex to terminate cleanly before multi-line legal disclaimers, summary-total footers, or a subsequent stacked table)
  - Optional `table_section` (1-indexed table selector for multi-section CSVs that stack two or more blank-line-separated tables—such as brokerage holdings, transactions, and employer retirement plan tables—in one file)
  - Optional `ignore_row_patterns` (list of regexes to skip pending rows, informational lines, or subtotals)
- **Columns for `kind: transactions`:**
  - `date_column`, `date_format` (e.g., `%m/%d/%Y`, preferring posted/settlement dates over trade/transaction dates when both exist), optional `date_extract_regex` (e.g., to extract the leading date from settlement-adjusted double dates such as `"07/15/2026 as of 07/14/2026"`), and optional `slice_to_period` (boolean, default `true`; set `false` for statement-scoped CSV exports whose single date column is Transaction Date so early-period transactions dated 1–3 days before `period_start` are retained during paired reconciliation while preserving the PDF's authoritative `period_start` and `period_end`)
  - `description_column`
  - **Amount & Sign Convention** (normalizing all inputs to Caspar's convention: outflows negative, inflows positive):
    - Either a single `amount_column` with `negate_amount: true|false`, OR
    - Paired unsigned `debit_column` and `credit_column` (normalized as `abs(credit) - abs(debit)`)
  - Optional `category_hint_column`, `card_member_column`, `running_balance_column`, `currency_column`, `opening_balance_column`, `closing_balance_column`
  - Optional `transfer_row_patterns` (list of regexes identifying internal portfolio activity such as security buys, sells, reinvestments, and core money-market sweeps): matching rows MUST still be stored in `ledger/caspar.db` for full auditability and deterministically auto-classified as `Internal Transfer` (`is_internal_transfer = true`) unless overridden in `config/overrides.yaml`.
- **Columns for `kind: holdings` (Brokerage & Retirement Positions CSVs):**
  - `symbol_column` and/or `name_column` (at least one MUST be specified; when `symbol_column` is omitted or blank on a non-cash holding such as an employer 401(k) collective investment trust, `symbol` MUST be derived deterministically from `name_column` as trimmed uppercase), `quantity_column`, optional `unit_price_column`, `market_value_column`
  - Optional `asset_class_column`, `currency_column`
  - Optional `cash_row_patterns` (list of regexes identifying cash-sweep or pending-cash rows whose `quantity`/`unit_price` cells may contain placeholder tokens and whose `asset_class` defaults to `cash`)
- **Built-In Cell Value Normalization:**
  - Numeric/monetary cells MUST strip currency symbols and thousands separators, interpret parentheses `(123.45)` and trailing minus `123.45-` as negative, allow leading `+`, and treat explicit placeholder tokens (`--`, `n/a`, `N/A`) as empty/missing where optional (such as cash-sweep unit price/quantity).

---

## 4. CLI Interface & Behavioral Contract

All commands accept global options: `--data-dir <path>` (overrides `CASPAR_DATA_DIR` and `~/.config/caspar.yaml`), `--statements-dir <path>` (overrides `CASPAR_STATEMENTS_DIR`, `~/.config/caspar.yaml`, and `config/household.yaml`), `--log-file <path>` (overrides `CASPAR_LOG_FILE` and default `$XDG_STATE_HOME/caspar/telemetry.jsonl`), `--no-log` (disables telemetry log writes for this invocation), and `--quiet` / `--verbose`.

### 4.1 Global Exit Codes
Exit code semantics apply consistently across **all** Caspar commands so operators and automation can classify clean success, borderline warnings, and specific failure domains without scraping terminal prose:

| Exit Code | Meaning | Typical Triggers |
| :---: | :--- | :--- |
| **`0`** | Clean success | Command completed with zero errors and zero warning/borderline findings (`doctor`: `HEALTHY`). |
| **`1`** | Unexpected runtime error | Unclassified or internal runtime/I/O error (zero ledger mutations). |
| **`2`** | Usage or user-config error | Invalid CLI arguments/flags, or missing/invalid `~/.config/caspar.yaml` / workspace resolution. |
| **`3`** | Success with warnings (`BORDERLINE`) | Command completed its operation (including real commits where applicable, or `doctor` passing all hard integrity checks), **but** emitted one or more warning/borderline findings (Section 8.4), such as `--accept-mismatch` manual commits, continuity gaps, CSV ignore/slice warnings, Pass 2 redaction hits, sparse PDF allowlist yield, stale snapshots, orphaned `ai_jobs/`, or telemetry retry/drift alerts. |
| **`10`** | Workspace / integrity / placement error | Invalid `config/*.yaml` schema, SQLite FK or cross-store integrity violation, corrupt `ops_log.jsonl`, missing or SHA-256-mismatched committed source file, misplaced bare-root file, or file outside `<statements_dir>/<source_dir>/` (`doctor`: `FAILING`). |
| **`11`** | Duplicate or already-applied error | Duplicate PDF SHA-256 `(account_id, pdf_sha256)`, duplicate CSV `(account_id, file_sha256, period_end)` via explicit file argument, or re-applying an already-committed `job_id`. |
| **`12`** | Input parsing or profile-matching error | Zero or ambiguous CSV profile matches, unknown `--profile`, unknown/ambiguous `account_column` identifier, malformed CSV rows, encrypted/password-locked PDF, or image-only/scanned PDF lacking a text layer. |
| **`13`** | Grounding or AI contract error | Verbatim PDF text-layer grounding failure, unknown `job_id`/missing redaction map, AI payload schema violation, or unrecognized redaction token. |
| **`14`** | Mathematical reconciliation mismatch | Banking/card or brokerage reconciliation delta exceeds tolerance (rolled back with zero ledger mutations). |
| **`15`** | FX rate error | Missing cached FX rate on or before the required date, or invalid/out-of-bounds FX rate. |
| **`16`** | Backtest replay diff | `caspar backtest` detected one or more differences between replayed outputs and `ledger/caspar.db`. |

When multiple failure classes occur in a single invocation, Caspar MUST return the most foundational failure code (precedence: `2` > `10` > `11` > `12` > `13` > `14` > `15` > `16` > `1` > `3` > `0`) and record every individual finding in the telemetry log.

### 4.2 Commands

Caspar's read-only diagnostic and reporting commands are strictly orthogonal: **`doctor`** owns workspace health, integrity, and telemetry forensics; **`scan`** owns statement inbox triage under `statements_dir`; **`backtest`** owns sandboxed historical replay verification; and **`report`** owns monthly financial report generation.

#### `caspar init <data-dir> [--statements-dir <path>] [--force] [--set-default]`
- Creates the workspace directory tree (`config/`, `statements_dir`, `ledger/caspar.db`, `ai_jobs/{outbox,inbox,applied,.redaction_maps}/`, `reports/`), default `config/categories.yaml` (14 system categories), starter `household.yaml` (recording configured `statements_dir`, default `statements`), `accounts.yaml`, `assets_liabilities.yaml`, `rules.yaml`, `overrides.yaml`, `life_events.yaml`, `fx_rates.yaml`, and an initialized empty `ledger/caspar.db`.
- Idempotent: without `--force`, MUST NOT overwrite existing files or an existing `ledger/caspar.db`, and MUST report skipped files.
- User config file (`~/.config/caspar.yaml`): if the file does not exist yet, `init` MUST create it pointing `data_dir` to the initialized directory (plus `statements_dir` when explicitly supplied outside `<data-dir>`); if it already exists, `init` MUST NOT overwrite it unless `--set-default` is explicitly passed.
- Records the initialization in `ops_log.jsonl`.

#### `caspar doctor [--since <days>]`
- Read-only workspace health and forensic diagnostic command (subsuming all config, schema, referential integrity, `ops_log.jsonl`, and committed-file SHA-256 checks) without mutating `<data-dir>` or `statements_dir`.
- Evaluates workspace health across four orthogonal domains without re-parsing historical PDFs or replaying historical ingestion (historical replay belongs exclusively to `caspar backtest`):
  1. **Integrity & Configuration (Hard Checks):** Validates `~/.config/caspar.yaml` (if used), every YAML file in `config/` (including optional `config/privacy.yaml` when present), the existence of `statements_dir`, the absence of misplaced statement files at the bare root of `statements_dir`, the existence and SHA-256 integrity of every committed statement's `source_file` and `companion_files[]`, every line of `ops_log.jsonl` (if present), complete USD FX rate coverage in `config/fx_rates.yaml` across every non-USD currency referenced in config or ledger tables (`accounts`, `assets`, `liabilities`, `statements`, `balances`, `holdings`, and `transactions` lacking `settled_usd_amount`, checking conversion availability on or before the relevant date and reporting **all** missing currencies), and the schema, decimal bounds, and cross-store referential integrity of `ledger/caspar.db` (Section 2)—including verifying that every `txn_id` and `statement_id` in `config/overrides.yaml` exists in `ledger/caspar.db` and every `account_id` in `ledger/caspar.db` exists in `config/accounts.yaml`.
  2. **Workflow Hygiene (`ai_jobs/`):** Detects orphaned unapplied redaction maps (`ai_jobs/.redaction_maps/<job_id>.json` with `applied: false`) exceeding the normative age threshold (Section 8.5).
  3. **Ledger Quality & Freshness:** Detects non-`verified` statements (`manual` / `unverified_no_balance`), statement continuity gaps, elevated uncategorized transaction shares or `< 0.75` AI classifications, overdue/mismatched credit card statement settlements, unlinked likely credit card payments, and stale or approaching-stale balance snapshots and virtual valuations (Section 8.5).
  4. **Forensic Telemetry Log Analysis (`--since <days>`, default `30`):** Reads the external rotated telemetry log (Section 8) over the requested time window to surface operational patterns invisible in static ledger state—including retry loops on the same `job_id` or `input_set_hash`, recent unresolved command error spikes, recent CSV ignore/slice spikes or profile drift, sparse PDF allowlist yield, and Pass 2 redaction hits. Gracefully skips entries from unrecognized schema versions (`v`) and reports any skipped count.
- Emits a concise, grouped terminal verdict (`HEALTHY`, `BORDERLINE`, or `FAILING`) listing each finding's `finding.code`, affected subject, concise guidance, and relevant telemetry `run_id`(s) for deeper post-mortem inspection.
- Exits `0` if `HEALTHY` (zero errors and zero warnings), `3` if `BORDERLINE` (zero hard errors, one or more warnings), or `10` if `FAILING` (one or more hard integrity/config/SHA-256/placement violations).

#### `caspar scan [--source-dir <slug>]`
- Read-only statement inbox triage across `statements_dir` (or `<statements_dir>/<source_dir>` when `--source-dir` is given; fails with exit `10` if the specified `--source-dir` directory does not exist) without mutating any config, ledger, or statement files. Focused on actionable work-queue classification rather than workspace-wide config/ledger/SHA-256 validation (which belongs to `caspar doctor`).
- Classifies discovered CSV/PDF files under `statements_dir` into:
  1. **Misplaced Files:** Any CSV/PDF placed directly at the bare root of `statements_dir` without a `<source_dir>/` folder.
  2. **Needs Onboarding:** Top-level `<source_dir>` folders with zero configured accounts, CSVs matching zero CSV profiles, or multi-account CSVs containing rows whose `account_column` identifier does not match any configured account.
  3. **Pending Extraction (PDF / CSV+PDF):** Unprocessed PDFs (not yet committed for matching accounts in that `<source_dir>`) alongside candidate matching CSVs in the same `<source_dir>` (exact stem matches and date-range / subfolder candidates).
  4. **Ready for Deterministic Ingest:** Standalone CSVs matching a CSV profile that have uncommitted account/period slices and are not paired with an unprocessed PDF. Slice coverage uses the same contract as directory `caspar ingest` (without `--as-of`): a holdings CSV slice is covered when any committed statement (`csv` or `csv_pdf_pair`) for that account shares the CSV's SHA-256; a transactions CSV slice is covered on an exact `(account_id, file_sha256, period_end)` match or when a committed `csv_pdf_pair` statement for that account shares its SHA-256 and encloses its transaction date span.
  5. **Already Ingested:** Files whose PDF/CSV hashes are already committed/covered in `ledger/caspar.db` (disclosing partial coverage when a consolidated PDF covers multiple configured accounts and only a subset is committed).
- Exits `10` if any misplaced root file or missing `--source-dir` error is found; exits `3` if borderline warnings are raised (e.g., partial consolidated-PDF coverage); otherwise exits `0`.

#### `caspar backtest [--all | --institution <name> | --source-dir <slug> | --account <account_id> | --period YYYY-MM | --statement <statement_id>]`
- Read-only sandbox verification against committed statements in `ledger/caspar.db` using the current code, current `config/`, and original source files under `statements_dir` (requiring `--all` or at least one filter flag; exits `2` if none supplied). Orthogonal to `caspar doctor`: `backtest` is the dedicated command that re-extracts PDFs and replays historical statement ingestion.
- Replays every matching committed statement inside an isolated in-memory/temporary sandbox (with zero writes to `ledger/caspar.db`, `config/`, `statements_dir`, or `ops_log.jsonl`):
  1. Verifies file existence and SHA-256 digests of `source_file` and all `companion_files`.
  2. For AI-extracted (`extract_statement`) statements backed by a digital PDF, re-runs local PDF text-layer extraction, financial-summary allowlist filtering, and verbatim PDF grounding against the statement's recorded period, balances, and totals.
  3. Re-parses CSV(s), applies any recorded `reconcile` AI job patches (`ai_jobs/applied/<job_id>.json`), re-runs deterministic reconciliation and deduplication, and re-evaluates active deterministic rules, cross-account transfer pairs, and credit card statement payment links.
  4. Compares canonical statement outputs (`reconciliation_status`, `reconciliation_delta`, closing balance snapshot, holdings, transactions, rule classifications, and transfer / payment links involving backtested statements) against `ledger/caspar.db` and prints exact field-level diffs on any mismatch (tagging rule classification differences explicitly).
- Exits `0` if at least one statement matched with zero diffs and zero warnings (`3` if zero diffs but borderline warnings were emitted); exits `16` if any replay diff occurred; exits `10` on missing/modified source files or zero matching statements.

#### `caspar onboard start` & `caspar onboard finish` (2-Step Orthogonal Account Onboarding)
Caspar provides a dedicated 2-step offline-AI workflow to onboard a new account and/or CSV profile(s) from a sample CSV + PDF pair inside `<statements_dir>/<source_dir>/` (filenames need NOT match) and **mathematically prove** the generated CSV profile reconciles before saving any configuration:

- **`caspar onboard start`:**
  - Account specification (choose one):
    - Existing account: `--account <account_id>` (must exist in `config/accounts.yaml`), OR
    - New account via flags: `--account-id <slug> --name <name> --institution <name> [--source-dir <slug>] --type <checking|savings|credit_card|brokerage|retirement|loan> --currency <CCY> --ownership <member=weight,...> --default-member <shared|member_id> [--identifier <id>...]` (multiple `--identifier` flags allowed; fails with exit `10` if `account_id` already exists, collides with `assets`/`liabilities`, or ownership weights do not sum to `1.0`). When `--source-dir` is omitted for a new account, it defaults to the `<source_dir>` containing the supplied sample files.
  - Sample file pair (all supplied paths MUST reside in the same `<statements_dir>/<source_dir>/`; filenames need NOT match):
    - Banking / Credit Card (or single dual-table brokerage CSV): `--csv <path> --pdf <path>`
    - Brokerage (separate Positions and Activity CSVs): `--positions-csv <path> [--activity-csv <path>] --pdf <path>`
  - Options: `[--format md|zip]` (default `md`), `[--summary-pages <N>]` (default `2`; integer `>= 1`, failing with exit `2` at the CLI boundary otherwise), `[--output <path>]`.
  - Behavior:
    1. Verifies every supplied file resides under `<statements_dir>/<source_dir>/` matching the target account's `source_dir`.
    2. Verifies the PDF is not password-locked (if encrypted, fails with exit `12` and advises decrypting locally) and probes for an embedded digital text layer (if image-only/scanned, fails with exit `12` and advises running local OCR with `--skip-text --deskew --rotate-pages --oversample 300`).
    3. Computes and records SHA-256 digests of every supplied CSV and PDF in a fresh, single-use local redaction map at `ai_jobs/.redaction_maps/<job_id>.json`.
    4. Extracts a compact raw sample of each CSV (first ~25 lines + last ~15 lines for single-section CSVs, or a compact labeled preview of every blank-line-separated `table_section` when multiple sections exist—so headers, diverse rows, footers, disclaimers, and middle stacked tables are all visible) and layout-preserved text from the PDF's summary pages locally.
    5. Runs **mandatory Pass 1 + Pass 2 PII redaction** across all CSV samples and PDF summary text—explicitly including any newly supplied `--account-id`, `--name`, `--institution`, and `--identifier` values (plus any entries configured in optional `config/privacy.yaml`) in Pass 1 so zero sensitive identifiers or raw PDFs leave the machine. Prints a concise local-only terminal redaction audit summary of Pass 1 and Pass 2 replacement counts; emits an explicit terminal warning (advising the operator to register missing `account_identifiers` or `config/privacy.yaml` entries before handing the bundle to `agy`) and exits `3` (`REDACTION_PASS2_HIT`) whenever Pass 2 fires (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, `ADDR_XX`), or exits `3` if PDF allowlist yield is sparse (`PDF_SPARSE_SUMMARY_YIELD`).
    6. Writes an offline AI job bundle (`job_type: "onboard_account"`) into `ai_jobs/outbox/` (or `--output`) with **zero** mutations to `config/`, `ledger/caspar.db`, `statements_dir`, or `ops_log.jsonl`.

- **`caspar onboard finish <result-path> (--csv <path> | --positions-csv <path> [--activity-csv <path>]) --pdf <path> [--dry-run] [--force]`:**
  - **Strict Orthogonality:** ONLY verifies and writes account/profile YAML configuration (`config/accounts.yaml` if creating a new account + `config/csv_profiles/<profile_id>.yaml`, scoping each saved profile to the account's `source_dir`), marks `<job_id>` applied, copies the applied result JSON to `ai_jobs/applied/<job_id>.json`, and logs the operation to `ops_log.jsonl`. MUST NOT write to `ledger/caspar.db` and MUST NOT move or modify files in `statements_dir`.
  - Verification Gates (all MUST pass before writing any file):
    1. Resolves `job_id` in `ai_jobs/.redaction_maps/<job_id>.json` (rejects unknown `job_id`s with exit `13` and already-applied `job_id`s with exit `11`; allows retries while unapplied).
    2. Verifies every supplied CSV and PDF resides under `<statements_dir>/<source_dir>/` and matches the exact SHA-256 digests sampled in `onboard start`.
    3. Validates the AI-proposed `csv_profiles[]` against Section 3.4, verifies every supplied CSV uniquely matches its proposed profile's `filename_patterns` for the target account without ambiguous collision against existing profiles in that `source_dir`, and refuses to overwrite an existing `profile_id` unless `--force` is passed.
    4. Parses the **entire** local CSV file(s) using the proposed profile(s) (when `account_column` is set for a multi-account CSV, filters strictly to rows matching the target account so accounts in a multi-account export can be onboarded incrementally).
    5. Runs **Verbatim PDF Text-Layer Grounding** (Section 6.2) on every balance, total, and date in the AI-extracted `pdf_summary`.
    6. Runs **Cross-Source Arithmetic Reconciliation** (Section 6.2) between the parsed CSV(s) and `pdf_summary`:
       - Banking / Credit Card: `PDF.opening_balance + sum(CSV.transactions in [period_start, period_end]) == PDF.closing_balance` (within `$0.01`) plus optional `total_credits`/`total_debits`.
       - Brokerage / Retirement: `sum(Positions_CSV.market_value) == PDF.closing_balance` (within tolerance) and `quantity * unit_price ≈ market_value` per holding when a Positions CSV is supplied, plus clean parsing of optional Activity CSV (reporting rows auto-tagged as `Internal Transfer`).
  - On any failure: writes **zero files** under `<data-dir>`, prints exact deterministic diagnostics (sign inversion, date-boundary leakage, column mismatch, or ungrounded PDF value), keeps `<job_id>` active for retry, and exits with the matching domain code (`10`–`14`).
  - On pass: unless `--dry-run`, atomically appends the new account to `config/accounts.yaml` (if new), atomically writes each `config/csv_profiles/<profile_id>.yaml` (with `source_dir` set), marks `<job_id>` applied, saves `ai_jobs/applied/<job_id>.json`, appends to `ops_log.jsonl`, and prints the saved configuration summary (exiting `3` if borderline warnings were emitted, else `0`).

#### `caspar ingest [<path>] [--source-dir <slug>] [--profile <profile_id>] [--positions-profile <profile_id>] [--activity-profile <profile_id>] [--account <account_id>] [--pdf <path>] [--csv <path>] [--positions-csv <path>] [--activity-csv <path>] [--period YYYY-MM-DD..YYYY-MM-DD] [--as-of YYYY-MM-DD] [--opening <dec>] [--closing <dec>] [--total-credits <dec>] [--total-debits <dec>] [--currency <CCY>] [--accept-mismatch] [--dry-run]`
- Scans `statements_dir` (or `<path>` / `--source-dir <slug>` inside `statements_dir`) for statement files, or ingests an explicitly supplied CSV + PDF bundle inside `<statements_dir>/<source_dir>/` (supporting **non-matching filenames** via `--csv`/`--positions-csv`/`--activity-csv` + `--pdf`, dual-table brokerage CSVs with `table_section` for both single-account and `account_column` profiles, multi-account CSVs sliced to `--account`, or coarse PDF-only balance summaries via `--account <id> --pdf <path> --period ... --closing ...`).
- Paths outside `statements_dir` or at the bare root of `statements_dir` MUST be rejected with exit `10`.
- For standalone Positions CSV ingestion (`caspar ingest <positions.csv> --as-of YYYY-MM-DD`), `--as-of` sets the authoritative snapshot date for all accounts parsed from that file (defaulting to today if omitted).
- **Paired CSV + PDF Detection & Directory Idempotency:**
  - Automatically detects matching CSV + PDF pairs sharing a filename stem within the same directory (`<stem>.csv` + `<stem>.pdf`, or `<stem>_positions.csv` [+ `<stem>_activity.csv`] + `<stem>.pdf`).
  - During directory scans, already-committed PDFs (with matching SHA-256 for an account in that `source_dir`) and already-covered standalone CSV slices are skipped cleanly so repeated directory `ingest` runs remain idempotent and aligned with `caspar scan`: a holdings CSV slice is covered when any committed statement (`csv` or `csv_pdf_pair`) for that account shares the CSV's SHA-256 and `--as-of` is omitted (or matches `(account_id, file_sha256, period_end)` when `--as-of` is explicitly passed); a transactions CSV slice is covered on an exact `(account_id, file_sha256, period_end)` match or an enclosing `csv_pdf_pair` statement sharing its SHA-256. Unonboarded `<source_dir>` folders with zero configured accounts are left for `caspar scan` / `onboard`. When an explicit file path is passed, duplicate SHA-256/period ingestion MUST fail with exit `11`.
  - When an unprocessed CSV in a scanned directory has a paired PDF and manual summary anchors (`--opening`/`--closing`/`--period` or `--as-of`/`--closing`) are **not** supplied, `ingest` reports the pair and instructs the user to run `caspar export-ai extract` (or pass explicit summary flags for the zero-AI fast path) rather than committing an unverified CSV.
  - When explicit summary flags ARE supplied alongside `--pdf`, `ingest` runs the full paired cross-reconciliation gate (Section 6.2) and commits atomically as `source_format = csv_pdf_pair` (or `pdf_ai` when PDF-only) without moving files.
- **CSV Profile Matching:**
  - If `--profile <profile_id>` is supplied, uses that profile (failing with exit `12` if unknown).
  - Otherwise matches filename against `filename_patterns` across `config/csv_profiles/*.yaml`, excluding profiles scoped to a different `source_dir` (either explicitly via profile `source_dir` or via bound account's `resolved_source_dir`). When a target account is known (e.g., via `--account` or onboarding), profiles bound to a different `account_id` are excluded, and when multiple filename-matching profiles target distinct `table_section`s, Caspar disambiguates deterministically to the unique section containing rows for that account.
  - MUST fail with exit `12` and an actionable error if **zero** profiles match OR if **multiple** profiles remain ambiguous (listing all conflicting `profile_id`s and advising the user to pass `--profile <profile_id>`, `--account <account_id>`, or narrow the filename patterns).
- **Unpaired PDF:** Reports each unprocessed unpaired PDF found during scan and advises pairing it with its CSV or running `caspar export-ai extract --pdf <path> --account <account_id>` for coarse PDF-only balance extraction.
- **Processing Pipeline per Deterministic / Paired Statement:**
  1. Compute SHA-256 of primary file (and paired PDF when present); reject duplicate PDF SHA-256 for the target account (`(account_id, pdf_sha256)`) or duplicate CSV SHA-256 for the same account and period (`(account_id, file_sha256, period_end)`) with exit `11`.
  2. Parse statement metadata, balances, holdings (if brokerage Positions CSV), and transactions (allowing `0` transactions cleanly when `opening_balance == closing_balance` or for dormant/investment accounts), recording exact POSIX relative paths under `statements_dir` and logging parser row counters to telemetry.
  3. Run automated deterministic reconciliation and diagnostics (Section 6.2). If a mismatch exceeds tolerance:
     - Default: roll back without mutating `ledger/caspar.db`, print the exact delta and deterministic diagnostic findings, and advise running `caspar export-ai reconcile` (or `--accept-mismatch`), then exit `14`.
     - With `--accept-mismatch`: commit with `reconciliation_status=manual`, record `reconciliation_delta` (surfaced automatically in the report's Needs Attention section), emit `RECON_MANUAL_COMMIT`, and exit `3`.
  4. Deduplicate transactions against existing account transactions using deterministic fingerprints and assign deterministic IDs.
  5. Auto-classify transactions matching profile `transfer_row_patterns` as `Internal Transfer` (`is_internal_transfer = true`), then match cross-account internal transfers (Section 6.3).
  6. Apply active deterministic `config/rules.yaml` rules (Section 6.7), leaving `config/overrides.yaml` untouched.
  7. Commit all records inside one ACID SQLite transaction, leaving all source files untouched in place under `statements_dir`, and append one entry to `ops_log.jsonl` when one or more statements commit (all skipped under `--dry-run`). Exits `3` if any borderline warning was raised during the run, else `0`.

#### `caspar export-ai <extract|categorize|reconcile|review> [--source-dir <slug>] [--month YYYY-MM] [--format zip|md] [--output <path>]`
- Generates an offline AI Job bundle in `ai_jobs/outbox/` (or `--output`) with **mandatory, non-switchable PII redaction** and a **fresh single-use redaction map** (Section 5). `--format` defaults to `md` for `extract` and `zip` for `categorize`, `reconcile`, and `review`. Whenever a bundle is exported, prints a concise local-only terminal redaction audit summary of Pass 1 and Pass 2 replacement counts; emits an explicit terminal warning (advising the operator to register missing `account_identifiers` or `config/privacy.yaml` entries before handing the bundle to `agy`) and exits `3` (`REDACTION_PASS2_HIT`) whenever Pass 2 fires (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, `ADDR_XX`), or exits `3` on other borderline warnings (such as `PDF_SPARSE_SUMMARY_YIELD`); otherwise exits `0`.
- `extract` (**Paired CSV + PDF Summary Extraction & Consolidated Multi-Account PDF Extraction**):
  - Auto-discovers unprocessed matching CSV + PDF pairs under `statements_dir` (or `<statements_dir>/<source_dir>` when `--source-dir` is passed, skipping PDFs already committed in `ledger/caspar.db`) by shared filename stem within a directory (banking/card `<stem>.csv` + `<stem>.pdf`, or brokerage `<stem>_positions.csv` [+ `<stem>_activity.csv`] + `<stem>.pdf`), AND accepts explicit CLI pairing inside `<statements_dir>/<source_dir>/` for **non-matching filenames** and **consolidated multi-account PDFs**:
    - `--csv <path> --pdf <path>` (single-account or multi-account CSV profile with `account_column`),
    - `--positions-csv <path> [--activity-csv <path>] --pdf <path>` for brokerages,
    - repeatable `--account <account_id>` alongside `--pdf <path>` (with or without `--csv`/`--positions-csv`/`--activity-csv`) to extract multiple accounts from one consolidated PDF in a single job—pairing each account with its sliced CSV rows when available, or exporting a **coarse PDF-only balance summary** (`pdf_balance_summary`) for accounts tracked without CSVs (such as spousal IRAs or dormant accounts), plus optional `[--summary-pages <N>]` (default `2`; integer `>= 1`, failing with exit `2` at the CLI boundary otherwise).
  - For every paired or consolidated PDF: checks encryption (fails cleanly with exit `12` if password-locked), probes for a digital text layer (fails cleanly with exit `12` and local OCR guidance if image-only), extracts layout-preserved text from the summary pages locally (including shared PDF text once when multiple target accounts reference the same consolidated PDF), runs **Pass 1 + Pass 2 PII redaction** directly on the extracted text, and records a local verbatim-grounding index + file SHA-256 digests + relative statement paths in `ai_jobs/.redaction_maps/<job_id>.json`.
  - Exports **zero raw binary PDFs**—supporting both `--format md` (copy-pasteable single Markdown file) and `--format zip`.
- `categorize`: Packages ONLY transactions that currently have no human override, are not internal transfers, and have no active deterministic rule match (scoped to `--month` if given, otherwise all uncategorized transactions), along with active redacted `rules.yaml`, `categories.yaml`, redacted member tokens, and **curated redacted post-override few-shot examples** from previously categorized transactions (Section 5.3). Exits `0` cleanly without writing an empty bundle if zero transactions need categorization.
- `reconcile`: Exports a reconciliation assistance bundle for a mismatched statement (`--statement <statement_id>`). Includes balances, exact delta, deterministic diagnostic findings (Section 6.2), redacted parsed rows/holdings, and redacted PDF text-layer excerpts when backed by a PDF under `statements_dir`.
- `review`: Packages a pre-computed deterministic monthly summary (Section 6) for `--month` (default: latest month with data), rolling category baselines, life events, and redacted top flagged transactions.
- Saves the reversible local redaction map strictly in `ai_jobs/.redaction_maps/<job_id>.json` (NEVER inside the exported bundle).

#### `caspar import-ai <result-path> [--accept-mismatch] [--dry-run]`
- Accepts a `.json` file, a `.zip` containing `result.json`, or a `.md`/`.txt` file containing a fenced `json` code block.
- Identifies `job_id` from the result payload and loads its corresponding local redaction map from `ai_jobs/.redaction_maps/<job_id>.json` (failing with exit `13` if no map exists for `job_id` or exit `11` if `job_id` was already committed).
- Validates strictly against the job's schema (rejecting unknown fields, malformed decimals/dates, unknown category IDs, or unrecognized redaction tokens with exit `13`).
- De-tokenizes opaque PII aliases back to internal household IDs and applies job-type-specific gates (including **Verbatim PDF Text-Layer Grounding** and **CSV + PDF Cross-Reconciliation** for `extract_statement` jobs) inside a single ACID transaction (Section 5.3). Unless `--dry-run`, copies the applied result payload to `ai_jobs/applied/<job_id>.json` and appends an entry to `ops_log.jsonl`.
- On any validation, grounding, duplicate, or reconciliation error: rolls back cleanly (**zero mutations under `<data-dir>`**), prints exact diagnostics (including deterministic reconciliation diagnostics and a follow-up prompt/reconcile hint on mismatch), and exits with the corresponding domain code (`11`–`15`). On success with borderline findings (e.g., `--accept-mismatch` manual commit, continuity gap, period slice drop, or low-confidence AI classifications), exits `3`; otherwise exits `0`.

#### `caspar report [--month YYYY-MM] [--member everyone|shared|<member_id>] [--include-one-offs] [--output <path>]`
- Defaults to the latest month present in the ledger or virtual accounts, member scope `everyone`, and one-offs excluded from operating cash flow.
- Prints a concise terminal summary and writes a **single-file GitHub-Flavored Markdown report** (default: `reports/report_<YYYY-MM>.md`, or `reports/report_<YYYY-MM>_<member>.md` when filtered) adhering strictly to Section 7. Exits `3` if the generated report surfaces borderline data-health warnings (stale snapshots, non-`verified` statements, elevated uncategorized share, low-confidence AI items, or CC payment issues), else `0` (or `15` on missing cached FX rates).

#### `caspar export-csv <out-dir>`
- Exports all ledger tables from `ledger/caspar.db` into deterministically sorted, RFC 4180 UTF-8 CSV files inside `<out-dir>` (`statements.csv`, `balances.csv`, `holdings.csv`, `transactions.csv`, `statement_payment_links.csv`) for lossless plain-text backup and human inspection, including every persisted column of each table (`statements.csv` MUST include `companion_files_json`, `total_credits`, and `total_debits` alongside all core statement fields).

#### Lightweight Data-Management & Inspection Subcommands
Caspar SHOULD provide thin, validated CLI helpers equivalent to inspecting CSVs/PDFs locally or editing the corresponding YAML files in `config/` directly:
- `caspar inspect-csv <path>` (read-only local inspector with zero workspace resolution and zero writes to `<data-dir>`, printing detected framing boundaries, header row, column names, and a brief head/tail preview for manual profile troubleshooting)
- `caspar inspect-pdf <pdf> [--summary-pages <N>]` (read-only local inspector mirroring `inspect-csv`—zero workspace resolution required, zero writes to `<data-dir>`, validating `--summary-pages >= 1` at the CLI boundary with exit `2`—displaying the file SHA-256, page count, allowlist line-retention stats `pdf_lines_kept / pdf_lines_total`, exact locally extracted upright allowlist-filtered summary text, and indexed verbatim-grounding dates and numbers; rejects encrypted or image-only PDFs with local `qpdf`/`ocrmypdf` guidance so operators can verify PDF allowlist PII stripping and troubleshoot `PDF_SPARSE_SUMMARY_YIELD` or `PDF_UNGROUNDED_VALUE` locally without exposing raw PDFs to cloud `agy`)
- `caspar override set <txn_id> [--category <category_id>] [--member shared|<member_id>...] [--one-off true|false] [--life-event <event_id>] [--notes <text>]`
- `caspar payment-link set <statement_id> --txn <txn_id> [--txn <txn_id2> ...] [--notes <text>]` (manually links one or more payment transactions to a credit card statement in `config/overrides.yaml`, overriding automatic matching)
- `caspar payment-link remove <statement_id>` / `caspar payment-link list`
- `caspar rule add --type <type> --pattern <pattern> [--category <category_id>] [--member ...] [--notes <text>]`
- `caspar rule toggle <rule_id> --active true|false` / `caspar rule list`
- `caspar asset set <entry_id> --value <decimal> --date <YYYY-MM-DD> [--name <name>] [--category <cat>] [--currency <CCY>] [--ownership ...] [--life-event <event_id>] [--notes <text>]` (`--value >= 0`)
- `caspar liability set <entry_id> --value <decimal> --date <YYYY-MM-DD> [--name <name>] [--category <cat>] [--currency <CCY>] [--ownership ...] [--life-event <event_id>] [--notes <text>]` (`--value <= 0`)
- `caspar life-event add --title <title> --date <YYYY-MM-DD> --type <type> [...]`
- `caspar fx set --from <CCY> --to USD --date <YYYY-MM-DD> --rate <decimal>`

---

## 5. Offline Batch AI Job Protocol & Built-In PII Redaction

### 5.1 Mandatory, Non-Switchable PII Redaction Contract
PII redaction MUST be built in and ALWAYS active on every `export-ai` and `onboard start` invocation. Caspar MUST NOT expose any CLI flag, environment variable, or config option to disable redaction.

#### Two-Pass Consistent Tokenization
Redaction MUST run in two ordered passes so known entities always map to their structured entity tokens and unrecognized PII in free text maps to distinct numbered tokens:

1. **Pass 1 — Known Configured Entities & Optional `config/privacy.yaml` Blocklist (Structured Fields + Free-Text Occurrences):**
   Every configured entity referenced in `PROMPT.md` or `payload.json`—whether in a structured field or occurring inside a free-text description/title/note, CSV sample, or locally extracted PDF text—MUST be replaced with its deterministic typed opaque token (longest-first, case-insensitive):
   - Household members (real `name`—including middle-initial and middle-name variants such as `First M. Last`, `First Middle Last`, and `First Last` when a middle name is configured—and `member_id`) → `MEMBER_01`, `MEMBER_02`, ... (retaining only non-PII `role`: `adult` | `dependent`).
   - Institution accounts (real `name`, `institution`, `account_id`, and every entry in `account_identifiers` such as known account numbers or card last-4 digits, matching both hyphenated and unhyphenated renderings for identifiers of 6+ characters—including any new account metadata supplied via CLI flags to `onboard start`) → `ACCT_<TYPE>_01`, `ACCT_<TYPE>_02`, ... (e.g., `ACCT_CHECKING_01`, `ACCT_CREDIT_CARD_02`, `ACCT_BROKERAGE_01`, retaining `type`, `currency`, and ownership weights keyed by `MEMBER_XX`).
   - Virtual `Assets` entries (real `name` and `entry_id`) → `ASSET_01`, `ASSET_02`, ... (retaining `category`, `currency`, and ownership weights).
   - Virtual `Liabilities` entries (real `name` and `entry_id`) → `LIABILITY_01`, `LIABILITY_02`, ... (retaining `category`, `currency`, and ownership weights).
   - Transactions → `TXN_000001`, `TXN_000002`, ... (mapped 1:1 to internal `txn_id`).
   - Rules → `RULE_001`, `RULE_002`, ...
   - Life Events → `EVENT_001`, `EVENT_002`, ... (retaining `event_type` and `event_date`).
   - Statements (in `reconcile` jobs) → `STMT_01`, `STMT_02`, ...
   - Optional `config/privacy.yaml` personal blocklist (all five lists optional, defaulting to empty; workspace remains valid when `config/privacy.yaml` is absent; strictly excluded from all exported `outbox/` bundles and never echoed raw in `outbox/`):
     - `addresses[]` → `ADDR_01`, `ADDR_02`, ...
     - `employers[]` → `EMPLOYER_01`, `EMPLOYER_02`, ...
     - `contacts[]` (including middle-initial/middle-name variants for multi-word names) → `PERSON_01`, `PERSON_02`, ...
     - `sensitive_terms[]` → `SENSITIVE_01`, `SENSITIVE_02`, ...
     - `extra_identifiers[]` (with flexible hyphen/space separator matching for 6+ character entries, matching `account_identifiers` behavior) → `ID_01`, `ID_02`, ...
2. **Pass 2 — Unrecognized PII Patterns in Free Text (Typed Numbered Tokens):**
   After Pass 1 has replaced all known configured entities and `config/privacy.yaml` blocklist entries, any *remaining* unrecognized PII patterns appearing in free-text fields (raw transaction descriptions, notes, event titles, CSV samples, or extracted PDF text) MUST be replaced with consistent per-job numbered tokens (so repeated occurrences of the same value within a job receive the same token without exposing the underlying string):
   - Unrecognized email addresses → `EMAIL_01`, `EMAIL_02`, ...
   - Unrecognized phone numbers → `PHONE_01`, `PHONE_02`, ...
   - Unrecognized account-like, routing-like, card-like, tax-ID, or contextual 4-digit suffix numerals → `NUM_01`, `NUM_02`, ...:
     - Standalone 6+ consecutive integer digits not part of a decimal or currency-prefixed monetary/share amount,
     - Masked patterns such as `XXXX-1234` / `****1234` not matched to a configured account in Pass 1,
     - SSN (`\b\d{3}-\d{2}-\d{4}\b`) and EIN (`\b\d{2}-\d{7}\b`),
     - Contextual 4-digit account/card suffixes such as `ending in 8492`, `card #8492`, `acct 8492`, and `account ending 8492`—without corrupting monetary amounts or calendar years.
   - Conservative US street-address lines (including `PO Box`) and `STATE ZIP` (`\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b` for valid uppercase US state/territory codes) in CSV banners, PDF summary lines, and transaction descriptions → `ADDR_01`, `ADDR_02`, ... (continuing sequentially after any Pass 1 `ADDR_XX` tokens to prevent token collisions).
   - Merchant names (e.g., `TRADER JOE'S`, `WHOLE FOODS`), security ticker symbols, calendar dates/years, and monetary/share amounts (including unformatted 6+ digit decimals such as `250000.00`) MUST be preserved so onboarding, summary extraction, categorization, and reconciliation remain accurate.
   - **Pre-Send Local Redaction Audit Summary:** Every `onboard start` and `export-ai` invocation that writes an outbox bundle MUST print a concise local-only terminal summary of Pass 1 and Pass 2 replacement counts (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, `ADDR_XX`). Whenever Pass 2 fires at least once, Caspar MUST emit an explicit terminal warning advising the operator to review the bundle locally and register missing `account_identifiers` or `config/privacy.yaml` entries before handing it to `agy`, and exit `3` (`REDACTION_PASS2_HIT`).

#### Single-Use Redaction Map Policy
- **Never Reused Across Jobs:** Every `export-ai` and `onboard start` invocation MUST allocate a brand-new, globally unique `job_id` and generate a **fresh, single-use redaction map** stored locally at `ai_jobs/.redaction_maps/<job_id>.json`. A redaction map MUST NEVER be reused when exporting any subsequent AI job.
- **Retry Safety for the Same Job:** While a job has not yet been successfully committed/applied (e.g., an earlier `import-ai` or `onboard finish` attempt for `<job_id>` failed validation, grounding, or reconciliation and the user requests a corrected JSON from the AI chat), subsequent retries referencing that *same* `<job_id>` MAY read `<job_id>.json` until the job succeeds. Once committed/applied, re-applying the same `job_id` MUST be rejected as already applied.
- **Strict Isolation:** The redaction map (including local file SHA-256 digests and verbatim PDF grounding indexes) MUST NEVER be placed inside any exported `.zip` or `.md` bundle.
- **Unambiguous Round-Trip Resolution:** Every AI response field referencing an account, virtual asset/liability entry, member, transaction, rule, statement, or event MUST use the exported opaque token for that `job_id`. On `import-ai` / `onboard finish`, any unrecognized token MUST fail validation with exit `13`.
- **Digital PDF Local Text-Layer Allowlist Filtering & Redaction:** For `extract`, `onboard start`, and PDF-backed `reconcile` jobs, Caspar extracts layout-preserved text from digital PDFs locally—discarding rotated non-upright margin/envelope characters (such as 90°-rotated mailing addresses and print-spool barcodes) whenever a page contains upright text so reversed rotated text cannot bypass redaction—and filters exported summary pages through a **financial-summary allowlist** before redaction: splitting wide multi-column layout lines into horizontal visual segments and retaining only segments containing a monetary figure (currency-prefixed or decimal amount, excluding bare street/ZIP integers), a calendar date, or a financial summary / account-section keyword, so upright mailing addresses, unconfigured recipient/co-owner/advisor names, salutations, and non-financial blocks are dropped before export. Caspar then applies Pass 1 + Pass 2 PII redaction to the surviving summary lines so **no raw binary PDF leaves the machine** (while indexing the full local upright text layer for verbatim grounding). Encrypted PDFs MUST be rejected with exit `12` and local decryption guidance, and image-only/scanned PDFs MUST be rejected with exit `12` and local OCR guidance (`--skip-text --deskew --rotate-pages --oversample 300`).

### 5.2 Exported Job Bundle Contract
Every exported job includes:
- `PROMPT.md`: Clear task instructions, token usage rules, and instruction to output ONLY valid JSON conforming to `schema.json`.
- `schema.json`: Standard JSON Schema (Draft 2020-12) defining the exact expected `result.json` structure with `additionalProperties: false` on all objects.
- `payload.json`: Redacted input payload containing `job_id`, `job_type`, `schema_version`, and job-specific inputs (including locally extracted, PII-redacted PDF text where applicable).
- When `--format md` is requested (supported across all AI jobs: `onboard`, `extract`, `categorize`, `reconcile`, and `review`), `PROMPT.md`, `schema.json`, and `payload.json` MUST be combined cleanly into a single copy-pasteable Markdown file with fenced sections.

### 5.3 Per-Job Export & Import Behavior

1. **`onboard` (`onboard_account`) Job (`caspar onboard start` ↔ `caspar onboard finish`):**
   - **Export (`onboard start`):** Redacted compact CSV sample(s) (head ~25 + tail ~15 raw lines for single-section CSVs, or a compact labeled preview of every blank-line-separated `table_section` for multi-section CSVs, tagged with opaque file alias and role: `transactions` | `positions` | `activity`), redacted layout-preserved PDF summary pages, and the redacted target account token (`ACCT_*`, `type`, `currency`). Records exact file SHA-256 digests, local verbatim PDF grounding index, and any pending new-account metadata in `ai_jobs/.redaction_maps/<job_id>.json`.
   - **Import (`onboard finish`):** Result contains `job_id`, `job_type: "onboard_account"`, `account_token`, `csv_profiles[]` (proposed declarative CSV profile definitions conforming to Section 3.4, referencing opaque CSV file aliases), and `pdf_summary` (`period_start`, `period_end`, `currency`, optional `opening_balance`, `closing_balance`, optional `total_credits` / `total_debits`).
   - Verifies exact file-pair SHA-256 match inside `<statements_dir>/<source_dir>/`, profile schema & collision freedom, full local CSV parse, **Verbatim PDF Text-Layer Grounding**, and **Cross-Source Arithmetic Reconciliation** (Section 6.2). Writes ONLY configuration YAML (`config/accounts.yaml` if new + `config/csv_profiles/<profile_id>.yaml`), marks `<job_id>` applied, saves `ai_jobs/applied/<job_id>.json`, and logs to `ops_log.jsonl` atomically on pass (skipped under `--dry-run`); MUST NOT mutate `ledger/caspar.db` or move files in `statements_dir`.

2. **`extract` (`extract_statement`) Job (Paired CSV + PDF & Consolidated PDF Summary Extraction):**
   - **Export (`export-ai extract`):** One or more statement entries (`pairs[]`), each containing its opaque `pair_id`, matched `account_token`, `type`, `currency`, `pair_kind` (`transactions` | `brokerage_positions` | `brokerage_positions_and_activity` | `brokerage_dual_table_csv` | `pdf_balance_summary`), and **PII-redacted layout-preserved text from the PDF's summary pages** (default pages 1–2; when multiple entries reference the same consolidated PDF, the redacted text is included once and subsequent entries reference `shared_pdf_pair_id`). Records exact CSV/PDF SHA-256 digests, relative statement paths under `statements_dir`, and a local verbatim-grounding index in `ai_jobs/.redaction_maps/<job_id>.json`.
   - **Import (`import-ai`):** Result contains `job_id`, `job_type: "extract_statement"`, and `statements[]` (`pair_id`, `account_token`, `period_start`, `period_end`, `currency`, optional `opening_balance`, `closing_balance`, optional `total_credits`, optional `total_debits`).
   - Rejects duplicate `pair_id`s, duplicate `(account_id, pdf_sha256)`, or duplicate `(account_id, file_sha256, period_end)` (both against committed statements and within the same import batch), verifies **Verbatim PDF Text-Layer Grounding** on every returned number/date, parses any paired CSV(s) deterministically (slicing multi-account CSVs to the target account and slicing transactions to `[period_start, period_end]` unless `slice_to_period: false` is set on the CSV profile), and runs **mandatory Cross-Source Arithmetic Reconciliation + diagnostics** (Section 6.2) across all entries before committing any ledger write:
     - If all entries reconcile within tolerance: commits each statement (`source_format = csv_pdf_pair` when backed by CSV(s), or `pdf_ai` for coarse PDF-only summaries; `reconciliation_status = verified`), balance snapshot, holdings (if brokerage Positions CSV), and deduplicated transactions (with `transfer_row_patterns` auto-tagged as `Internal Transfer`), runs cross-account transfer matching and deterministic rules, keeps source CSV(s) and PDF in place under `statements_dir`, saves `ai_jobs/applied/<job_id>.json`, and appends to `ops_log.jsonl`.
     - If any entry is duplicated (`11`), ungrounded (`13`), or mismatched (`14`): rolls back cleanly (**zero mutations under `<data-dir>`**), prints exact delta + deterministic diagnostic findings + instructions to either request a corrected JSON or run `caspar export-ai reconcile --statement <statement_id>` after `--accept-mismatch`. With `--accept-mismatch` (only for arithmetic mismatches, NEVER bypassing schema, duplicate, or verbatim-grounding failures), commits with `reconciliation_status=manual`, records `reconciliation_delta`, emits `RECON_MANUAL_COMMIT`, and exits `3`.

3. **`categorize` (`categorize_batch`) Job:**
   - **Export:** Unmatched transactions (`TXN_*` tokens) + active redacted `rules.yaml` + `categories.yaml` + redacted member tokens + **`few_shot_examples[]`**:
     - `few_shot_examples[]` MUST be drawn from previously categorized transactions using their **effective classification after applying human overrides** (`config/overrides.yaml` > active rules > confirmed AI classifications).
     - Priority order for selecting examples: (1) human-overridden transactions (`config/overrides.yaml`), (2) rule-classified transactions, (3) high-confidence (`>= 0.85`) AI transactions.
     - Examples MUST be deduplicated by `(normalized_merchant, effective_category_id, effective_member_tokens)`, balanced across represented categories (most recent first within each tier), capped at a configurable budget (default **50** examples), and fully redacted through Pass 1 + Pass 2 PII redaction.
     - Each example includes redacted `normalized_merchant`, redacted `raw_description`, `account_token`, signed `amount`, `currency`, `effective_category_id`, `effective_member_tokens` (or `"shared"`), and `origin` (`override` | `rule` | `ai_confirmed`).
   - **Import:** Result contains `job_id`, `job_type: "categorize_batch"`, `classifications[]` (`txn_token`, `category_id`, `member_tokens` or `"shared"`, `confidence` in `[0, 1]`, `rationale`), and optional `proposed_rules[]` (`pattern`, `category_id`, `member_tokens` or `"shared"`, `rationale`).
   - Every `txn_token` MUST resolve to a transaction that was part of the exported batch.
   - Updates ONLY `ai_category_id`, `ai_member_ids`, `ai_confidence`, and `ai_job_id` on matching rows in `ledger/caspar.db`. MUST NOT modify `config/overrides.yaml`, `config/rules.yaml`, or existing deterministic fields.
   - Classifications with `confidence < 0.75` remain flagged by their `ai_confidence` value, emit `AI_LOW_CONFIDENCE_PRESENT` (exit `3`), and are surfaced automatically in the Markdown report's computed **Needs Attention** section until overridden or matched by an active rule.
   - Entries in `proposed_rules[]` MUST NEVER be auto-activated in `config/rules.yaml`; instead, `import-ai` MUST print them as human-readable suggestions (ready to add via `caspar rule add` or by editing `config/rules.yaml`).

4. **`reconcile` (`reconcile_statement`) Job:**
   - **Export:** Targets a statement with a reconciliation mismatch (either an uncommitted failed import/ingest or a committed `manual`/`mismatch` statement). Payload contains `statement_token`, `account_token`, `period_start`, `period_end`, `currency`, `opening_balance`, `closing_balance`, exact `reconciliation_delta`, all **deterministic diagnostic findings** (Section 6.2), all redacted parsed transactions and/or holdings for that statement (each with a stable line/item token), and redacted layout-preserved PDF text excerpts when backed by a PDF.
   - **Import:** Result contains `job_id`, `job_type: "reconcile_statement"`, `statement_token`, `diagnosis_summary`, and a list of atomic **`patches[]`** drawn from a closed set of operations:
     - `add_transaction` (missing fee, interest, or skipped transaction line)
     - `remove_transaction` (spurious subtotal or duplicated row, referenced by token)
     - `update_transaction` (fix sign, amount, or posted date on a specific row, referenced by token)
     - `add_holding` / `update_holding` / `remove_holding` (e.g., missing cash-sweep position or misread quantity/unit price/market value)
     - `update_statement_balances` (fix misread opening/closing balance with explicit citation; MUST still pass Verbatim PDF Text-Layer Grounding when backed by a digital PDF)
   - **Mandatory Deterministic Verification Gate:** On `import-ai`, Caspar MUST apply `patches[]` to an in-memory staging copy of the statement and **re-run the exact deterministic reconciliation formulas** (Section 6.2).
     - If the patched statement now satisfies `|delta| <= tolerance`: commits the reconciled statement atomically (`reconciliation_status=verified`, `reconciliation_delta=0.00`, appending the reconciliation `job_id` to `provenance`), and updates affected balance/holding/transaction records in `ledger/caspar.db` without touching `config/overrides.yaml`.
     - If the patched statement *still* fails reconciliation: rolls back cleanly (**zero mutations under `<data-dir>`**), prints the remaining delta and updated diagnostics, and exits `14` (unless `--accept-mismatch` is explicitly passed, which commits as `manual` and exits `3`).

5. **`review` (`monthly_review`) Job (Optional):**
   - **Export:** Pre-computed deterministic monthly summary (Net Worth, deltas, holdings weights, cash flow, category behavior vs. rolling median ± MAD bands, life events, and redacted top flagged transactions).
   - **Import:** Result contains `job_id`, `job_type: "monthly_review"`, `month`, `digest_markdown` (calm narrative bullets referencing tokens that Caspar de-tokenizes before storing), and optional `anomalies[]` (`txn_token` or `category_id`, `severity`, `title`, `explanation`).
   - Validates all referenced tokens/IDs and stores the de-tokenized digest and `anomalies[]` in `ledger/caspar.db` for inclusion in `caspar report --month <month>`.

---

## 6. Deterministic Financial Math & Analytics Specification

### 6.1 FX Conversion (Fixed USD Pivot)
- If a value is already in `USD`, its USD value equals its native value.
- If a transaction has an explicit `settled_usd_amount`, that exact value MUST be used.
- Otherwise, look up the cached FX rate in `config/fx_rates.yaml` for `(native_currency -> USD)` with the latest `rate_date <= item_date`. If no rate exists on or before `item_date` for a required currency, Caspar MUST fail loudly (exit `15`) with an actionable error indicating which FX rate to add via `caspar fx set`.
- If only the inverse pair `(USD -> native_currency)` exists, the implied rate MUST be `1 / inverse_rate` computed in high-precision decimal arithmetic.
- Display rounding: USD display totals round to 2 decimal places (`ROUND_HALF_EVEN`); intermediate calculations MUST retain full decimal precision (at least 10 decimal digits for FX and share math).

### 6.2 Mathematical Reconciliation, Verbatim Grounding & Deterministic Diagnostics
- **Verbatim PDF Text-Layer Grounding (Hard Gate for AI-Extracted PDF Values):**
  - Every monetary value (`opening_balance`, `closing_balance`, `total_credits`, `total_debits`) and `period_end` date returned by an AI job from a digital PDF MUST appear verbatim in that PDF's locally extracted text layer (allowing standard printed formatting variants such as currency symbols, thousands commas, leading/trailing minus signs, parentheses, and standard month/day/year date renderings). For `period_start`, either `period_start` itself OR the immediately preceding calendar day (`period_start - 1 day`) MUST appear verbatim in the PDF text layer—accommodating statements that print a prior-period closing balance date (e.g., `"Value on 09/30/2026"` grounding `period_start = 2026-10-01`) without pulling prior-period closing-day transactions into the new period. Any ungrounded value MUST fail validation loudly (exit `13`) and MUST NOT be bypassed by `--accept-mismatch`.
- **Banking / Credit Card Statements** (when both `opening_balance` and `closing_balance` are present):
  $$\text{expected\_closing} = \text{opening\_balance} + \sum_{t \in \text{txns}} t.\text{amount}$$
  $$\Delta = \text{closing\_balance} - \text{expected\_closing}$$
  - Status is `verified` if $|\Delta| \le 0.01$ (native currency); otherwise `mismatch`.
  - **Dormant / Zero-Activity Statements:** A statement with `0` transactions where `|closing_balance - opening_balance| <= 0.01` MUST reconcile cleanly as `verified` (not treated as a parse failure).
  - **Optional Printed Summary Totals:** When `total_credits` and/or `total_debits` are extracted from the statement summary, Caspar MUST also verify `sum(positive txns)` against `|total_credits|` and `|sum(negative txns)|` against `|total_debits|` (within `$0.01`) to detect offsetting errors.
  - **Per-Row Running Balance Chain:** When the source CSV includes a running balance column, Caspar MUST verify chronological running-balance consistency and flag any row where `prior_running_balance + txn.amount != row_running_balance`.
  - **Non-Monotonic Order Permitted:** Transaction rows MUST NOT be required to appear in globally monotonic date order (real credit-card statements group by cardholder or section).
- **Brokerage & Retirement Statements:**
  - When `holdings` and `closing_balance` are present:
    - Portfolio check: $\Delta_{\text{portfolio}} = \text{closing\_balance} - \sum_{h \in \text{holdings}} h.\text{market\_value}$. Status is `verified` if $|\Delta_{\text{portfolio}}| \le 0.05$ (`0.01` when cash sweep is included as a `CASH` holding).
    - Per-holding check: each holding MUST satisfy $|h.\text{quantity} \times h.\text{unit\_price} - h.\text{market\_value}| \le \max(0.05,\ 0.001 \times h.\text{market\_value})$ (except `cash` where `quantity == market_value` and `unit_price == 1`). Any violating holding fails validation/reconciliation.
  - Brokerage and retirement statements reconcile on holdings value rather than `opening_balance + sum(activity) == closing_balance` because unrealized market gains/losses move balances without transaction rows. Accordingly, when a `brokerage` or `retirement` statement supplies an authoritative `closing_balance` without a holdings table for that period (for example, a historical monthly PDF paired with an Activity CSV when only live positions are downloadable, or a coarse PDF-only balance snapshot for a spousal IRA), Caspar MUST NOT falsely flag it with banking cash-balance arithmetic and MUST record `reconciliation_status = verified` (`delta = 0.00`) once verbatim PDF grounding passes.
- **Non-Blocking Continuity & Boundary Warnings:**
  - Caspar MUST emit non-blocking warning findings (never hard import blockers; contributing to global exit `3` and recorded in telemetry) when (a) a statement's `opening_balance` differs from the immediately preceding committed statement's `closing_balance` for the same account (`CONTINUITY_GAP`, skipping point-in-time holdings snapshots whose `period_start == period_end` with no `opening_balance` that fall strictly inside an enclosing statement period), or (b) a paired CSV contains transactions outside `[period_start, period_end]` that were excluded during period slicing (`CSV_PERIOD_SLICE_DROP`).
- **Automated Deterministic Diagnostics on Mismatch:** Whenever $|\Delta|$ exceeds tolerance, Caspar MUST automatically run deterministic diagnostics and output all applicable findings (and include them in any `export-ai reconcile` payload), capping repetitive per-row candidate lists (for example, showing the first 5 matching rows plus an overflow count when many rows share the same magnitude):
  1. **Global or Single-Row Sign Inversion:** Check whether negating *all* transaction amounts (common credit-card CSV sign inversion) or flipping the sign of any single transaction (magnitude $\approx |\Delta| / 2$) resolves the mismatch within tolerance; report exact candidate row(s).
  2. **Single Missing / Duplicate / Subtotal Row:** Check whether any single transaction (or pair of identical transactions) has magnitude matching $|\Delta|$ within tolerance, flagging probable duplicate or spurious subtotal rows.
  3. **Date-Boundary Cutoff Check:** Check whether transactions posted within `±3` days of `period_start` or `period_end` (including excluded CSV rows just outside the statement window) sum to $\Delta$ (or $-\Delta$), indicating statement cutoff or transaction-vs-posted-date leakage.
  4. **Running-Balance Localization:** When the source CSV includes a running balance column, walk chronologically and report the *first exact row* where `prior_running_balance + txn.amount != row_running_balance`.
  5. **Brokerage Diagnostics:** List every holding violating `quantity * unit_price ≈ market_value` with its exact row delta; if no `CASH` holding is present and $\Delta_{\text{portfolio}} > 0$, explicitly report `"Possible omitted cash sweep position equal to <delta>"`.

### 6.3 Internal Transfer Matching & Credit Card Statement-to-Payment Linking
- **Transaction-to-Transaction Transfer Pairing:** Two transactions $a$ and $b$ in **different accounts** MAY be deterministically paired as internal transfers when:
  1. Neither is already paired,
  2. They have opposite signs ($a.\text{amount\_usd} \times b.\text{amount\_usd} < 0$),
  3. $|a.\text{amount\_usd} + b.\text{amount\_usd}| \le \max(0.05,\ 0.005 \times |a.\text{amount\_usd}|)$ (`$0.01` for same-currency USD transfers),
  4. $|a.\text{posted\_date} - b.\text{posted\_date}| \le 5\text{ days}$,
  5. Both accounts are household accounts and overrides/rules do not mark either as external income/expense.
- Any transaction explicitly classified into `Internal Transfer` by an override or active rule MUST have `is_internal_transfer = true`.
- Matched internal transfers MUST be excluded from operating inflows, operating outflows, and category spending totals.
- **Credit Card Statement-to-Payment Settlement Linking:**
  - Every `credit_card` statement with a non-null `closing_balance` tracks settlement against subsequent payment event(s) (`due_amount = |closing_balance|` when `closing_balance < 0`; status is `not_due` when `closing_balance >= 0`).
  - **Strict Precedence:** Authoritative manual links in `config/overrides.yaml` (`statement_payment_links[]`) ALWAYS override automatic matching for that `statement_id` and MUST NEVER be overwritten by subsequent ingests.
  - **Conservative Automatic Matching (35-Day Settlement Window):** For each unlinked `credit_card` statement with `closing_balance < 0`, Caspar MUST attempt exact deterministic matching within `[period_end, period_end + 35 days]` across 1 to 3 payment transactions (supporting both single autopay and multi-payment prepayments), refusing to guess whenever multiple distinct subsets match:
    1. **Tier 1 (Transfer-Paired Funding Outflows):** Funding-account (`checking`, `savings`, `brokerage`) outflows already transfer-paired with a post-close positive payment inflow on that exact `credit_card` account (excluding transactions belonging to `statement_id` itself). When exact subset matching (`sum(payments) == due_amount` within `$0.01`) finds no match, Caspar MUST also check whether a unique Tier 1 transfer-paired payment `P` satisfies `P + R == due_amount` (within `$0.01`), where `R` is the sum of one or more post-close non-payment credit/refund inflows on that `credit_card` account in `(period_end, P.posted_date]` (testing all credits through `P.posted_date`, all credits through `P.posted_date - 1 day` for issuer AutoPay cutoff timing, or a unique non-empty subset when `<= 8` credits exist).
    2. **Tier 2 (Hinted Funding Outflows Before Next Card Statement):** Unpaired negative outflows in `checking`/`savings`/`brokerage` accounts (not already linked to another statement and not overridden/ruled as external expense) whose description/merchant hints at a card payment or the card's institution/name, when a unique 1–3 payment subset equals `due_amount` within `$0.01` (or FX tolerance).
    3. **Tier 3 (Card-Side Payment Fallback):** Unpaired post-close positive payment inflows on that `credit_card` account (with payment hint) when the funding bank account is not tracked in Caspar.
  - **Cash Flow Protection:** Any transaction linked (auto or manual) as a credit card statement payment MUST be marked `is_internal_transfer = true` (unless explicitly overridden to a non-transfer category), preventing bank-side card payments from inflating operating outflows before the next credit card statement is imported.
  - **Settlement Statuses:** `paid_in_full` (`|due - paid| <= 0.01`, OR linked payments plus matching post-close non-payment credits/refunds on that card satisfy `|due - (paid + credits)| <= 0.01`, in which case effective `delta = 0.00`), `partial` (`paid < due - 0.01`), `overpaid` (`paid > due + 0.01`), `pending` (no linked payments yet, `<= 35` days past `period_end`), `unpaid_overdue` (no linked payments yet, `> 35` days past `period_end`), `not_due` (`closing_balance >= 0`). Statement settlement is non-blocking at ingest time; `unpaid_overdue`, `partial`, and `overpaid` statements MUST be surfaced in **Needs Attention** with exact settlement delta.
  - **Unlinked Likely Credit Card Payments (Missing Statement Detection):** For target month `M`, Caspar MUST scan funding-account (`checking`, `savings`, `brokerage`) outflows in scope that are NOT linked to any credit card statement (directly or via their transfer pair), NOT transfer-paired to a non-`credit_card` account, and NOT explicitly classified to a non-transfer category by a human override or active deterministic rule (outflows classified as `Internal Transfer` ARE still scanned so hiding an unlinked autopay as a transfer never silently drops the card's itemized spending). Any such outflow that is transfer-paired to a `credit_card` account OR whose description/merchant strongly signals a credit card payment (an explicit credit-card payment phrase such as `credit card`, `credit crd`, `crcard`, `cardmember`, `card pay`, `card pmt`, `storecrd`, or a configured `credit_card` account / known card-issuer token paired with a payment keyword such as `payment`, `autopay`, `epay`, `bill pay`, `pmt`, `ach`) MUST be surfaced in **Needs Attention** as a likely credit card payment missing a matching statement, identifying any matching configured `credit_card` account(s) (or `Unconfigured / Unknown` if none match). Configured card-name matching MUST strip trailing brokerage settlement tags (such as `(Cash)` / `(Margin)`), ignore generic product-tier/account words (such as `cash`, `double`, `rewards`, `gold`, `platinum`), and match on whole-word boundaries so brokerage cash tags never falsely trigger a non-card bill or mis-attribute unconfigured cards.

### 6.4 Net Worth, Virtual Accounts & Proportional Member Ownership
For a target month `M` (evaluated as of the last day of `M`):
- **Institution Accounts:** For each active account in `config/accounts.yaml`, select its latest balance snapshot in `ledger/caspar.db` with `as_of_date <= end_of_month(M)`. If none exists, it contributes `0`.
- **Virtual Accounts (`Assets` and `Liabilities`):** For each active entry in `config/assets_liabilities.yaml`, select its latest valuation with `as_of_date <= end_of_month(M)`. If none exists, it contributes `0`.
- Convert every native balance/valuation to USD (Section 6.1) and apply **Member Scope Weight** $w(\text{item}, \text{scope})$:
  - `everyone`: $w = 1$.
  - `shared`: $w = 1$ if the account or virtual entry has multiple owners, else $0$.
  - `<member_id>`: $w = \text{ownership}[\text{member\_id}]$ (or `0` if not an owner).
- Liquidity & Asset Buckets:
  - **Liquid Cash:** `checking`, `savings`
  - **Taxable Investments:** `brokerage`
  - **Retirement:** `retirement`
  - **Real & Manual Assets:** all entries in virtual **`Assets`**
  - **Liabilities:** `credit_card`, statement-backed `loan` accounts, and all entries in virtual **`Liabilities`** (negative values)
  - **Gross Assets** = Liquid Cash + Taxable Investments + Retirement + Real & Manual Assets
  - **Net Worth** = Gross Assets + Liabilities
- **Deltas:** Month-over-Month (MoM) dollar and percentage delta vs. `M - 1` (omitting percentage as `N/A` if prior Net Worth was `0`, and reporting sign transitions truthfully when prior Net Worth was negative).
- **Stale Snapshot & Valuation Flags:**
  - Any `manual` balance snapshot or virtual **`Assets`** / **`Liabilities`** entry whose latest `as_of_date` is more than **90 days** before `end_of_month(M)` MUST be flagged as `Stale >90d` in reports.
  - Any active statement-backed institution account whose latest balance snapshot is more than **45 days** before `end_of_month(M)` MUST be flagged as `Stale >45d` in reports (and counted among stale snapshots in the header Data Health Banner). If its latest snapshot is from an earlier month than `M` within 45 days, its status MUST disclose `(Prior Month)`.

### 6.5 Cross-Brokerage Holdings Rollup
- For each `brokerage` and `retirement` account with holdings snapshots on or before `end_of_month(M)`, select the latest `as_of_date` per account (`<= end_of_month(M)`).
- Weight each holding's `quantity` and statement-authoritative USD `market_value` by $w(a, \text{scope})$.
- Group across all accounts by normalized uppercase `symbol`: sum `quantity`, sum USD `market_value`, compute `% of Invested Portfolio` (`symbol_value / total_holdings_value`, or `0%` if total is `0`), and list contributing accounts.
- **Cross-Brokerage Price Consistency:** Each holding retains its own statement-authoritative `unit_price` and `market_value` (Section 2.7). Even if two brokerages close on slightly different dates in the same month with minor unit-price differences for the same symbol, Caspar sums statement-authoritative `market_value` rather than overriding prices across accounts, guaranteeing exact reconciliation to the sum of brokerage balances.
- Reconcile total rolled-up holdings value against the active month's `Taxable Investments + Retirement` balance:
  - If all holdings snapshots are from month `M`, display the exact USD reconciliation delta.
  - If holdings snapshots are from an earlier month than `M`, disclose truthfully `"Latest available holdings as of YYYY-MM-DD"` rather than reporting a misleading delta.

### 6.6 Cash Flow & Rolling Category Behavior (Median ± MAD)
For target calendar month `M` (`YYYY-MM`) and member scope:
- **Member Attribution Filter for Transactions:**
  - `everyone`: include all transactions (weight `1`).
  - `shared`: include transactions whose effective attribution is `shared` (weight `1`).
  - `<member_id>`: include transactions attributed to `<member_id>` (weight `1`), or if attributed to a list of $k$ explicit members containing `<member_id>`, weight `1 / k`.
- **Operating Filter:** Exclude all transactions where `is_internal_transfer == true`. Unless `--include-one-offs` is set, also exclude transactions with a non-null `life_event_id` OR `is_one_off_exception == true`.
- **Headline Cash Flow Metrics (Sign-Safe for Uncategorized Items):**
  - `Operating Inflows`: sum of USD amounts for included transactions with `effective_category.kind == "income"`, **plus** positive (`> 0`) USD amounts for included `Uncategorized` transactions.
  - `Operating Outflows`: positive magnitude of net spending across explicitly categorized `expense` categories (refunds in an explicit expense category offset that category's gross outflows), **plus** positive magnitude of negative (`< 0`) USD amounts for included `Uncategorized` transactions.
  - `Savings & Investment Contributions`: net USD outflows categorized as `savings_investment`.
  - `Net Cash Flow`: `Operating Inflows - Operating Outflows`.
  - `Savings Rate`: `Net Cash Flow / Operating Inflows` (`N/A` if `Operating Inflows <= 0`).
  - Track `Excluded One-Off Total` explicitly for report disclosure.
- **Statement Coverage Disclosure:** Because individual accounts (especially credit cards) may close mid-month rather than on the last day of `M`, whenever any active statement-backed account in scope has committed statements whose latest `period_end < end_of_month(M)`, Caspar MUST emit a concise coverage note under Cash Flow listing each such account and its latest covered date so partial-month coverage is transparent.
- **Category Behavior & Rolling Median ± MAD (Median Absolute Deviation) Baseline:**
  - For each `expense` category, compute `current_spend` for month `M` (positive USD spend, net of refunds in that category; for `Uncategorized`, sum only negative outflows so uncategorized inflows routed to `Operating Inflows` do not produce negative category spend).
  - Gather historical monthly spend for the **prior 3 to 6 completed months** (`M - 6` through `M - 1` with ledger data, excluding one-offs and transfers).
  - If fewer than **3** prior months exist: status is `insufficient_history`.
  - Otherwise:
    - $\text{median} = \text{median}(h_1, \dots, h_k)$
    - $\text{MAD} = \text{median}(|h_1 - \text{median}|, \dots, |h_k - \text{median}|)$
    - Effective half-band: $\text{band} = \max(2 \times \text{MAD},\ 0.15 \times \text{median},\ \$25.00)$ (guarding zero-MAD constant bills while ignoring `< $25` noise).
    - `band_low` = $\max(0,\ \text{median} - \text{band})$, `band_high` = $\text{median} + \text{band}$.
    - Status: `above_band` if `current_spend > band_high`; `below_band` if `current_spend < band_low`; `typical` otherwise.
  - Categories MUST be ordered **anomalies first**: `above_band` descending by dollar excess, then `below_band`, then `typical` descending by current spend, then `insufficient_history`.

### 6.7 Classification & Attribution Precedence (Strict Total Order)
For every transaction, effective category and effective member attribution MUST be resolved in strict descending precedence:
1. **Human Item Override** (`config/overrides.yaml`) — always wins.
2. **Active Deterministic Rule** (`config/rules.yaml`, `active: true`) — most specific matching rule wins:
   1. `merchant_map` / `recurring_series` (longest matching pattern wins; ties broken by most recently updated rule),
   2. `card_member_hint` (for member attribution),
   3. `account_default`.
3. **Imported AI Classification** (`ai_category_id` / `ai_member_ids` from `categorize_batch`).
4. **Fallback:** Category = `Uncategorized`; Member = account's `default_member_attribution`.

---

## 7. Single-File Markdown Report Contract

`caspar report` MUST emit a single, self-contained **GitHub-Flavored Markdown** file readable without any external assets, scripts, or internet access. It MUST contain the following 5 sections in order:

1. **Header & Metadata**
   - Title (`# Caspar Household Financial Report — <Month Label>`), Member Scope, One-Off Mode (`Excluded from Operating Baseline` vs. `Included`), Generated UTC timestamp, Reporting Currency (`USD`), and a compact **Data Health Banner** (statement reconciliation status counts, stale snapshot count when `> 0`, low-confidence AI classification count, uncategorized transaction count).
2. **Static State: Net Worth & Balance Sheet**
   - **KPI Summary Table:** Household Net Worth (USD), MoM Dollar & % Delta, Liquid Cash, Invested (Taxable + Retirement), Real & Manual Assets (virtual `Assets`), Liabilities (credit cards, statement-backed loans, and virtual `Liabilities`).
   - **Asset Mix Breakdown Table:** Bucket, USD Amount, `% of Gross Assets`.
   - **Financial Accounts Table:** Account, Institution, Type, Ownership/Weight, Native Balance, USD Balance, As-Of Date, Status (`Verified` / `Verified (Prior Month)` / `Stale >45d` / `Stale >90d` / `Manual` / `No Snapshot`).
   - **Virtual Accounts Table (`Assets` & `Liabilities`):** Account (`Assets` or `Liabilities`), Entry Name, Category, Ownership/Weight, Native Value, USD Value, As-Of Date, Status (`Current` / `Stale >90d`), with subtotals for `Assets` and `Liabilities` (omitted cleanly with a brief note if both virtual accounts have zero entries).
3. **Cross-Brokerage Holdings Rollup**
   - Rollup reconciliation note (USD delta or `"Latest available holdings as of YYYY-MM-DD"` disclosure).
   - **Holdings Table:** Symbol, Name, Asset Class, Total Shares, USD Market Value, `% of Portfolio`, Accounts (or a clean `"No holdings attributed to this selection"` disclosure if empty).
4. **Cash Flow & Category Behavior**
   - **Cash Flow KPI Table:** Operating Inflows, Operating Outflows, Net Cash Flow, Savings Rate, Excluded One-Offs (if any), followed by a concise **Statement Coverage Note** whenever any active statement-backed account in scope closed before `end_of_month(M)`.
   - **Recent Monthly Cash Flow Trend Table:** Up to 6–8 months (`Month`, `Inflows`, `Outflows`, `Net`, `Savings Rate`).
   - **Category Behavior Table (Anomalies First):** Category, Current Month (USD), Typical Rolling Band (`Low – High`), Status, Excluded One-Offs.
   - **Evidence Subsection for Flagged Categories:** For each `Above Band` or `Uncategorized` category, list its contributing transactions (`Date`, `Merchant`, `Account`, `Native Amount`, `USD Amount`, `Source: Override | Rule | AI | Uncategorized`).
5. **Needs Attention, Household Memory & Notes**
   - **Computed Needs Attention Tables** (derived directly from current state):
     - Non-`verified` statements (`statement_id`, account, period, status, delta), if any.
     - Un-overridden AI classifications with `confidence < 0.75` and `Uncategorized` transactions for the target month (`txn_id`, date, merchant, amount, current category, confidence), if any.
     - **Credit Card Statement Payments** table (when credit card statements exist): `statement_id`, account, closing date, statement due, linked paid amount, delta, link source (`auto` | `manual`), settlement status, and linked payment transaction ID(s), flagging `unpaid_overdue`, `partial`, or `overpaid` statements with manual linking guidance.
     - **Likely Credit Card Payments Missing a Matching Statement** table (when any unlinked likely credit card payments exist in the target month): `txn_id`, date, funding account, merchant, USD amount, and suspected card (`<card name>`, candidate list, or `Unconfigured / Unknown`), with guidance to import the missing credit card statement, link via `caspar payment-link set`, or override its category if it is not a credit card payment.
   - **Optional AI Monthly Digest & Anomalies:** If a `monthly_review` AI job was imported for the target month, render its de-tokenized calm narrative bullets and any AI-flagged `anomalies[]` here.
   - **FX Snapshot & Active Rules Footer:** Cached FX rates used, active rule count, and any life events in the target month.

---

## 8. Operational Telemetry Logging & Health Diagnostics

Caspar treats structured forensic logging as cheap and foundational: terminal `stdout`/`stderr` stays terse and human-scannable, while every CLI invocation writes rich, consistently tagged, machine-readable telemetry to an external rotated log file so post-mortem forensics and `caspar doctor` can reconstruct exactly what happened after the fact.

### 8.1 Location, Lifecycle & Fail-Safe Behavior
- **Path Resolution Precedence (highest to lowest):**
  1. Explicit `--no-log` CLI flag (disables telemetry log writes for that invocation).
  2. Explicit `--log-file <path>` CLI option.
  3. `CASPAR_LOG_FILE` environment variable (empty string `""` disables telemetry log writes).
  4. Default: `$XDG_STATE_HOME/caspar/telemetry.jsonl` if `XDG_STATE_HOME` is set and non-empty, otherwise `~/.local/state/caspar/telemetry.jsonl`.
- **Workspace Isolation:** The default telemetry log lives strictly outside `<data-dir>` and `<statements_dir>`. Writing telemetry during read-only commands (`doctor`, `scan`, `backtest`, `report`, `inspect-csv`, `inspect-pdf`), `--dry-run` invocations, export-only commands, or failed runs MUST NOT mutate `<data-dir>` or `ops_log.jsonl`.
- **Permissions & Bounded Rotation:** Log files SHOULD be created with owner-only permissions (`0600` on POSIX). Caspar MUST rotate the active log file once it reaches a bounded size (default **5 MiB**), retaining up to **5** rotated archives (e.g., `telemetry.jsonl.1` through `telemetry.jsonl.5`) so forensic history remains bounded on disk.
- **Fail-Safe Execution:** Telemetry logging MUST NEVER abort or alter the financial outcome of the primary command. If the log directory or file cannot be opened or written, Caspar MUST emit a single concise warning to `stderr` and proceed normally.

### 8.2 Common Machine-Readable Record Contract
Every line written to `telemetry.jsonl` MUST be a single valid UTF-8 JSON object conforming to one uniform envelope so any line can be parsed, filtered, and aggregated consistently without prose scraping:

| Field | Required | Type / Values | Purpose |
| :--- | :---: | :--- | :--- |
| `v` | Yes | Integer (`1`) | Telemetry record schema version. On future schema revisions, readers (such as `caspar doctor`) MUST skip entries with unrecognized/older `v` values cleanly and report the skipped count rather than failing. |
| `ts` | Yes | UTC ISO-8601 string | Event timestamp (`YYYY-MM-DDTHH:MM:SS.mmmZ` or `YYYY-MM-DDTHH:MM:SSZ`). |
| `run_id` | Yes | Unique opaque string | Identifies one CLI invocation; tags every line emitted during that command. |
| `level` | Yes | `debug` \| `info` \| `warn` \| `error` | Severity tier for filtering. |
| `command` | Yes | String | Invoked CLI command path (e.g., `ingest`, `export-ai extract`, `import-ai`, `onboard finish`, `doctor`, `backtest`). |
| `dry_run` | Yes | Boolean | Whether the command ran in `--dry-run` mode. |
| `stage` | Yes | String tag | Processing stage emitting the record (e.g., `cli`, `config`, `scan`, `csv_parse`, `pdf_extract`, `redact`, `ground`, `reconcile`, `transfer`, `rules`, `sqlite`, `doctor`, `backtest`). |
| `event` | Yes | Dotted string | Structured event type (e.g., `run.start`, `stage.metric`, `finding`, `run.end`). |
| `msg` | Yes | Concise string | Short human-readable summary of the event. |
| `code` | Optional | `UPPER_SNAKE_CASE` | Machine-readable `finding.code` tag whenever the record represents a warning, borderline signal, or failure (Section 8.4). |
| `job_id` | Optional | String | Implicit AI workflow session key linking `onboard`/`export-ai` and subsequent `import-ai`/`onboard finish` retries. |
| `statement_id` | Optional | String | Committed statement identifier for statement-scoped events. |
| `input_set_hash` | Optional | Hex SHA-256 prefix | Deterministic hash derived from the sorted SHA-256 digests of the invocation's input statement files—correlating repeated deterministic `ingest` or extraction attempts over the same file set without requiring manual session flags. |
| `source_dir` | Optional | String slug | Top-level `<source_dir>` stream under `statements_dir`. |
| `account_id` | Optional | String slug | Configured account slug (local-zone identifier). |
| `profile_id` | Optional | String slug | Matched declarative CSV profile slug. |
| `source_file` | Optional | Relative POSIX path | Statement path relative to `statements_dir` (never an absolute OS path). |
| `metrics` | Optional | Object | Structured typed counters and measurements—with exact financial decimals serialized as strings (e.g., `duration_ms`, `exit_code`, `rows_read`, `rows_ignored`, `rows_sliced_out`, `txns_added`, `txns_deduped`, `recon_delta`, `pdf_pages`, `pdf_lines_total`, `pdf_lines_kept`, `redaction_pass1_hits`, `redaction_pass2_num_hits`, `redaction_pass2_email_hits`, `redaction_pass2_phone_hits`, `redaction_pass2_addr_hits`, `rule_match_count`, `uncategorized_count`). |

Every CLI invocation MUST emit at minimum a `run.start` event, stage-level metric and `finding` events for each significant pipeline step executed, and a `run.end` event recording `exit_code`, `duration_ms`, and warning/error counts.

### 8.3 Privacy Boundary for Telemetry Logs (Local-Zone Forensics)
Per [`PRIVACY.md`](PRIVACY.md), `telemetry.jsonl` is a **strictly local** forensic artifact inside the Local Trust Zone (same trust tier as `ops_log.jsonl`; MUST NOT be read by cloud `agy` sessions):
- **Permitted (`Cat 1-Clear` operational slugs & metrics):** `account_id`, `source_dir`, `profile_id`, relative `source_file` path under `statements_dir`, file SHA-256 digests, signed reconciliation deltas (`recon_delta`), counts, ratios, timings, `job_id`, `statement_id`, and `finding.code` tags.
- **Strictly Forbidden (MUST NEVER be logged):**
  - **Category 2 secrets:** `account_identifiers` (bank/card/routing numbers or masked suffixes), SSN/TIN/EIN, PDF passwords, raw PDF or CSV text lines, `ai_jobs/.redaction_maps/` contents, email addresses, phone numbers, and full absolute OS paths containing usernames/home directories.
  - **Category 3/4 & attributed financial content:** transaction `raw_description`, merchant strings, household member names, free-text CLI arguments (`--notes`, `--title`, `--name`), account balances, holding market values, or household net worth.

### 8.4 Initial `finding.code` Vocabulary (Extensible)
Diagnostic warnings and errors emitted to telemetry and summarized by `caspar doctor` use concise `UPPER_SNAKE_CASE` finding codes. The following initial vocabulary is normative and MAY be extended as new diagnostics are added:

- **Integrity, Config & Placement (Hard Errors — Exit `10`):**
  `CONFIG_INVALID`, `LEDGER_INTEGRITY_ERROR`, `SOURCE_FILE_MISSING`, `SOURCE_FILE_HASH_MISMATCH`, `SOURCE_FILE_MISPLACED`, `OPS_LOG_INVALID`
- **Duplicates (Hard Errors — Exit `11`):**
  `DUPLICATE_STATEMENT`, `JOB_ALREADY_APPLIED`
- **Parsing, Profiles & PDFs (Errors — Exit `12`; Borderline — Exit `3`):**
  `CSV_PROFILE_NO_MATCH`, `CSV_PROFILE_AMBIGUOUS`, `CSV_PARSE_ERROR`, `PDF_ENCRYPTED`, `PDF_SCANNED_NO_TEXT`, `CSV_HIGH_IGNORE_RATIO`, `CSV_PERIOD_SLICE_DROP`, `PDF_SPARSE_SUMMARY_YIELD`, `REDACTION_PASS2_HIT`
- **Grounding & AI Contract (Hard Errors — Exit `13`):**
  `PDF_UNGROUNDED_VALUE`, `AI_JOB_UNKNOWN`, `AI_PAYLOAD_INVALID`, `AI_TOKEN_UNKNOWN`
- **Reconciliation & FX (Errors — Exit `14` / `15`; Borderline — Exit `3`):**
  `RECON_MISMATCH`, `RECON_NEAR_TOLERANCE`, `RECON_MANUAL_COMMIT`, `CONTINUITY_GAP`, `FX_RATE_MISSING`, `FX_RATE_INVALID`
- **Backtest (Hard Errors — Exit `16`):**
  `BACKTEST_DIFF_DETECTED`
- **Ledger Health, Freshness & Telemetry Forensics (Borderline — Exit `3`):**
  `PARTIAL_CONSOLIDATED_PDF_COVERAGE`, `SNAPSHOT_APPROACHING_STALE`, `SNAPSHOT_STALE`, `UNCATEGORIZED_HIGH_SHARE`, `AI_LOW_CONFIDENCE_PRESENT`, `CC_PAYMENT_OVERDUE_OR_DELTA`, `CC_UNLINKED_LIKELY_PAYMENT`, `AI_JOB_ORPHANED`, `RETRY_LOOP_DETECTED`, `RECENT_ERROR_SPIKE`, `PARSER_DRIFT_DETECTED`

### 8.5 Normative Borderline Thresholds
Borderline thresholds are defined as normative constants calibrated conservatively (preferring early warning over silent degradation):
- `CSV_HIGH_IGNORE_RATIO`: `rows_ignored / rows_read > 0.20` (when `rows_read >= 5`).
- `CSV_PERIOD_SLICE_DROP`: `rows_sliced_out >= 1` on a paired CSV period slice.
- `PDF_SPARSE_SUMMARY_YIELD`: allowlist-retained summary lines `< 3` OR `pdf_lines_kept / pdf_lines_total < 0.05` (when `pdf_lines_total > 0`).
- `REDACTION_PASS2_HIT`: `>= 1` Pass 2 replacement (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, or `ADDR_XX`) during `onboard start` or `export-ai`.
- `RECON_NEAR_TOLERANCE`: `0 < |reconciliation_delta| <= tolerance` (non-zero delta passing only within tolerance).
- `SNAPSHOT_APPROACHING_STALE` / `SNAPSHOT_STALE`: statement-backed active account snapshot `> 30` days (approaching) / `> 45` days (stale); manual snapshot or virtual `Assets`/`Liabilities` valuation `> 75` days (approaching) / `> 90` days (stale).
- `UNCATEGORIZED_HIGH_SHARE`: uncategorized transactions exceed `10%` of the latest month's operating transactions (when `>= 5` operating transactions exist).
- `AI_LOW_CONFIDENCE_PRESENT`: `>= 1` un-overridden AI classification with `ai_confidence < 0.75`.
- `AI_JOB_ORPHANED`: an unapplied redaction map (`applied: false`) in `ai_jobs/.redaction_maps/` is older than `7` days.
- `RETRY_LOOP_DETECTED` (in `doctor`): `>= 3` failed invocations sharing the same `job_id` or `input_set_hash` within any 24-hour window inside `--since`.
- `RECENT_ERROR_SPIKE` (in `doctor`): `>= 3` failed invocations (`exit_code >= 10` or `1`) within `--since` that have no subsequent clean run for the same command/target.
- `PARSER_DRIFT_DETECTED` (in `doctor`): a `profile_id`'s latest `rows_ignored / rows_read` ratio exceeds its historical median across prior logged runs by `> 0.20` (when `>= 3` prior runs exist in the log).

---

## 9. Behavioral Acceptance Criteria

Static analysis, typing, and engineering standards live in [`AGENTS.md`](AGENTS.md). An implementation conforms to this specification only when automated behavioral tests pass covering at minimum:
1. **End-to-End Workspace Lifecycle & Config Resolution:** `~/.config/caspar.yaml` resolution & precedence (`--data-dir` > `CASPAR_DATA_DIR` > `~/.config/caspar.yaml`, and `--statements-dir` > `CASPAR_STATEMENTS_DIR` > `~/.config/caspar.yaml` > `config/household.yaml`), strict containment inside `<statements_dir>/<source_dir>/` (rejecting paths outside `statements_dir`, bare root files, or mismatched `source_dir`s with exit `10`), `source_dir` isolation across institutions sharing generic filenames, `init` → `scan` → `ingest` (CSV and paired CSV+PDF, including zero-match and multi-profile-match exit `12` failure cases) → `doctor` → `export-ai` → `import-ai` → `override` / `payment-link` / `rule` / `asset` / `liability` → `report` → `export-csv`, verified against a realistic multi-member, multi-currency synthetic household dataset.
2. **2-Step Orthogonal Account Onboarding (`caspar onboard start` ↔ `caspar onboard finish`):** Proves onboarding a brand-new account via CLI flags with non-matching CSV + PDF filenames inside `<statements_dir>/<source_dir>/` (both credit card and brokerage Positions + Activity CSVs) redacts all new-account identifiers and member names in Step 1, rejects wrong file pairs or unreconciled/ungrounded AI proposals with the expected domain exit codes (`10`–`14`) and zero disk writes under `<data-dir>` while staying retryable, and on verified reconciliation atomically writes `config/accounts.yaml` and `config/csv_profiles/*.yaml` (with `source_dir`) with **zero** writes to `ledger/caspar.db` and **zero** file moves or modifications under `statements_dir`.
3. **Paired CSV + PDF Ingestion, Hardened CSV Parsing & Verbatim PDF Grounding:** Proves both auto-stem pairing and explicit non-matching filename pairing for banking/card (`Transactions CSV + PDF`) and brokerage (`Positions CSV + optional Activity CSV + PDF`), including header banners, disclaimer footers, dual-table CSV sections, settlement-adjusted dates, `Debit`/`Credit` pairs, `transfer_row_patterns` auto-tagging as `Internal Transfer`, dormant 0-transaction statements, verbatim PDF text-layer grounding rejection of fabricated digits (exit `13`), encrypted/scanned PDF rejection (exit `12`), and in-place relative path recording under `statements_dir`.
4. **Virtual `Assets` & `Liabilities` + Life-Event Integration:** Proves home/vehicle entries in virtual `Assets` and manual debts in virtual `Liabilities` contribute smoothly to Net Worth with proportional member ownership, stale-valuation `> 90d` flags (and statement-backed `> 45d` stale snapshot flags), and historical preservation when values are updated or zeroed out; and linked life-event cash outflows are excluded from operating cash flow by default and included under `--include-one-offs`.
5. **Exact Decimal, Reconciliation Diagnostics, CC Statement Payment Linking & AI-Assisted Reconciliation:** Penny-level bank/card reconciliation pass & fail (`±$0.01`, exit `14`), optional `total_credits`/`total_debits` and per-row running-balance verification, automated deterministic diagnostics (sign inversion, missing/duplicate row, date-boundary cutoff, running-balance localization, missing brokerage cash sweep), `export-ai reconcile` → `import-ai` patch verification (both passing and still-mismatched exit `14` rollback), statement-authoritative brokerage holding pricing & `qty * price` checks, invalid/missing FX rate rejection (exit `15`), internal transfer pairing, automatic single/multi-payment and manual credit card statement payment linking (`caspar payment-link`), unlinked likely credit card payment (missing statement) detection, sign-safe uncategorized cash flow, statement coverage disclosure, and zero-MAD rolling baseline behavior.
6. **Override Non-Clobbering, Precedence & Few-Shot Examples:** Proves re-running `ingest`, adding/toggling rules, and running `import-ai categorize` NEVER overwrite `config/overrides.yaml` (neither transaction overrides nor manual statement payment links); strict precedence (`Override > Active Rule > AI > Uncategorized`) holds; and `export-ai categorize` includes bounded, redacted post-override `few_shot_examples[]` reflecting effective overrides.
7. **Built-In PII Redaction, Personal Blocklist, Audit Summary, Single-Use Maps & `inspect-pdf`:** Automated leakage and false-positive regression tests proving exported bundles (`onboard` and `export-ai`, including locally extracted PDF text) contain **zero** configured real member names, account names, institution names, account identifiers/last-4s, virtual asset/liability names, optional `config/privacy.yaml` personal blocklist entries (`addresses[]`, `employers[]`, `contacts[]`, `sensitive_terms[]`, `extra_identifiers[]` including flexible separator matching for 6+ char IDs), emails, phone numbers, unrecognized account-like/SSN/EIN/contextual-4-digit-suffix numerals, conservative US street addresses/`STATE ZIP`, raw binary PDFs, or local redaction maps—while preserving normal merchant names, calendar dates/years, and monetary figures and dropping non-financial PDF blocks (upright or rotated mailing addresses, unconfigured co-owner/advisor names, salutations, including on shared multi-column layout lines) via financial-summary allowlist filtering; Pass 1 vs. Pass 2 tokenization (`ACCT_*`, `ASSET_*`, `LIABILITY_*`, `MEMBER_*`, `ADDR_*`, `EMPLOYER_*`, `PERSON_*`, `SENSITIVE_*`, `ID_*`, `EMAIL_01`, `PHONE_01`, `NUM_01`) is consistent and collision-free; `onboard start` and `export-ai` print a concise local-only Pass 1/Pass 2 redaction audit summary and emit an explicit `REDACTION_PASS2_HIT` warning with exit `3` whenever Pass 2 fires; `caspar inspect-pdf` operates read-only without workspace resolution to display SHA-256, page count, `pdf_lines_kept / pdf_lines_total`, filtered summary text, and grounding dates/numbers; redaction maps are never reused across distinct jobs; and `import-ai` / `onboard finish` unambiguously resolve tokens and reject unknown tokens (exit `13`) or already-applied `job_id`s (exit `11`) atomically.
8. **ACID Atomicity, Deterministic IDs & Duplicate Guards:** Re-ingesting a duplicate PDF SHA-256 for the same account (`(account_id, pdf_sha256)`) or duplicate CSV SHA-256 for the same account and period (`(account_id, file_sha256, period_end)`) via explicit file arguments fails cleanly with exit `11` (including across multi-account CSVs and multi-statement AI imports) with zero partial writes, while directory scans skip already-committed statements cleanly and reusing a single multi-month CSV across distinct monthly PDFs records its exact relative path and succeeds cleanly; importing a malformed, ungrounded, or unreconciled AI JSON leaves `ledger/caspar.db` and `config/` completely unchanged; identical legitimate same-day charges within one statement are preserved while overlapping-period duplicates across statements are dropped; and rebuilding the same statements in a fresh workspace in a different chronological order reproduces identical `statement_id`, `txn_id`, `snapshot_id`, and `holding_id` values.
9. **Markdown Report Golden Verification:** Generated single-file Markdown report contains all 5 required sections (including Financial Accounts + Virtual `Assets`/`Liabilities` tables, Credit Card Statement Payments table, and computed Needs Attention tables), accurate USD + native formatting, anomalies-first ordering, stale-valuation/snapshot badges, statement coverage disclosures, and clean empty-state disclosures.
10. **Statement Tree Triage (`caspar scan`) & Durable Operation Log (`ops_log.jsonl`):** `caspar scan` accurately classifies unonboarded directories, unmatched CSVs, unconfigured multi-account identifiers, pending PDF/CSV+PDF extractions, ready standalone CSVs, already-ingested files, and misplaced root files (exit `10`); every real mutating command appends a valid entry to `ops_log.jsonl` (with applied AI JSON archived in `ai_jobs/applied/`), while `--dry-run`, read-only, export, zero-commit `ingest`, and failed commands append nothing to `ops_log.jsonl`.
11. **Read-Only Backtesting (`caspar backtest`):** `caspar backtest` replays committed statements across `--all`, `--institution`, `--source-dir`, `--account`, `--period`, and `--statement` filters (covering CSV, paired CSV+PDF including reused multi-month CSVs, coarse PDF-only, and reconciled statements) inside a read-only sandbox—exiting `0` (or `3` with warnings) with zero `<data-dir>` mutations on exact match, exiting `16` with exact diffs when a profile or rule changes, and exiting `10` when a committed source file is missing or modified.
12. **Structured Telemetry Logging, Global Exit Codes & `caspar doctor` Forensics:** Proves every CLI invocation (including read-only, `--dry-run`, and failed runs) appends valid `v: 1` JSONL telemetry records outside `<data-dir>` (respecting `--log-file`, `CASPAR_LOG_FILE`, `--no-log`, size rotation, and fail-safe unwritable-path handling) while keeping `<data-dir>` unmutated and never logging forbidden Category 2 or Category 3/4 fields (account identifiers, member names, raw descriptions, raw PDF/CSV text, balances, or absolute home paths); proves global fine-grained exit codes (`0`, `2`, `3`, `10`–`16`) across commands (including exit `3` on borderline warnings such as `CSV_HIGH_IGNORE_RATIO`, `REDACTION_PASS2_HIT`, `RECON_MANUAL_COMMIT`, `CONTINUITY_GAP`, and `SNAPSHOT_STALE`); and proves `caspar doctor` detects config/FK/`ops_log`/SHA-256 failures (exit `10`), orphaned unapplied `ai_jobs/` and ledger quality warnings (exit `3`), and telemetry-log forensic patterns (`RETRY_LOOP_DETECTED`, `RECENT_ERROR_SPIKE`, `PARSER_DRIFT_DETECTED`) while skipping older/unknown `v` schema lines cleanly and never re-parsing historical PDFs.
