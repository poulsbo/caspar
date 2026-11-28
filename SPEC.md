# Caspar — Behavioral & Interface Specification

> **Document Status:** Stage 2 — Draft Behavioral Specification (Rev 3, awaiting sign-off)  
> **Role:** Authoritative source of truth for Caspar's externally observable behavior, interfaces, data contracts, mathematical rules, and verification gates.  
> **Audience:** Human operator and AI coding agents implementing or maintaining Caspar.  
> **Normative Rule:** This document specifies *what* Caspar must do, not *how* internal code is structured. Internal module layout, class hierarchies, function/method names, internal SQL table DDL, and third-party library choices are intentionally unspecified unless explicitly required as an external interface or verification gate.

The key words **MUST**, **MUST NOT**, **SHOULD**, **SHOULD NOT**, and **MAY** are used normatively.

---

## 1. Scope, Mental Model & Fixed Conventions

### 1.1 Purpose
Caspar is a local-first, single-household personal finance CLI that:
1. Maintains a durable household data workspace combining small, human-edited **YAML** configuration/override files with a single ACID **SQLite 3** ledger database.
2. Deterministically ingests periodic **CSV**, **OFX**, and **QFX** statements from banks, credit cards, and brokerages.
3. Defers **PDF extraction**, **unmatched transaction categorization**, **AI-assisted reconciliation**, and **qualitative monthly review** to an optional, stateless **Offline Batch AI Job** protocol (`export-ai` ↔ `import-ai`) with built-in, non-switchable PII redaction and mandatory deterministic reconciliation.
4. Computes **static financial state** (USD net worth, liquidity breakdown, proportional member ownership, cross-brokerage holdings rollup, and manual physical assets & liabilities) and **cash flow behavior** (monthly inflows/outflows, transfer exclusion, one-off life-event isolation, rolling category baselines using median and **Median Absolute Deviation (MAD)**).
5. Emits a concise terminal summary and a **single-file GitHub-Flavored Markdown report**.

### 1.2 Conceptual Mental Model (Not Double-Entry)
Caspar is deliberately **not** a double-entry ledger. Its behavioral model consists of two decoupled tracks linked only during per-statement reconciliation and one-off life-event tagging:
- **Static State (Net Worth) is Snapshot-Driven:** Net worth is computed strictly from point-in-time balance snapshots of financial accounts plus dated valuation entries inside two built-in virtual accounts—**`Assets`** (non-statement/physical assets such as a home or vehicle) and **`Liabilities`** (non-statement/manual debts). Net worth is **never** computed by summing transactions since day 1.
- **Cash Flow & Behavior is Transaction-Driven:** Transactions serve two purposes: (1) verifying the arithmetic of an individual statement period (`opening + sum(period txns) == closing`), and (2) measuring monthly operating inflows, outflows, and category spending trends.
- **Big Purchases & Life Events:** When the household acquires a physical asset (for example, buying a `\$650,000` home with a `\$130,000` down payment and a `\$520,000` mortgage), the checking statement reflects the `-\$130,000` balance change and wire transaction; the virtual **`Assets`** account holds a dated valuation entry for the home (`+\$650,000`); the mortgage is tracked either as a statement-backed `loan` account or as a dated entry in virtual **`Liabilities`** (`-\$520,000`); and a **Life Event** tags the `-\$130,000` wire so operating cash flow and spending baselines remain undistorted while Net Worth transitions smoothly. Future value updates simply add a new dated valuation entry (no synthetic appreciation transactions).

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
  - `type`: `checking` | `savings` | `credit_card` | `brokerage` | `retirement` | `loan`
  - `subtype` (optional free text)
  - `account_identifiers` (optional list of known account numbers, masked suffixes, or card last-4 digits used for matching statements and PII redaction)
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
- Fields: `statement_id`, `account_id`, `source_file` (relative archived path), `source_format` (`csv` | `ofx` | `qfx` | `pdf_ai`), `file_sha256`, `period_start`, `period_end`, `currency`, `opening_balance` (optional if source format omits it), `closing_balance` (optional if source format omits it), `reconciliation_status` (`verified` | `mismatch` | `manual` | `unverified_no_balance`), `reconciliation_delta` (decimal in native currency, `0.00` when verified), `provenance` (e.g., deterministic profile ID, `ofx-parser`, or AI job IDs), `ingested_at`.
- Invariants:
  - `file_sha256` MUST be unique across committed statements; attempting to re-ingest a file with an already-recorded `file_sha256` MUST be rejected without mutating the ledger.
  - `period_start <= period_end`.

### 2.6 Balance Snapshots
- Fields: `snapshot_id`, `account_id`, `statement_id` (nullable for manual balance snapshots on institution accounts), `as_of_date`, `balance` (signed decimal in native currency), `currency`, `source` (`statement` | `manual`), `notes` (optional).
- Invariant: `currency` MUST match the referenced account's `currency`.

### 2.7 Holding Snapshots & Statement-Authoritative Pricing
- Fields: `holding_id`, `account_id`, `statement_id` (nullable), `as_of_date`, `symbol` (normalized uppercase ticker, or `CASH`), `name`, `asset_class` (`etf` | `equity` | `mutual_fund` | `bond` | `cash` | `other`), `quantity` (decimal `>= 0`), `unit_price` (decimal `>= 0`, native currency), `price_source` (`statement` | `derived_from_statement` | `manual`), `market_value` (decimal `>= 0`, native currency), `currency`.
- Pricing & Reconciliation Invariants:
  - **Statement-Authoritative Pricing:** Equity, ETF, mutual fund, and bond prices MUST be sourced exclusively from periodic brokerage statements (OFX/QFX investment positions, brokerage position CSVs, or `extract_statement` PDF AI jobs) as of each statement's `as_of_date`. Caspar MUST NOT fetch external market quotes and MUST NOT retroactively re-price a statement's holdings using prices from another statement or date, so holdings always reconcile strictly to the brokerage statement's printed closing balance.
  - **Derived Unit Price:** If a brokerage statement reports `quantity` (`> 0`) and `market_value` but omits an explicit `unit_price`, Caspar MUST derive `unit_price = market_value / quantity` (in high-precision decimal arithmetic) and record `price_source = derived_from_statement`.
  - Holdings from a statement snapshot represent the complete position set for that account on `as_of_date`.

### 2.8 Transactions
- Fields:
  - Identity & source: `txn_id` (stable unique ID), `account_id`, `statement_id`, `posted_date`, `dedup_fingerprint`
  - Amounts: `amount` (signed decimal in native currency), `currency`, `settled_usd_amount` (optional exact signed USD amount if printed by the statement)
  - Descriptions: `raw_description`, `normalized_merchant`, `card_member_hint` (optional)
  - Transfer & event links: `is_internal_transfer` (boolean), `transfer_pair_id` (nullable `txn_id`), `life_event_id` (nullable `event_id`)
  - Automated classification: `rule_id` (nullable `rule_id`), `auto_category_id` (nullable), `auto_member_ids` (nullable: `shared` or list of `member_id`s), `ai_category_id` (nullable), `ai_member_ids` (nullable), `ai_confidence` (nullable decimal in `[0, 1]`), `ai_job_id` (nullable)
- Invariants:
  - `txn_id` MUST be immutable once created so overrides, transfer pairs, and AI job results never lose referential integrity.
  - Duplicate transactions within the same account sharing an identical `dedup_fingerprint` MUST NOT be double-inserted across overlapping statement periods. Identical same-day/same-amount/same-merchant charges appearing multiple times within a *single* statement MUST be distinguished by an occurrence index within that statement so legitimate duplicate charges are preserved.

### 2.9 Human Overrides (Physically Separate YAML & Authoritative)
- Fields (per overridden `txn_id` in `config/overrides.yaml`): `txn_id` (unique key), `override_category_id` (nullable), `override_member_ids` (nullable: `shared` or list of `member_id`s), `is_one_off_exception` (boolean, default `false`), `override_life_event_id` (nullable), `notes` (optional), `updated_at`.
- Invariants:
  - `txn_id` MUST reference an existing transaction in `ledger/caspar.db`.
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
Caspar separates **user-level pointer configuration** from the **household data directory** so commands work seamlessly from any working directory without passing `--data-dir` on every call.

- **User Config File:** Located at `$XDG_CONFIG_HOME/caspar.yaml` if `XDG_CONFIG_HOME` is set and non-empty, otherwise `~/.config/caspar.yaml`.
  - Minimal YAML schema:
    ```yaml
    data_dir: ~/caspar-data
    ```
  - Supports `~` home-directory expansion and relative paths resolved relative to the config file's parent directory.
  - If an unrecognized key is present in `~/.config/caspar.yaml`, Caspar MUST fail validation loudly (exit `2`) rather than silently ignoring typos.
- **Workspace Resolution Precedence (highest to lowest):**
  1. Explicit `--data-dir <path>` CLI option.
  2. `CASPAR_DATA_DIR` environment variable (if set and non-empty).
  3. `data_dir` in `$XDG_CONFIG_HOME/caspar.yaml` / `~/.config/caspar.yaml`.
  4. Otherwise exit `2` with an actionable error advising the user to run `caspar init <data-dir>` or set `data_dir` in `~/.config/caspar.yaml`.

### 3.2 Workspace Directory Layout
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
│   └── csv_profiles/
│       └── <profile_id>.yaml
├── inbox/
├── archive/
│   └── YYYY-MM/
├── ledger/
│   └── caspar.db
├── ai_jobs/
│   ├── outbox/
│   ├── inbox/
│   └── .redaction_maps/
└── reports/
```

### 3.3 Storage, Format & Ownership Guarantees
- **Human-Owned YAML (`config/`):**
  - All files under `config/` are UTF-8 YAML (no BOM), human-editable, and Git-diffable.
  - `ingest`, `export-ai`, `import-ai`, and `report` MUST NEVER overwrite or strip user entries in `config/`.
  - Explicit human-edit CLI helpers (`override set`, `rule add`, `asset set`, `liability set`, `life-event add`, `fx set`) MUST write YAML files atomically (temporary file in same directory + atomic rename).
- **Engine-Managed SQLite Ledger (`ledger/caspar.db`):**
  - `ledger/caspar.db` MUST be a standard SQLite 3 database storing statements, balance snapshots, holding snapshots, transactions, imported AI monthly review digests, and committed AI job IDs.
  - Monetary and numeric columns MUST be stored losslessly without binary floating-point rounding (e.g., exact decimal text representation).
  - Foreign-key integrity MUST be enforced on every connection.
  - Every mutating command (`ingest`, `import-ai`) MUST execute its ledger writes inside a single ACID SQLite transaction so any validation or reconciliation error rolls back cleanly with **zero partial writes**.
  - Schema versioning MUST be recorded in the database so future upgrades fail cleanly or migrate explicitly rather than silently corrupting data.
- **Plain-Text Portability:** `caspar export-csv <out-dir>` MUST be able to dump all ledger tables from `ledger/caspar.db` into clean, deterministically sorted RFC 4180 UTF-8 CSV files at any time for ad-hoc inspection or plain-text backup.

### 3.4 Declarative CSV Ingestion Profiles (`config/csv_profiles/<profile_id>.yaml`)
Each bank/card CSV profile MUST declaratively specify:
- `profile_id` and target `account_id`
- `filename_patterns` (list of glob/regex patterns used to auto-match files in `inbox/`)
- `delimiter` (default `,`), `skip_rows` (default `0`), `has_header` (default `true`)
- Column mappings: `date_column`, `date_format` (e.g., `%m/%d/%Y`), `description_column`, optional `category_hint_column`, optional `card_member_column`, optional `running_balance_column`, optional `currency_column`
- Amount convention: either a single `amount_column` (with `negate_amount: true|false`) OR paired `debit_column` and `credit_column`
- Optional `ignore_row_patterns` (e.g., pending rows or summary footers)

---

## 4. CLI Interface & Behavioral Contract

All commands accept global options: `--data-dir <path>` (overrides `CASPAR_DATA_DIR` and `~/.config/caspar.yaml`) and `--quiet` / `--verbose`.

### 4.1 Exit Codes
- `0`: Success.
- `1`: Validation, schema, profile-matching, referential integrity, or mathematical reconciliation failure (zero ledger mutations).
- `2`: CLI argument/usage error or missing/invalid user config / workspace.

### 4.2 Commands

#### `caspar init <data-dir> [--force] [--set-default]`
- Creates the workspace directory tree, default `config/categories.yaml` (14 system categories), starter `household.yaml`, `accounts.yaml`, `assets_liabilities.yaml`, `rules.yaml`, `overrides.yaml`, `life_events.yaml`, `fx_rates.yaml`, an example CSV profile, and an initialized empty `ledger/caspar.db`.
- Idempotent: without `--force`, MUST NOT overwrite existing files or an existing `ledger/caspar.db`, and MUST report skipped files.
- User config file (`~/.config/caspar.yaml`): if the file does not exist yet, `init` MUST create it pointing `data_dir` to the initialized directory; if it already exists, `init` MUST NOT overwrite it unless `--set-default` is explicitly passed.

#### `caspar validate`
- Validates `~/.config/caspar.yaml` (if used), every YAML file in `config/`, and the integrity of `ledger/caspar.db` against all schema rules, decimal bounds, and cross-store referential integrity invariants (Section 2)—including verifying that every `txn_id` in `config/overrides.yaml` exists in `ledger/caspar.db` and that every `account_id` in `ledger/caspar.db` exists in `config/accounts.yaml`.
- Reports every violation with source file/table, identifier, and human-readable reason.
- Exits `0` if and only if zero violations exist; otherwise exits `1`.

#### `caspar ingest [<path>] [--profile <profile_id>] [--account <account_id>] [--accept-mismatch] [--dry-run]`
- Scans `inbox/` (or `<path>` if provided) for statement files.
- **CSV Profile Matching:**
  - If `--profile <profile_id>` is supplied, uses that profile (failing with exit `1` if unknown).
  - Otherwise matches filename against `filename_patterns` across all `config/csv_profiles/*.yaml`.
  - MUST fail with exit `1` and an actionable error if **zero** profiles match OR if **multiple** profiles match (listing all conflicting `profile_id`s and advising the user to pass `--profile <profile_id>` or narrow the filename patterns).
- **OFX / QFX:** Parses checking, savings, credit-card, and brokerage OFX/QFX statements; maps to an account via `--account` or configured `account_identifiers` match (failing with exit `1` if zero or multiple accounts match).
- **PDF:** Reports each PDF found in `inbox/` and instructs the user to run `caspar export-ai extract` (does not attempt fragile heuristic PDF parsing).
- **Processing Pipeline per Deterministic File:**
  1. Compute SHA-256; reject if already present in `ledger/caspar.db`.
  2. Parse statement metadata, balances, holdings (if brokerage OFX/CSV), and transactions.
  3. Run automated deterministic reconciliation and diagnostics (Section 6.2). If a mismatch exceeds tolerance:
     - Default: roll back without mutating `ledger/caspar.db`, print the exact delta and deterministic diagnostic findings, and advise running `caspar export-ai reconcile` (or `--accept-mismatch`), then exit `1`.
     - With `--accept-mismatch`: commit with `reconciliation_status=manual` and record `reconciliation_delta` (surfaced automatically in the report's Needs Attention section).
  4. Deduplicate transactions against existing account transactions using deterministic fingerprints.
  5. Match internal transfers across accounts (Section 6.3).
  6. Apply active deterministic `config/rules.yaml` rules (Section 6.7), leaving `config/overrides.yaml` untouched.
  7. Commit all records inside one ACID SQLite transaction and move the processed source file into `archive/YYYY-MM/` (skipped under `--dry-run`).

#### `caspar export-ai <extract|categorize|reconcile|review> [--month YYYY-MM] [--format zip|md] [--output <path>]`
- Generates an offline AI Job bundle in `ai_jobs/outbox/` (or `--output`) with **mandatory, non-switchable PII redaction** and a **fresh single-use redaction map** (Section 5).
- `extract`: Packages pending PDFs from `inbox/` (or explicit `--file <pdf>...`) along with `PROMPT.md`, `schema.json`, and redacted account context (always `.zip`).
- `categorize`: Packages ONLY transactions that currently have no human override and no active deterministic rule match (scoped to `--month` if given, otherwise all uncategorized transactions), along with active redacted `rules.yaml`, `categories.yaml`, redacted member tokens, and **curated redacted post-override few-shot examples** from previously categorized transactions (Section 5.3). Exits `0` cleanly without writing an empty bundle if zero transactions need categorization.
- `reconcile`: Exports a reconciliation assistance bundle for a mismatched statement (`--statement <statement_id>` for a previously `--accept-mismatch` committed statement, or `--file <path>` / `--failed-import <result.json>` for an uncommitted statement that failed reconciliation). Includes balances, exact delta, deterministic diagnostic findings (Section 6.2), redacted parsed rows/holdings, and raw PDF attachment when applicable.
- `review`: Packages a pre-computed deterministic monthly summary (Section 6) for `--month` (default: latest month with data), rolling category baselines, life events, and redacted top flagged transactions.
- Saves the reversible local redaction map strictly in `ai_jobs/.redaction_maps/<job_id>.json` (NEVER inside the exported bundle).

#### `caspar import-ai <result-path> [--accept-mismatch] [--dry-run]`
- Accepts a `.json` file, a `.zip` containing `result.json`, or a `.md`/`.txt` file containing a fenced `json` code block.
- Identifies `job_id` from the result payload and loads its corresponding local redaction map from `ai_jobs/.redaction_maps/<job_id>.json` (failing with exit `1` if no map exists for `job_id` or if `job_id` was already committed).
- Validates strictly against the job's schema (rejecting unknown fields, malformed decimals/dates, unknown category IDs, or unrecognized redaction tokens).
- De-tokenizes opaque PII aliases back to internal household IDs and applies job-type-specific gates inside a single ACID transaction (Section 5.3).
- On any validation or reconciliation error: rolls back cleanly (**zero disk mutations**), prints exact diagnostics (including deterministic reconciliation diagnostics and a follow-up prompt/reconcile hint on mismatch), and exits `1`.

#### `caspar report [--month YYYY-MM] [--member everyone|shared|<member_id>] [--include-one-offs] [--output <path>]`
- Defaults to the latest month present in the ledger or virtual accounts, member scope `everyone`, and one-offs excluded from operating cash flow.
- Prints a concise terminal summary and writes a **single-file GitHub-Flavored Markdown report** (default: `reports/report_<YYYY-MM>.md`, or `reports/report_<YYYY-MM>_<member>.md` when filtered) adhering strictly to Section 7.

#### `caspar export-csv <out-dir>`
- Exports all ledger tables from `ledger/caspar.db` into deterministically sorted, RFC 4180 UTF-8 CSV files inside `<out-dir>` (`statements.csv`, `balances.csv`, `holdings.csv`, `transactions.csv`) for human inspection or plain-text backup.

#### Lightweight Data-Management Subcommands
Caspar SHOULD provide thin, validated CLI helpers equivalent to editing the corresponding YAML files in `config/` directly:
- `caspar override set <txn_id> [--category <category_id>] [--member shared|<member_id>...] [--one-off true|false] [--life-event <event_id>] [--notes <text>]`
- `caspar rule add --type <type> --pattern <pattern> [--category <category_id>] [--member ...] [--notes <text>]`
- `caspar rule toggle <rule_id> --active true|false` / `caspar rule list`
- `caspar asset set <entry_id> --value <decimal>=0 --date <YYYY-MM-DD> [--name <name>] [--currency <CCY>] [--ownership ...] [--life-event <event_id>] [--notes <text>]`
- `caspar liability set <entry_id> --value <decimal<=0> --date <YYYY-MM-DD> [--name <name>] [--currency <CCY>] [--ownership ...] [--life-event <event_id>] [--notes <text>]`
- `caspar life-event add --title <title> --date <YYYY-MM-DD> --type <type> [...]`
- `caspar fx set --from <CCY> --to USD --date <YYYY-MM-DD> --rate <decimal>`

---

## 5. Offline Batch AI Job Protocol & Built-In PII Redaction

### 5.1 Mandatory, Non-Switchable PII Redaction Contract
PII redaction MUST be built in and ALWAYS active on every `export-ai` invocation. Caspar MUST NOT expose any CLI flag, environment variable, or config option to disable redaction.

#### Two-Pass Consistent Tokenization
Redaction MUST run in two ordered passes so known entities always map to their structured entity tokens and unrecognized PII in free text maps to distinct numbered tokens:

1. **Pass 1 — Known Configured Entities (Structured Fields + Free-Text Occurrences):**
   Every configured entity referenced in `PROMPT.md` or `payload.json`—whether in a structured field or occurring inside a free-text description/title/note—MUST be replaced with its deterministic typed opaque token:
   - Household members (real `name` and `member_id`) → `MEMBER_01`, `MEMBER_02`, ... (retaining only non-PII `role`: `adult` | `dependent`).
   - Institution accounts (real `name`, `institution`, `account_id`, and every entry in `account_identifiers` such as known account numbers or card last-4 digits) → `ACCT_<TYPE>_01`, `ACCT_<TYPE>_02`, ... (e.g., `ACCT_CHECKING_01`, `ACCT_CREDIT_CARD_02`, `ACCT_BROKERAGE_01`, retaining `type`, `currency`, and ownership weights keyed by `MEMBER_XX`).
   - Virtual `Assets` entries (real `name` and `entry_id`) → `ASSET_01`, `ASSET_02`, ... (retaining `category`, `currency`, and ownership weights).
   - Virtual `Liabilities` entries (real `name` and `entry_id`) → `LIABILITY_01`, `LIABILITY_02`, ... (retaining `category`, `currency`, and ownership weights).
   - Transactions → `TXN_000001`, `TXN_000002`, ... (mapped 1:1 to internal `txn_id`).
   - Rules → `RULE_001`, `RULE_002`, ...
   - Life Events → `EVENT_001`, `EVENT_002`, ... (retaining `event_type` and `event_date`).
   - Statements (in `reconcile` jobs) → `STMT_01`, `STMT_02`, ...
2. **Pass 2 — Unrecognized PII Patterns in Free Text (Typed Numbered Tokens):**
   After Pass 1 has replaced all known configured entities, any *remaining* unrecognized PII patterns appearing in free-text fields (raw transaction descriptions, notes, event titles) MUST be replaced with consistent per-job numbered tokens (so repeated occurrences of the same value within a job receive the same token without exposing the underlying string):
   - Unrecognized email addresses → `EMAIL_01`, `EMAIL_02`, ...
   - Unrecognized phone numbers → `PHONE_01`, `PHONE_02`, ...
   - Unrecognized account-like, routing-like, card-like, or ID numerals (6+ consecutive digits, or masked patterns like `XXXX-1234` / `****1234` not matched to a configured account in Pass 1) → `NUM_01`, `NUM_02`, ...
   - Merchant names (e.g., `TRADER JOE'S`, `WHOLE FOODS`) and monetary amounts MUST be preserved so categorization and reconciliation remain accurate.

#### Single-Use Redaction Map Policy
- **Never Reused Across Jobs:** Every `export-ai` invocation MUST allocate a brand-new, globally unique `job_id` and generate a **fresh, single-use redaction map** stored locally at `ai_jobs/.redaction_maps/<job_id>.json`. A redaction map MUST NEVER be reused when exporting any subsequent AI job.
- **Retry Safety for the Same Job:** While a job has not yet been successfully committed (e.g., an earlier `import-ai` attempt for `<job_id>` failed validation or reconciliation and the user requests a corrected JSON from the AI chat), subsequent `import-ai` retries referencing that *same* `<job_id>` MAY read `<job_id>.json` until the job commits. Once committed, re-importing the same `job_id` MUST be rejected as already applied.
- **Strict Isolation:** The redaction map MUST NEVER be placed inside any exported `.zip` or `.md` bundle.
- **Unambiguous Round-Trip Resolution:** Every AI response field referencing an account, virtual asset/liability entry, member, transaction, rule, statement, or event MUST use the exported opaque token for that `job_id`. On `import-ai`, any unrecognized token MUST fail validation with exit `1`.
- **PDF Extraction Transparency:** For `extract` and PDF-backed `reconcile` jobs, Caspar redacts all exported prompts, schemas, and metadata, and MUST remind the user in CLI output and `PROMPT.md` that raw binary PDF attachments still visually contain whatever text the issuing bank printed on the PDF pages.

### 5.2 Exported Job Bundle Contract
Every exported job includes:
- `PROMPT.md`: Clear task instructions, token usage rules, and instruction to output ONLY valid JSON conforming to `schema.json`.
- `schema.json`: Standard JSON Schema (Draft 2020-12) defining the exact expected `result.json` structure with `additionalProperties: false` on all objects.
- `payload.json`: Redacted input payload containing `job_id`, `job_type`, `schema_version`, and job-specific inputs.
- Raw PDF files (inside `attachments/` for `extract` jobs, and for `reconcile` jobs when the source statement is a PDF).
- When `--format md` is requested (`categorize`, `reconcile` without PDF, and `review`), `PROMPT.md`, `schema.json`, and `payload.json` MUST be combined cleanly into a single copy-pasteable Markdown file with fenced sections.

### 5.3 Per-Job Export & Import Behavior

1. **`extract` (`extract_statement`) Job:**
   - **Export:** Pending PDFs + redacted account catalog (`ACCT_*` tokens, `type`, `currency`) + `PROMPT.md` + `schema.json`.
   - **Import:** Result contains `job_id`, `job_type: "extract_statement"`, and `statements[]` (`source_file`, `account_token`, `period_start`, `period_end`, `currency`, optional `opening_balance` / `closing_balance`, `holdings[]`, `transactions[]`).
   - Checks file SHA-256 against committed statements (duplicate guard) and runs **mandatory deterministic reconciliation + diagnostics** (Section 6.2):
     - If reconciled within tolerance: commits statement (`verified`), balance snapshot, holdings, and deduplicated transactions in one ACID transaction, runs transfer matching and deterministic rules, and archives the PDF to `archive/YYYY-MM/`.
     - If mismatched: rolls back by default (exit `1`), prints exact delta + deterministic diagnostic findings + instructions to either request a corrected JSON or run `caspar export-ai reconcile --failed-import <result-path>`. With `--accept-mismatch`, commits with `reconciliation_status=manual` and records `reconciliation_delta`.

2. **`categorize` (`categorize_batch`) Job:**
   - **Export:** Unmatched transactions (`TXN_*` tokens) + active redacted `rules.yaml` + `categories.yaml` + redacted member tokens + **`few_shot_examples[]`**:
     - `few_shot_examples[]` MUST be drawn from previously categorized transactions using their **effective classification after applying human overrides** (`config/overrides.yaml` > active rules > confirmed AI classifications).
     - Priority order for selecting examples: (1) human-overridden transactions (`config/overrides.yaml`), (2) rule-classified transactions, (3) high-confidence (`>= 0.85`) AI transactions.
     - Examples MUST be deduplicated by `(normalized_merchant, effective_category_id, effective_member_tokens)`, balanced across represented categories (most recent first within each tier), capped at a configurable budget (default **50** examples), and fully redacted through Pass 1 + Pass 2 PII redaction.
     - Each example includes redacted `normalized_merchant`, redacted `raw_description`, `account_token`, signed `amount`, `currency`, `effective_category_id`, `effective_member_tokens` (or `"shared"`), and `origin` (`override` | `rule` | `ai_confirmed`).
   - **Import:** Result contains `job_id`, `job_type: "categorize_batch"`, `classifications[]` (`txn_token`, `category_id`, `member_tokens` or `"shared"`, `confidence` in `[0, 1]`, `rationale`), and optional `proposed_rules[]` (`pattern`, `category_id`, `member_tokens` or `"shared"`, `rationale`).
   - Every `txn_token` MUST resolve to a transaction that was part of the exported batch.
   - Updates ONLY `ai_category_id`, `ai_member_ids`, `ai_confidence`, and `ai_job_id` on matching rows in `ledger/caspar.db`. MUST NOT modify `config/overrides.yaml`, `config/rules.yaml`, or existing deterministic fields.
   - Classifications with `confidence < 0.75` remain flagged by their `ai_confidence` value and are surfaced automatically in the Markdown report's computed **Needs Attention** section until overridden or matched by an active rule.
   - Entries in `proposed_rules[]` MUST NEVER be auto-activated in `config/rules.yaml`; instead, `import-ai` MUST print them as human-readable suggestions (ready to add via `caspar rule add` or by editing `config/rules.yaml`).

3. **`reconcile` (`reconcile_statement`) Job:**
   - **Export:** Targets a statement with a reconciliation mismatch (either an uncommitted failed import/ingest or a committed `manual`/`mismatch` statement). Payload contains `statement_token`, `account_token`, `period_start`, `period_end`, `currency`, `opening_balance`, `closing_balance`, exact `reconciliation_delta`, all **deterministic diagnostic findings** (Section 6.2), all redacted parsed transactions and/or holdings for that statement (each with a stable line/item token), and the original PDF in `attachments/` if the statement is a PDF.
   - **Import:** Result contains `job_id`, `job_type: "reconcile_statement"`, `statement_token`, `diagnosis_summary`, and a list of atomic **`patches[]`** drawn from a closed set of operations:
     - `add_transaction` (missing fee, interest, or skipped transaction line)
     - `remove_transaction` (spurious subtotal or duplicated row, referenced by token)
     - `update_transaction` (fix sign, amount, or posted date on a specific row, referenced by token)
     - `add_holding` / `update_holding` / `remove_holding` (e.g., missing cash-sweep position or misread quantity/unit price/market value)
     - `update_statement_balances` (fix misread opening/closing balance with explicit citation)
   - **Mandatory Deterministic Verification Gate:** On `import-ai`, Caspar MUST apply `patches[]` to an in-memory staging copy of the statement and **re-run the exact deterministic reconciliation formulas** (Section 6.2).
     - If the patched statement now satisfies `|delta| <= tolerance`: commits the reconciled statement atomically (`reconciliation_status=verified`, `reconciliation_delta=0.00`, appending the reconciliation `job_id` to `provenance`), and updates affected balance/holding/transaction records in `ledger/caspar.db` without touching `config/overrides.yaml`.
     - If the patched statement *still* fails reconciliation: rolls back cleanly (**zero disk mutations**), prints the remaining delta and updated diagnostics, and exits `1` (unless `--accept-mismatch` is explicitly passed).

4. **`review` (`monthly_review`) Job (Optional):**
   - **Export:** Pre-computed deterministic monthly summary (Net Worth, deltas, holdings weights, cash flow, category behavior vs. rolling median ± MAD bands, life events, and redacted top flagged transactions).
   - **Import:** Result contains `job_id`, `job_type: "monthly_review"`, `month`, `digest_markdown` (calm narrative bullets referencing tokens that Caspar de-tokenizes before storing), and optional `anomalies[]` (`txn_token` or `category_id`, `severity`, `title`, `explanation`).
   - Validates all referenced tokens/IDs and stores the de-tokenized digest and `anomalies[]` in `ledger/caspar.db` for inclusion in `caspar report --month <month>`.

---

## 6. Deterministic Financial Math & Analytics Specification

### 6.1 FX Conversion (Fixed USD Pivot)
- If a value is already in `USD`, its USD value equals its native value.
- If a transaction has an explicit `settled_usd_amount`, that exact value MUST be used.
- Otherwise, look up the cached FX rate in `config/fx_rates.yaml` for `(native_currency -> USD)` with the latest `rate_date <= item_date`. If no rate exists on or before `item_date` for a required currency, Caspar MUST fail loudly with an actionable error indicating which FX rate to add via `caspar fx set`.
- If only the inverse pair `(USD -> native_currency)` exists, the implied rate MUST be `1 / inverse_rate` computed in high-precision decimal arithmetic.
- Display rounding: USD display totals round to 2 decimal places (`ROUND_HALF_EVEN`); intermediate calculations MUST retain full decimal precision (at least 10 decimal digits for FX and share math).

### 6.2 Mathematical Reconciliation & Automated Deterministic Diagnostics
- **Banking / Credit Card Statements** (when both `opening_balance` and `closing_balance` are present):
  $$\text{expected\_closing} = \text{opening\_balance} + \sum_{t \in \text{txns}} t.\text{amount}$$
  $$\Delta = \text{closing\_balance} - \text{expected\_closing}$$
  Status is `verified` if $|\Delta| \le 0.01$ (native currency); otherwise `mismatch`.
- **Brokerage Holdings Statements** (when `holdings` and `closing_balance` are present):
  - Portfolio check: $\Delta_{\text{portfolio}} = \text{closing\_balance} - \sum_{h \in \text{holdings}} h.\text{market\_value}$. Status is `verified` if $|\Delta_{\text{portfolio}}| \le 0.05$ (`0.01` when cash sweep is included as a `CASH` holding).
  - Per-holding check: each holding MUST satisfy $|h.\text{quantity} \times h.\text{unit\_price} - h.\text{market\_value}| \le \max(0.05,\ 0.001 \times h.\text{market\_value})$ (except `cash` where `quantity == market_value` and `unit_price == 1`). Any violating holding fails validation/reconciliation.
- **Automated Deterministic Diagnostics on Mismatch:** Whenever $|\Delta|$ exceeds tolerance, Caspar MUST automatically run deterministic diagnostics and output all applicable findings (and include them in any `export-ai reconcile` payload):
  1. **Global or Single-Row Sign Inversion:** Check whether negating *all* transaction amounts (common credit-card CSV sign inversion) or flipping the sign of any single transaction (magnitude $\approx |\Delta| / 2$) resolves the mismatch within tolerance; report exact candidate row(s).
  2. **Single Missing / Duplicate / Subtotal Row:** Check whether any single transaction (or pair of identical transactions) has magnitude matching $|\Delta|$ within tolerance, flagging probable duplicate or spurious subtotal rows.
  3. **Date-Boundary Cutoff Check:** Check whether transactions posted on `period_start - 1` or `period_end + 1` sum to $\Delta$ (or $-\Delta$), indicating statement cutoff leakage.
  4. **Running-Balance Localization:** When the source CSV/OFX includes a running balance column, walk chronologically and report the *first exact row* where `prior_running_balance + txn.amount != row_running_balance`.
  5. **Brokerage Diagnostics:** List every holding violating `quantity * unit_price ≈ market_value` with its exact row delta; if no `CASH` holding is present and $\Delta_{\text{portfolio}} > 0$, explicitly report `"Possible omitted cash sweep position equal to <delta>"`.

### 6.3 Internal Transfer Matching
- Two transactions $a$ and $b$ in **different accounts** MAY be deterministically paired as internal transfers when:
  1. Neither is already paired,
  2. They have opposite signs ($a.\text{amount\_usd} \times b.\text{amount\_usd} < 0$),
  3. $|a.\text{amount\_usd} + b.\text{amount\_usd}| \le \max(0.05,\ 0.005 \times |a.\text{amount\_usd}|)$ (`\$0.01` for same-currency USD transfers),
  4. $|a.\text{posted\_date} - b.\text{posted\_date}| \le 5\text{ days}$,
  5. Both accounts are household accounts and overrides/rules do not mark either as external income/expense.
- Any transaction explicitly classified into `Internal Transfer` by an override or active rule MUST have `is_internal_transfer = true`.
- Matched internal transfers MUST be excluded from operating inflows, operating outflows, and category spending totals.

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
- **Stale Valuation Flag:** Any `manual` balance snapshot or any virtual **`Assets`** / **`Liabilities`** entry whose latest `as_of_date` is more than **90 days** before `end_of_month(M)` MUST be flagged as stale in reports.

### 6.5 Cross-Brokerage Holdings Rollup
- For each `brokerage` and `retirement` account with holdings snapshots on or before `end_of_month(M)`, select the latest `as_of_date` per account (`<= end_of_month(M)`).
- Weight each holding's `quantity` and statement-authoritative USD `market_value` by $w(a, \text{scope})$.
- Group across all accounts by normalized uppercase `symbol`: sum `quantity`, sum USD `market_value`, compute `% of Invested Portfolio` (`symbol_value / total_holdings_value`, or `0%` if total is `0`), and list contributing accounts.
- **Cross-Brokerage Price Consistency:** Each holding retains its own statement-authoritative `unit_price` and `market_value` (Section 2.7). Even if two brokerages close on slightly different dates in the same month with minor unit-price differences for the same symbol, Caspar sums statement-authoritative `market_value` rather than overriding prices across accounts, guaranteeing exact reconciliation to the sum of brokerage balances.
- Reconcile total rolled-up holdings value against the active month's `Taxable Investments + Retirement` balance:
  - If all holdings snapshots are from month `M`, display the exact USD reconciliation delta.
  - If holdings snapshots are from an earlier month than `M`, disclose truthfully `"Latest available holdings as of YYYY-MM-DD"` rather than reporting a misleading delta.

### 6.6 Cash Flow & Rolling Category Behavior (Median ± MAD)
For target month `M` and member scope:
- **Member Attribution Filter for Transactions:**
  - `everyone`: include all transactions (weight `1`).
  - `shared`: include transactions whose effective attribution is `shared` (weight `1`).
  - `<member_id>`: include transactions attributed to `<member_id>` (weight `1`), or if attributed to a list of $k$ explicit members containing `<member_id>`, weight `1 / k`.
- **Operating Filter:** Exclude all transactions where `is_internal_transfer == true`. Unless `--include-one-offs` is set, also exclude transactions with a non-null `life_event_id` OR `is_one_off_exception == true`.
- **Headline Cash Flow Metrics:**
  - `Operating Inflows`: sum of USD amounts for included transactions with `effective_category.kind == "income"`.
  - `Operating Outflows`: positive magnitude of net spending across included `expense` categories (refunds in an expense category offset that category's gross outflows).
  - `Savings & Investment Contributions`: net USD outflows categorized as `savings_investment`.
  - `Net Cash Flow`: `Operating Inflows - Operating Outflows`.
  - `Savings Rate`: `Net Cash Flow / Operating Inflows` (`N/A` if `Operating Inflows <= 0`).
  - Track `Excluded One-Off Total` explicitly for report disclosure.
- **Category Behavior & Rolling Median ± MAD (Median Absolute Deviation) Baseline:**
  - For each `expense` category, compute `current_spend` for month `M` (positive USD spend, net of refunds in that category).
  - Gather historical monthly spend for the **prior 3 to 6 completed months** (`M - 6` through `M - 1` with ledger data, excluding one-offs and transfers).
  - If fewer than **3** prior months exist: status is `insufficient_history`.
  - Otherwise:
    - $\text{median} = \text{median}(h_1, \dots, h_k)$
    - $\text{MAD} = \text{median}(|h_1 - \text{median}|, \dots, |h_k - \text{median}|)$
    - Effective half-band: $\text{band} = \max(2 \times \text{MAD},\ 0.15 \times \text{median},\ \$25.00)$ (guarding zero-MAD constant bills while ignoring `< \$25` noise).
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
   - Title (`# Caspar Household Financial Report — <Month Label>`), Member Scope, One-Off Mode (`Excluded from Operating Baseline` vs. `Included`), Generated UTC timestamp, Reporting Currency (`USD`), and a compact **Data Health Banner** (statement reconciliation status counts, low-confidence AI classification count, uncategorized transaction count).
2. **Static State: Net Worth & Balance Sheet**
   - **KPI Summary Table:** Household Net Worth (USD), MoM Dollar & % Delta, Liquid Cash, Invested (Taxable + Retirement), Real & Manual Assets (virtual `Assets`), Liabilities (credit cards, statement-backed loans, and virtual `Liabilities`).
   - **Asset Mix Breakdown Table:** Bucket, USD Amount, `% of Gross Assets`.
   - **Financial Accounts Table:** Account, Institution, Type, Ownership/Weight, Native Balance, USD Balance, As-Of Date, Status (`Verified` / `Stale >90d` / `Manual`).
   - **Virtual Accounts Table (`Assets` & `Liabilities`):** Account (`Assets` or `Liabilities`), Entry Name, Category, Ownership/Weight, Native Value, USD Value, As-Of Date, Status (`Current` / `Stale >90d`), with subtotals for `Assets` and `Liabilities` (omitted cleanly with a brief note if both virtual accounts have zero entries).
3. **Cross-Brokerage Holdings Rollup**
   - Rollup reconciliation note (USD delta or `"Latest available holdings as of YYYY-MM-DD"` disclosure).
   - **Holdings Table:** Symbol, Name, Asset Class, Total Shares, USD Market Value, `% of Portfolio`, Accounts (or a clean `"No holdings attributed to this selection"` disclosure if empty).
4. **Cash Flow & Category Behavior**
   - **Cash Flow KPI Table:** Operating Inflows, Operating Outflows, Net Cash Flow, Savings Rate, Excluded One-Offs (if any).
   - **Recent Monthly Cash Flow Trend Table:** Up to 6–8 months (`Month`, `Inflows`, `Outflows`, `Net`, `Savings Rate`).
   - **Category Behavior Table (Anomalies First):** Category, Current Month (USD), Typical Rolling Band (`Low – High`), Status, Excluded One-Offs.
   - **Evidence Subsection for Flagged Categories:** For each `Above Band` or `Uncategorized` category, list its contributing transactions (`Date`, `Merchant`, `Account`, `Native Amount`, `USD Amount`, `Source: Override | Rule | AI | Uncategorized`).
5. **Needs Attention, Household Memory & Notes**
   - **Computed Needs Attention Tables** (derived directly from current state):
     - Non-`verified` statements (`statement_id`, account, period, status, delta), if any.
     - Un-overridden AI classifications with `confidence < 0.75` and `Uncategorized` transactions for the target month (`txn_id`, date, merchant, amount, current category, confidence), if any.
   - **Optional AI Monthly Digest & Anomalies:** If a `monthly_review` AI job was imported for the target month, render its de-tokenized calm narrative bullets and any AI-flagged `anomalies[]` here.
   - **FX Snapshot & Active Rules Footer:** Cached FX rates used, active rule count, and any life events in the target month.

---

## 8. Engineering Quality, Type-Safety & Acceptance Gates

Every implementation generated from this specification MUST satisfy the following verifiable quality gates:

### 8.1 Toolchain & Static Analysis
- **Runtime:** Python 3.12+, managed exclusively with **`uv`** (`pyproject.toml` + committed `uv.lock`).
- **Single Authoritative Static Type Checker:** **`mypy` in strict mode** (`strict = true`, `disallow_any_explicit = true`, `warn_unreachable = true`, `strict_equality = true`, plus strict boundary-validation plugin support where applicable).
- **Standard Typing Syntax:** All annotations MUST adhere strictly to standard Python typing PEPs (PEP 484, 585, 604, 695, 735) so other conformant static checkers (`basedpyright`, `pyrefly`, `ty`) remain compatible without syntax changes.
- **Build-Time Type Assertions:** Implementations MUST use `typing.assert_never` for exhaustive closed-domain dispatch and `typing.assert_type` at critical boundary decoding / reconciliation outputs so type-widening regressions fail at check time.
- **Formatting & Linting:** **`ruff format --check`** and **`ruff check`** (including typing, annotation, import-sorting, bugbear, and pytest rules) MUST pass with `0` errors and `0` warnings.
- **Zero Escape Hatches:** Core domain, reconciliation, analytics, redaction, and reporting code MUST contain **0** explicit `Any`, **0** unchecked casts, and **0** inline `# type: ignore` or `# noqa` suppressions. (Any untyped third-party statement-parser library call MUST be isolated inside a minimal boundary adapter that immediately validates parsed output into strict domain types.)

### 8.2 Mandatory Behavioral Test Coverage
An implementation is conformant only when automated tests pass covering at minimum:
1. **End-to-End Workspace Lifecycle & Config Resolution:** `~/.config/caspar.yaml` resolution & precedence (`--data-dir` > `CASPAR_DATA_DIR` > `~/.config/caspar.yaml`), `init` → `ingest` (CSV + OFX/QFX, including zero-match and multi-profile-match failure cases) → `validate` → `export-ai` → `import-ai` → `override` / `rule` / `asset` / `liability` → `report` → `export-csv`, verified against a realistic multi-member, multi-currency synthetic household dataset.
2. **Virtual `Assets` & `Liabilities` + Life-Event Integration:** Proves home/vehicle entries in virtual `Assets` and manual debts in virtual `Liabilities` contribute smoothly to Net Worth with proportional member ownership, stale-valuation `> 90d` flags, and historical preservation when values are updated or zeroed out; and linked life-event cash outflows are excluded from operating cash flow by default and included under `--include-one-offs`.
3. **Exact Decimal, Reconciliation Diagnostics & AI-Assisted Reconciliation:** Penny-level bank/card reconciliation pass & fail (`±\$0.01`), automated deterministic diagnostics (sign inversion, missing/duplicate row, date-boundary cutoff, running-balance localization, missing brokerage cash sweep), `export-ai reconcile` → `import-ai` patch verification (both passing and still-mismatched rollback), statement-authoritative brokerage holding pricing & `qty * price` checks, invalid/missing FX rate rejection, internal transfer pairing, and zero-MAD rolling baseline behavior.
4. **Override Non-Clobbering, Precedence & Few-Shot Examples:** Proves re-running `ingest`, adding/toggling rules, and running `import-ai categorize` NEVER overwrite `config/overrides.yaml`; strict precedence (`Override > Active Rule > AI > Uncategorized`) holds; and `export-ai categorize` includes bounded, redacted post-override `few_shot_examples[]` reflecting effective overrides.
5. **Built-In PII Redaction & Single-Use Map Verification:** Automated leakage tests proving exported bundles contain **zero** configured real member names, account names, institution names, account identifiers/last-4s, virtual asset/liability names, emails, phone numbers, unrecognized account-like numerals, or local redaction maps; Pass 1 vs. Pass 2 tokenization (`ACCT_*`, `ASSET_*`, `LIABILITY_*`, `MEMBER_*`, `EMAIL_01`, `PHONE_01`, `NUM_01`) is consistent; redaction maps are never reused across distinct jobs; and `import-ai` unambiguously resolves tokens and rejects unknown tokens or already-committed `job_id`s atomically.
6. **ACID Atomicity & Duplicate Guards:** Re-ingesting a duplicate SHA-256 statement fails cleanly; importing a malformed or unreconciled AI JSON leaves `ledger/caspar.db` and `config/` completely unchanged; identical legitimate same-day charges within one statement are preserved while overlapping-period duplicates across statements are dropped.
7. **Markdown Report Golden Verification:** Generated single-file Markdown report contains all 5 required sections (including Financial Accounts + Virtual `Assets`/`Liabilities` tables and computed Needs Attention tables), accurate USD + native formatting, anomalies-first ordering, stale-valuation badges, and clean empty-state disclosures.

---

## 9. Potential Future Enhancements (Non-Normative)

The following capabilities are explicitly deferred from v1 and noted for potential future spec revisions:
- **Automatic PDF Page-Chunking:** Splitting long (>8–10 page) PDF statements into indexed chunks during `export-ai extract` to avoid LLM output truncation on very large credit-card statements.
- **Optional Automated LLM API Runner:** A plug-in command that submits the identical `export-ai` bundle to a configured LLM API and pipes the JSON response directly into `import-ai`.
- **Targeted Local PDF Parsers:** Optional per-institution deterministic local PDF extractors emitting the same canonical statement ingestion contract.
