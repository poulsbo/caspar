# Personal Finance Application — Design Document

> [!NOTE]
> **Design Ethos:** Maximize financial clarity with minimal user chore-work and minimal engineering surface area. Run locally for a single household on SQLite, prefer periodic statements over brittle bank-sync integrations, focus on aggregate behavioral insights over per-transaction bookkeeping, and keep the AI layer completely pluggable so it is easy to experiment with different models and providers.

---

## 1. Overview & Goals

This document outlines the architecture and product design for a **local, single-household personal finance application** operated by a single user on behalf of a multi-person household ($n > 1$). It gives a clear, calm, accurate view of:
1. **How much money the household has** (aggregate net worth and balance sheet in a chosen base currency).
2. **How it breaks down** (by asset class, liquidity, individual equity/ETF holdings across brokerages, account, currency, and household member/joint ownership).
3. **How it is flowing in and out** (income, savings/investing, and aggregate spending behavior over time).
4. **What deserves attention** (spending trend deviations, suspicious charges, and new financial patterns to confirm).

### Core Principles
- **Local-first, single-household, single-operator:** Runs locally with a single SQLite database and local file storage. No multi-tenant infrastructure, user auth, or per-member privacy ACLs.
- **Aggregate behavior over transaction micromanagement:** Users should never feel like bookkeepers maintaining a ledger. Individual transactions are stored as verifiable evidence under the hood, not as an inbox to tag.
- **AI-first, model-agnostic, with effortless override:** A pluggable LLM adapter handles statement parsing, categorization, member attribution, and narrative analysis—making it trivial to swap commercial or local models. Any AI inference can be overridden in one click, and overrides are strictly authoritative.
- **Learns transparently over time:** Rather than opaque model fine-tuning, the app maintains a compact, human-readable **Household Memory** of confirmed rules, recurring baselines, and life-event context.
- **Deterministic math, probabilistic semantics:** Code and SQL compute *all* balances, FX conversions, holdings totals, cash flows, and reconciliation checks. The LLM handles unstructured parsing, classification, and qualitative anomaly detection—never arithmetic.
- **Statement-driven, batch-oriented:** Periodic bank, credit card, and brokerage statements (plus occasional one-off records like a home purchase) provide authoritative opening/closing balances and eliminate live bank-aggregator fragility.

### Explicit Non-Goals (Keeping It Simple)
To prevent scope creep and over-engineering, this design explicitly excludes:
- **Live bank aggregation (Plaid / Yodlee / Finicity):** Avoids broken OAuth tokens, pending-vs-posted deduplication bugs, and recurring aggregator fees.
- **Real-time stock/market feeds & tax-lot accounting:** Brokerage statements provide authoritative periodic holdings and valuations; intraday quotes, wash-sale tracking, and realized capital-gains/FX tax accounting are out of scope.
- **Zero-based envelope budgeting or double-entry accounting UI:** Users see behavioral trends and baselines, not strict envelope quotas or debit/credit journal entries.
- **Multi-user auth, permissions, or private accounts:** Single operator for now; all accounts and member slices are visible.
- **Splitwise-style penny-level IOU settlement:** The app understands *who* spending or assets belong to, without acting as a roommate debt-tracking ledger.
- **Microservices, vector databases, or custom ML training:** A single local web app, one SQLite file, and a thin LLM provider adapter are more than sufficient for household-scale data (typically 1,000–5,000 transactions/year).

---

## 2. User Experience & Core Workflows

### 2.1 The Monthly Ritual (Primary Loop)
The app is designed around a lightweight, 5-minute periodic check-in (e.g., once a month when statements close):

1. **Drop in statements:** Drag and drop PDFs, CSVs, or OFX/QFX files from banks, credit cards, and brokerages (or add a one-off event like a home purchase).
2. **Automatic ingest & reconcile:** The system extracts accounts, balances, equity holdings, and transactions, reconciles math against statement totals, resolves FX rates if non-base currency, matches internal transfers, and runs AI categorization + anomaly checks.
3. **Review a short "Needs Confirmation" queue (2–5 cards):** Confirm newly discovered recurring charges, unfamiliar merchants, ambiguous member attributions, or flagged anomalies.
4. **Inspect the Household Picture:** View updated Net Worth, Portfolio Holdings, Cash Flow, and Category Behavior dashboards—filterable by the whole household, shared spending, or an individual member.

### 2.2 Core Screens

| View | Primary Question Answered | Key Visuals & Interactions |
| :--- | :--- | :--- |
| **Overview (Home)** | *Where do we stand right now, and is anything unusual?* | Net Worth KPI (in base currency) + MoM/YoY delta; Liquid vs. Invested vs. Real Assets vs. Debt bar; Monthly Net Cash Flow summary; top 3–5 **Attention & Confirmation Cards**. |
| **Net Worth & Holdings** | *What do we own and owe, how is our portfolio composed, and who owns it?* | Stacked area trend over time; breakdown by liquidity tier, account, currency, and ownership (`All`, `Joint`, or member); **Aggregate Holdings Table** rolling up individual stocks & ETFs (e.g., total `VTI` or `AAPL` across all brokerages, % of portfolio); stale-valuation badges for manual/one-off assets. |
| **Cash Flow & Behavior** | *How is money moving, and how are our habits trending?* | Inflows vs. Outflows waterfall/Sankey (excluding internal transfers and one-off capital events, with a toggle to include one-offs); **Category Behavior Cards** showing current period vs. typical range (e.g., "Groceries: \$1,180 — within typical \$1,050–\$1,250 band") rather than a raw transaction list. |
| **Confirmations & Anomalies** | *What is new, uncertain, or suspicious?* | Focused review cards for: (1) new patterns to learn, (2) low-confidence clusters, and (3) trend deviations or suspicious charges. One-click `[Confirm]`, `[Edit Rule]`, or `[Mark One-Off]`. |
| **Household Memory** | *What has the AI learned about us?* | Plain-English, editable list of learned rules ("`TRADER JOE'S` → Groceries, Shared"), known recurring series, card-to-member mappings, and one-off life events. Zero black-box mystery. |
| **Models & Settings** | *Which AI models, currency, and FX rates are active?* | Configure base reporting currency, inspect/edit cached FX rates, switch LLM providers/models (globally or per pipeline stage), and trigger safe re-runs to compare models on existing statements. |

### 2.3 Evidence Drill-Down (Without Ledger Chore-Work)
Clicking any Category Behavior card or Anomaly expands the underlying transactions as read-only evidence (showing both base-currency and original native-currency amounts when applicable). From there, the user can manually override:
- **Rule-level override (default):** *"Treat all `BRIGHT HORIZONS` charges as Childcare (Shared)."* Updates history and teaches Household Memory.
- **Item-level override (exception):** *"This \$2,400 Apple charge is a one-off laptop for Alex—don't let it skew our normal Shopping baseline."* Marks a single item without altering future rules.

---

## 3. System Architecture

The entire system is a **single local modular monolith** backed by **one SQLite database** (WAL mode) and a local folder for raw statement files. Running locally requires zero auth, zero cloud infrastructure, and makes full backup as simple as copying one data directory.

```mermaid
flowchart TD
    UI["Local Web UI (React + Vite + TypeScript)"]
    API["Local Modular Monolith Backend (Python / FastAPI)"]
    DB[("SQLite DB (Single File, WAL Mode)")]
    Files[("Local Statement Folder")]
    FX["FX Rate Fetcher (Optional Frankfurter/ECB API + Manual Fallback)"]

    subgraph Adapter["Pluggable LLM Provider Adapter (LiteLLM)"]
        Router["Per-Stage Model Router (Parse / Categorize / Anomaly)"]
        Providers["OpenAI | Anthropic | Google Gemini | OpenRouter | Ollama / Local OpenAI-Compat"]
        Router --> Providers
    end

    UI <--> API
    API <--> DB
    API <--> Files

    subgraph Pipeline["Batch Processing Pipeline (In-Process Async Worker)"]
        Parse["1. Statement Parser (CSV/OFX + LLM PDF Extraction)"]
        Reconcile["2. Deterministic Reconciliation, FX Lookup & Transfer Matching"]
        Classify["3. AI Categorizer & Member Attribution (with Household Memory)"]
        Detect["4. Anomaly Engine (Statistical + AI Semantic Review)"]
        Parse --> Reconcile --> Classify --> Detect
    end

    API --> Pipeline
    Parse <--> Adapter
    Reconcile <--> FX
    Classify <--> Adapter
    Detect <--> Adapter
    Pipeline <--> DB
```

### Key Architectural Choices

| Component | Locked-In Choice | Rationale |
| :--- | :--- | :--- |
| **Deployment** | Local single-process / Docker Compose app | Zero cloud ops, zero auth overhead, instant latency, complete local ownership of financial data. |
| **Frontend** | **React + Vite + TypeScript** | Fast local dev loop, clean typed API contract (enabling Phase 0's drop-in mock API client to transition seamlessly to FastAPI), and rich charting/UI ecosystem. |
| **Backend** | **Python 3.12 + FastAPI + Pydantic** | First-class PDF/OFX parsing libraries (`pdfplumber`, `ofxparse`), strict schema validation for LLM outputs, and clean OpenAPI generation. |
| **Database** | **SQLite** (single `.db` file, WAL mode) | Household financial data is tiny (<50 MB over a decade). Zero setup, ACID transactions, trivial file-copy backups. |
| **Background Jobs** | In-process async task queue (DB-backed `jobs` table) | Statements are uploaded in occasional batches of 3–10 files. No Redis, Kafka, or Celery needed. |
| **LLM Provider Layer** | Thin **Pluggable LLM Adapter** backed by **`litellm`** | Supports commercial APIs (OpenAI, Anthropic, Gemini, OpenRouter) and local OpenAI-compatible servers (Ollama, LM Studio) with per-stage model routing and zero vendor lock-in. |
| **Memory / Learning** | Structured SQL table serialized into prompt context | A household's entire memory (rules, members, recurring items, accounts) is typically <5 KB (<2,000 tokens)—fast, cheap, portable across any LLM, and 100% inspectable without a vector DB. |

---

## 4. Data Model

Twelve lightweight SQLite tables cover the entire domain—accounts, statements, balances, individual equity holdings, minimal multi-currency FX rates, transactions, one-off life events, multi-member households, AI learning, and overrides.

```mermaid
erDiagram
    HOUSEHOLD_MEMBER ||--o{ ACCOUNT_OWNERSHIP : owns
    ACCOUNT ||--o{ ACCOUNT_OWNERSHIP : owned_by
    ACCOUNT ||--o{ STATEMENT : has
    ACCOUNT ||--o{ BALANCE_SNAPSHOT : tracks
    ACCOUNT ||--o{ TRANSACTION : contains
    STATEMENT ||--o{ TRANSACTION : extracted_from
    STATEMENT ||--o{ BALANCE_SNAPSHOT : establishes
    BALANCE_SNAPSHOT ||--o{ HOLDING_SNAPSHOT : details
    LIFE_EVENT ||--o{ TRANSACTION : links_to
    LIFE_EVENT ||--o{ ACCOUNT : creates_asset_or_liability
    CATEGORY ||--o{ TRANSACTION : classifies
    MEMORY_RULE ||--o{ CONFIRMATION_ITEM : created_from
    TRANSACTION ||--o{ CONFIRMATION_ITEM : triggers

    HOUSEHOLD_MEMBER {
        text id PK
        text name
        text role "adult | dependent"
    }

    ACCOUNT {
        text id PK
        text name
        text institution
        text type "checking | savings | credit_card | brokerage | retirement | real_asset | loan"
        text subtype "optional card_last4 or asset class"
        text currency "ISO-4217 e.g. USD, EUR, GBP"
        text default_member_id FK "nullable; null implies joint/shared"
    }

    STATEMENT {
        text id PK
        text account_id FK
        text file_path
        text file_hash "SHA-256 for dedup"
        date period_start
        date period_end
        text currency
        numeric opening_balance
        numeric closing_balance
        text reconciliation_status "verified | mismatch | manual"
        text llm_provider "records model used for extraction"
        text llm_model
        timestamp uploaded_at
    }

    BALANCE_SNAPSHOT {
        text id PK
        text account_id FK
        text statement_id FK "nullable for manual/one-off updates"
        date as_of_date
        numeric balance "in account native currency"
        text currency
        text source "statement | manual | life_event"
    }

    HOLDING_SNAPSHOT {
        text id PK
        text balance_snapshot_id FK
        text account_id FK
        date as_of_date
        text symbol "e.g. VTI, AAPL, VXUS, CASH"
        text name "e.g. Vanguard Total Stock Market ETF"
        text asset_class "etf | equity | mutual_fund | bond | cash | other"
        numeric quantity
        numeric unit_price "in holding native currency"
        numeric market_value "in holding native currency"
        text currency
    }

    FX_RATE {
        text from_currency PK
        text to_currency PK
        date rate_date PK
        numeric rate "1 from_currency = rate * to_currency"
        text source "auto | statement | manual"
    }

    TRANSACTION {
        text id PK
        text account_id FK
        text statement_id FK
        date posted_date
        numeric amount "signed native amount: +inflow, -outflow"
        text currency "ISO-4217 native currency"
        numeric settled_base_amount "optional: exact base amount if printed on statement"
        text raw_description
        text normalized_merchant
        text card_member_hint "e.g. authorized user last4 if present"
        text dedup_fingerprint
        text ai_category_id FK
        text override_category_id FK "nullable; wins over AI"
        text ai_member_ids "JSON array of member IDs or ALL"
        text override_member_ids "nullable; wins over AI"
        float ai_confidence
        text ai_model "model that produced current AI classification"
        boolean is_internal_transfer
        text transfer_pair_id FK "nullable"
        text life_event_id FK "nullable; excludes from operating trend"
        boolean is_one_off_exception
    }

    CATEGORY {
        text id PK
        text name "e.g. Groceries, Housing, Income"
        text kind "income | expense | savings_investment | transfer"
        boolean is_system_default
    }

    LIFE_EVENT {
        text id PK
        text title "e.g. Purchase of 123 Oak St"
        date event_date
        text event_type "home_purchase | vehicle | windfall | renovation | other"
        text metadata "JSON: purchase_price, down_payment, closing_costs, notes"
    }

    MEMORY_RULE {
        text id PK
        text rule_type "merchant_map | recurring_series | account_default | member_hint | general_fact"
        text pattern_or_key "e.g. TRADER JOES or card_last4:8812"
        text action "JSON: category_id, member_ids, expected_amount_range, cadence"
        text source "user_confirmed | user_override"
        boolean active
        timestamp updated_at
    }

    CONFIRMATION_ITEM {
        text id PK
        text item_type "new_pattern | low_confidence | trend_anomaly | suspicious_txn | reconciliation_issue"
        text status "pending | confirmed | dismissed | edited"
        text summary_prompt "Plain-English question for the user"
        text proposed_action "JSON"
        text evidence_refs "JSON: transaction_ids or category_period"
        timestamp created_at
    }
```

*(Plus a tiny key-value `APP_CONFIG` table or local `config.yaml` storing `base_currency` and LLM provider/routing settings, and the join table `ACCOUNT_OWNERSHIP(account_id, member_id, share_pct)`.)*

### Notable Schema Design Decisions
- **Immutable AI vs. Override columns:** Storing `ai_category_id` alongside `override_category_id` (and similarly for `member_ids`) ensures re-running AI analysis with a new model or updated rules *never* clobbers a user's manual override. Effective value is always `COALESCE(override_category_id, ai_category_id)`.
- **First-class Individual Equity Holdings (`HOLDING_SNAPSHOT`):** Storing each brokerage position as a simple periodic snapshot row (ticker/symbol, quantity, unit price, market value, asset class) makes cross-brokerage rollups a single `GROUP BY symbol` query—showing total exposure to `VTI`, `AAPL`, bonds, or cash across Vanguard, Fidelity, and retirement accounts without needing live quotes or tax-lot tracking.
- **Native Currency First (`FX_RATE`):** Every monetary value is stored in its native currency so original statement data is never distorted. Conversion to the household's `base_currency` happens deterministically via `FX_RATE` (or `settled_base_amount` when a foreign card charge already lists the settled base amount).
- **Unified Account Table for Real Assets & Loans:** A home (`type = 'real_asset'`) and its mortgage (`type = 'loan'`) live in `ACCOUNT` with periodic `BALANCE_SNAPSHOT` rows. Net worth is a single query summing each active account's latest snapshot converted to `base_currency`.
- **Flat, Opinionated Categories:** Ship with ~14 sensible default categories (Income, Housing, Utilities & Bills, Groceries, Dining, Transport, Health & Fitness, Travel, Shopping, Family & Childcare, Subscriptions, Giving/Gifts, Savings & Investments, Internal Transfer) plus user-editable additions.

---

## 5. Ingestion, Parsing & Reconciliation

### 5.1 Supported Statement Inputs

| Source Type | Formats | Extracted Data |
| :--- | :--- | :--- |
| **Checking / Savings** | PDF, CSV, OFX/QFX | Statement period, currency, opening/closing balance, line-item inflows/outflows, interest/fees. |
| **Credit Cards** | PDF, CSV, OFX/QFX | Statement period, currency, previous/new balance, payments, charges, foreign-transaction settled amounts, and cardholder/authorized-user indicators (when present on PDFs). |
| **Brokerages / 401(k)** | PDF, CSV | As-of date, currency, total account value, **individual holdings (`symbol`, `name`, `asset_class`, `quantity`, `unit_price`, `market_value`)**, cash balance, contributions, dividends/interest, withdrawals, and fees. |
| **One-Off Events** | PDF (e.g., Closing Disclosure, bill of sale) *or* quick natural-language / form entry | Asset creation, linked liability, capital outlay amount, currency, date, ownership split, and linkage to bank wire/transfer transactions. |

### 5.2 Parsing Strategy: Deterministic First, LLM Where Needed
- **CSV / OFX / QFX:** Parsed deterministically with standard libraries; LLM is only used once per unseen CSV header layout to map columns (and the mapping is cached per institution).
- **PDF Statements:** Processed through the configured extraction model via strict JSON schema—supporting either native multimodal PDF/page-image input (for models that support PDF/vision well) or extracted layout text via `pdfplumber` (for text-only/local models).

### 5.3 The Reconciliation Invariants (Preventing AI Hallucinations)
> [!IMPORTANT]
> **Never trust LLM-extracted numbers blindly.** Every statement is mathematically verified before being marked clean—especially important when users experiment with different or smaller LLM models.

1. **Bank & Credit Card Cash-Flow Check:**
   $$\text{Opening Balance} + \sum \text{Transactions} \stackrel{?}{=} \text{Closing Balance}$$
2. **Brokerage Holdings Check:**
   $$\sum \text{Holding Market Values} + \text{Cash Balance} \stackrel{?}{=} \text{Statement Closing Value}$$
   *(Also verifies per-holding `quantity * unit_price ≈ market_value` within rounding tolerance to catch OCR/digit slips.)*

- **Exact match (within 0.01–0.05 rounding tolerance):** Statement marked `verified`.
- **Mismatch:** System automatically retries extraction once with the exact discrepancy highlighted in the prompt (e.g., *"Holdings sum is off by \$420.15 from closing value; check page 3 or cash sweep line"*). If still mismatched, it surfaces a `reconciliation_issue` card showing the delta—and lets the user either fix manually or click **"Retry with another model"**.
- **Deduplication:** Files are hashed (`file_hash`) to block duplicate uploads. Individual transactions get a `dedup_fingerprint` so overlapping CSV date ranges never double-count.

### 5.4 Internal Transfer Matching
Moving \$3,000 from Checking to pay a Credit Card, or transferring \$2,000 to a Brokerage account, is **neither income nor spending**.
1. After ingestion, a deterministic pass searches for opposing-sign transactions across accounts within a ±5 business day window with matching amounts (comparing in base currency with a small ~2% tolerance for cross-currency transfers, e.g., Wise/wire transfers).
2. Matched pairs are flagged `is_internal_transfer = true` and linked via `transfer_pair_id`.
3. Unmatched likely transfers (e.g., when the receiving statement hasn't been uploaded yet) are tentatively flagged by the AI based on description and confirmed once the counterpart statement arrives.

### 5.5 Handling One-Off Data (e.g., Home Purchase)
When the user uploads a Closing Disclosure or enters *"We bought our house on Oct 15 for \$650,000 with \$130,000 down and a \$520,000 mortgage (50/50 joint)"*:
1. Creates a `LIFE_EVENT` record (`Home Purchase`).
2. Creates/updates two `ACCOUNT` entries:
   - `Primary Residence` (`real_asset`, initial `BALANCE_SNAPSHOT` = +\$650,000, joint ownership).
   - `Home Mortgage` (`loan`, initial `BALANCE_SNAPSHOT` = -\$520,000, joint ownership).
3. Links the corresponding \$130,000 wire/check transaction in Checking to `life_event_id`.
4. **Effect on Views:**
   - **Net Worth** stays accurate and smooth (cash drops by \$130k, home equity increases by \$130k; closing costs show cleanly as a net-worth adjustment).
   - **Operating Cash Flow** excludes `life_event_id` transactions by default so monthly spending baselines aren't distorted, while a toggle ("Include One-Off Events") lets the user inspect total cash movement.

### 5.6 Multi-Currency Support (Simplest Possible Design)
Multi-currency support is intentionally kept minimal—accurate for household reporting without turning into an accounting engine:
1. **Single Reporting Currency:** Household selects one `base_currency` (e.g., `USD`).
2. **Native Storage:** Every `ACCOUNT`, `BALANCE_SNAPSHOT`, `HOLDING_SNAPSHOT`, and `TRANSACTION` stores its native `currency` and native amount untouched.
3. **Lightweight FX Lookup (`FX_RATE`):**
   - When a non-base-currency statement is ingested, the app looks up the statement end date (or month-end) rate in `FX_RATE`.
   - If missing, it optionally fetches the historical rate from a free, no-key public endpoint (e.g., Frankfurter / ECB rates) and caches it in `FX_RATE`—or accepts a manual rate right in the UI if offline or for exotic currencies.
   - If a credit card statement already prints the settled base-currency amount for a foreign purchase, that exact value is stored in `settled_base_amount` and used directly.
4. **Deterministic Rollup:** All aggregate charts (Net Worth, Holdings, Cash Flow, Category Behavior) multiply native amounts by the nearest `FX_RATE` on or before `as_of_date`/`posted_date`. Individual account views can toggle between Base Currency and Native Currency.

---

## 6. AI Categorization, Learning & Model Flexibility

### 6.1 How the App "Learns" Over Time (Without ML Infrastructure)
Instead of fine-tuning weights or running an embedding pipeline, **learning is implemented as an explicit, structured `MEMORY_RULE` store** compiled into a compact system prompt context on every categorization run. Because memory is plain structured JSON rather than model-specific weights, **everything the app learns transfers seamlessly when the user switches LLM providers or models.**

Example compiled Household Memory block passed to the LLM (~500–1,500 tokens):
```json
{
  "base_currency": "USD",
  "household_members": [
    {"id": "m1", "name": "Alex", "role": "adult"},
    {"id": "m2", "name": "Jordan", "role": "adult"},
    {"id": "m3", "name": "Maya", "role": "dependent"}
  ],
  "accounts": [
    {"id": "a1", "name": "Joint Checking", "currency": "USD", "default_attribution": "ALL"},
    {"id": "a2", "name": "Sapphire Reserve", "currency": "USD", "card_hints": {"4421": "m1", "8812": "m2"}}
  ],
  "confirmed_rules": [
    {"match": "TRADER JOE'S", "category": "Groceries", "members": "ALL"},
    {"match": "BRIGHT HORIZONS", "category": "Family & Childcare", "members": ["m3"], "recurring": {"cadence": "monthly", "band": [1800, 1900]}},
    {"match": "BLUE BOTTLE", "category": "Dining", "members": "card_default"}
  ],
  "active_life_events": [
    {"title": "Kitchen Remodel", "dates": "2026-06 to 2026-09", "note": "Home Depot / contractor spend > $500 may belong to this event"}
  ]
}
```

### 6.2 Two-Stage Categorization Flow
1. **Stage 1 — Deterministic Rule Fast-Path:** Transactions matching an exact `user_confirmed` or `user_override` rule (e.g., known normalized merchant + card) are categorized immediately with confidence `1.0`—zero LLM tokens spent.
2. **Stage 2 — Batched LLM Categorization:** Remaining novel or ambiguous transactions are batched (e.g., 50–100 per call) along with the compiled Household Memory. The LLM returns structured JSON per transaction: `normalized_merchant`, `category_id`, `member_ids`, `confidence` (`0.0`–`1.0`), and an optional `pattern_proposal` when a new recurring series or cluster warrants a one-time confirmation.

### 6.3 Confirmation Loop (Low-Friction Human-in-the-Loop)
Confirmations are generated **only when learning will pay dividends** or uncertainty materially affects aggregates:

| Trigger | Example Confirmation Card | User Action → Learning Outcome |
| :--- | :--- | :--- |
| **New Recurring Pattern** | *"New recurring charge detected: `EQUINOX` (\$185/mo on Jordan's card). Categorize as **Health & Fitness (Jordan)**?"* | `[Confirm]` saves a `recurring_series` + `merchant_map` rule; future months are auto-classified silently. |
| **Material Ambiguous Cluster** | *"4 charges totaling \$640 at `COSTCO` on the Joint card. Count as **Groceries (Shared)**?"* | `[Confirm]` or `[Change]` teaches the rule once for the whole cluster. |
| **Possible One-Off / Life Event** | *"Unusually large charge: \$3,200 at `DELTA AIR LINES`. Include in **Travel**, or mark as a **One-Off** excluded from monthly baseline?"* | Prevents baseline distortion while keeping total outflow accurate. |
| **Ambiguous Member Split** | *"New card ending `9034` appeared on Joint Amex statement. Who uses this card?"* | Maps future card-hinted spend automatically. |

Small, low-impact, high-confidence items (e.g., a \$9.50 coffee shop charge) are classified silently and rolled into aggregate category totals—no confirmation prompt needed.

### 6.4 Pluggable LLM Layer & Model Experimentation
Because users will naturally want to test different providers (cost vs. PDF accuracy vs. local privacy), the AI layer is designed for maximum flexibility with minimal code:

- **Unified Adapter Interface:** A single thin Python interface (`extract_statement`, `categorize_batch`, `review_anomalies`, `summarize_period`) backed by `litellm`, supporting:
  - **Commercial APIs:** Anthropic (Claude), Google (Gemini), OpenAI, OpenRouter (unlocks dozens of models with one key).
  - **Local / Self-Hosted:** Any OpenAI-compatible endpoint (Ollama, LM Studio, vLLM) via custom `base_url`.
- **Optional Per-Stage Routing:** Users can set one default model or assign different models per stage in `config.yaml` / Settings UI:
  ```yaml
  llm:
    default: { provider: "gemini", model: "gemini-2.5-flash" }
    stages:
      pdf_extraction: { provider: "anthropic", model: "claude-sonnet-4-5" }
      categorization: { provider: "openai", model: "gpt-4o-mini" }
      anomaly_review: { provider: "ollama", model: "qwen2.5:14b", base_url: "http://localhost:11434/v1" }
  ```
- **Model-Agnostic Structured Outputs:** Every prompt enforces a standard JSON Schema validated locally with **Pydantic**, with a single automatic repair retry on malformed JSON—so even weaker or local models fail gracefully instead of crashing ingestion.
- **Safe Re-Run & Provenance:** Every `STATEMENT` and `TRANSACTION` records which model produced its extraction/classification. A **"Re-run with current model"** button lets the user test a different model on past statements while guaranteeing all `override_*` fields and `MEMORY_RULE` entries remain untouched.

---

## 7. Anomaly Detection Engine

Anomaly detection combines **transparent statistical checks** (deterministic) with **semantic inspection** (AI), producing calm, high-signal alerts rather than noisy false positives.

### Tier 1: Deterministic Trend & Baseline Deviations (SQL / Code)
Computed automatically in `base_currency` after each statement period closes (using a rolling 6-to-12-month history, excluding one-off events):
- **Category Spend Drift:** Compare current month's category total against the rolling **median** and **MAD (Median Absolute Deviation)**. Flag if:
  $$\text{Current} > \text{Median} + \max(2.5 \times \text{MAD},\; 25\% \text{ of Median}) \quad \text{AND} \quad \Delta > \$100$$
- **Recurring Bill Creep / Missing Series:** Compare confirmed `recurring_series` against expected amount band and cadence (e.g., *"Internet bill rose from \$79.99 to \$104.99"* or *"Expected paycheck from Acme Corp did not appear in October"*).
- **Cash-Flow / Savings Rate Dip:** Flag if monthly net savings rate drops materially below the 6-month baseline.
- **Hidden Fees & Interest:** Deterministic check for credit card interest charges, late fees, overdraft fees, or unexpected brokerage advisory fees.

### Tier 2: AI Semantic & Suspicious Transaction Review
Once per ingested statement batch, pass a compact summary of (a) novel merchants, (b) top 15 largest transactions, (c) duplicate-amount pairs, and (d) statistical outliers to the configured anomaly-review model with Household Memory to check for:
- **Likely duplicate charges:** Same merchant and amount within 48 hours.
- **Suspicious / out-of-character charges:** Unfamiliar merchant categories, sudden high-dollar retail charges inconsistent with household patterns, or unexpected foreign-transaction fees.
- **Plain-English Narrative Synthesis:** Instead of raw alerts like `Z-SCORE 3.1`, the UI shows: *"Utilities (\$342) were 44% higher than your typical \$215–\$255 range, driven by an elevated Electric bill (\$248 vs. \$135 last month)."*

Users can respond to any anomaly with `[Looks Expected]` (optionally updating the baseline/memory), `[Mark One-Off]`, or `[Flag to Investigate]` (pins until resolved).

---

## 8. Multi-Member Household Model ($n > 1$)

Because this is a **single-operator local app**, there are no login accounts, role permissions, or hidden/private account rules. Instead, household members are a clean analytical dimension separating **Account Ownership** from **Spending Attribution**:

1. **Account Ownership (Balance Sheet & Holdings):**
   - Each account is linked via `ACCOUNT_OWNERSHIP` to one member (e.g., Alex's 401(k)), multiple members with shares (e.g., Joint Checking 50/50, Home 50/50), or designated `Joint`.
   - Allows viewing Total Household Net Worth & Portfolio Holdings *or* slicing Joint vs. Individual accounts.
2. **Spending Attribution (Cash Flow & Category Behavior):**
   - Every outflow is attributed to **`Household (Shared)`**, a **single member** (including dependents, e.g., Maya's daycare or sports), or a **member subset** (e.g., `[Alex, Jordan]`).
   - **Default Resolution Precedence:**
     1. Manual Override on the transaction.
     2. Learned Merchant/Pattern Rule (e.g., `TRADER JOE'S` → Shared, regardless of which card was swiped).
     3. Cardholder / Authorized User hint on statement (many credit card PDFs group charges by card number).
     4. Account default owner (e.g., Jordan's personal checking → Jordan).
     5. AI inference from merchant context (with confirmation if ambiguous and material).
3. **Behavioral Slicing:**
   - On Cash Flow and Category Behavior views, a clean pill selector toggles between **`Everyone`**, **`Shared`**, **`Alex`**, **`Jordan`**, **`Maya`**.
   - Example insight: *"Household Dining was \$920 this month (\$540 Shared, \$210 Alex, \$170 Jordan)."*

---

## 9. Security, Privacy & Local Operations

Running locally for a single household simplifies security dramatically while keeping financial data under the user's control:

- **Local-Only Execution:** Binds to `127.0.0.1` by default (run via a single `docker compose up` or local dev script). No exposed network services, no cloud database, no third-party data storage.
- **Simple Backups & Portability:** All state lives in one directory (`finance.db`, `config.yaml`, and `statements/`). One-click JSON/CSV export of the database and Household Memory avoids any lock-in.
- **PII Scrubbing Before External LLM Calls:**
  - Deterministically mask full account numbers (preserving only the last 4 digits), SSNs, routing numbers, and street addresses in extracted text/CSVs before sending to commercial APIs.
  - Because the LLM layer is pluggable, users can opt for commercial zero-retention APIs (for top PDF parsing accuracy) or route sensitive steps to a local Ollama/LM Studio model at any time.
- **API Keys Stay Local:** Commercial provider API keys are loaded from local environment variables or `.env` (never stored in the SQLite DB or committed to git).

---

## 10. Phased Delivery Plan

Deliver in four focused increments, starting with a working interactive UI mock-up so workflows and visual clarity can be validated before investing in backend parsing and live LLM integration:

```mermaid
flowchart LR
    M0["Phase 0: Functional UI Mock-Up (Week 1)"]
    M1["Phase 1: Core Statement Loop MVP (Weeks 2-4)"]
    M2["Phase 2: Learning, Household & One-Offs (Weeks 5-7)"]
    M3["Phase 3: Holdings, FX & Anomalies (Weeks 8-9)"]

    M0 --> M1 --> M2 --> M3
```

### Phase 0: Functional UI Mock-Up (Interactive Prototype)
Stand up the real **React + Vite + TypeScript** frontend backed by an in-memory `MockApiClient` that mirrors the planned FastAPI contract (so UI components carry straight into Phase 1 rather than being throwaway code).
- **Rich Dummy Household Dataset:** Pre-populated with a realistic 3-member household (e.g., Alex, Jordan, Maya) across 8 months of history: checking & savings (including one non-USD account, e.g., EUR), a joint credit card with per-member card numbers, two brokerages holding individual ETFs/stocks (`VTI`, `VXUS`, `AAPL`, `MSFT`, cash), and a Home Purchase life event (house asset + mortgage).
- **Functional Dummy Interactions (Stateful in Browser):**
  - **Simulated statement upload:** Dropping any file (or clicking "Simulate New Monthly Statement") runs a brief staged progress animation (Parse → Reconcile → Categorize → Anomaly Check) and injects new transactions, updated balances, and fresh confirmation/anomaly cards.
  - **Working Confirmation & Anomaly Queue:** Clicking `[Confirm]`, `[Edit Rule]`, `[Mark One-Off]`, or `[Looks Expected]` mutates live state—adding rules to **Household Memory**, resolving queue cards, and recalculating category baselines and cash flow.
  - **Evidence Drill-Down & Manual Overrides:** Clicking any Category Behavior card expands its underlying transactions and allows rule-level or item-level overrides with immediate dashboard updates.
  - **Household & View Slicing:** Live toggles for member filters (`Everyone`, `Shared`, `Alex`, `Jordan`, `Maya`), "Include One-Off Events" in Cash Flow, Base vs. Native currency display, and cross-brokerage equity holdings rollup.
  - **One-Off Event Entry & Model Settings:** Working form to add a mock one-off asset/event and a functional **Models & Settings** screen to configure base currency, FX rates, and per-stage LLM routing.

### Phase 1: Core Statement Loop & Pluggable AI (MVP)
- Python/FastAPI backend + SQLite schema + `litellm` provider adapter (supporting OpenAI, Anthropic, Gemini, OpenRouter, and Ollama/OpenAI-compat).
- Swap the frontend from `MockApiClient` to the live FastAPI API for household setup, account management, and dashboards.
- Real PDF/CSV/OFX ingestion for checking & credit cards with mathematical reconciliation checks and automatic internal transfer matching.
- Persisted AI categorization and one-click manual overrides.

### Phase 2: Learning, Multi-Member Attribution & One-Offs
- `MEMORY_RULE` persistence, prompt compiler, and live post-upload Confirmation Queue.
- Authorized-user card detection and persisted per-member / shared attribution filters.
- Live Category Behavior ranges (current period vs. rolling median/MAD band).
- Real One-Off Life Event ingestion (Closing Disclosure PDF or form) with asset/liability creation and operating cash-flow exclusion.

### Phase 3: Brokerage Holdings, Multi-Currency & Anomalies
- Live brokerage PDF/CSV parsing into `HOLDING_SNAPSHOT` (stocks, ETFs, funds, cash) with holdings reconciliation and cross-brokerage ticker rollup.
- Automated `FX_RATE` lookup (Frankfurter/ECB API + manual override) for multi-currency accounts and statements.
- Tier 1 statistical trend drift + Tier 2 AI suspicious/duplicate transaction review and monthly narrative digest.
- Safe "Re-run with another model" workflow for testing and comparing LLM providers on historical statements.

---

## 11. Locked-In Decisions & Next Step

| Decision Area | Locked-In Choice |
| :--- | :--- |
| **Tech Stack** | **Python 3.12 (FastAPI + Pydantic + `pdfplumber` + `ofxparse` + `litellm`)** backend + **React + Vite + TypeScript** frontend. |
| **Deployment** | Local, single-household (SQLite + local file folder). |
| **LLM Providers** | Commercial APIs supported via a pluggable `litellm` adapter with per-stage routing and local OpenAI-compatible fallback (Ollama/LM Studio) for easy experimentation. |
| **Multi-Currency** | Minimal native-currency storage + cached `FX_RATE` conversion into a single household base currency (no FX tax-lot accounting). |
| **Brokerage Holdings** | Periodic `HOLDING_SNAPSHOT` extraction tracking individual stocks, ETFs, funds, and cash across brokerages (no live market feeds). |
| **Users & Privacy** | Single operator, no login/ACLs or private-account hiding; multi-member ($n > 1$) modeling is purely for ownership & spending attribution. |
| **Initial Milestone** | **Phase 0:** Stand up the functional React/Vite UI populated with realistic dummy household data and stateful interactions to validate UX before wiring up the backend. |

**Next Step:** Ready to begin **Phase 0**—scaffolding the React + Vite + TypeScript mock-up application with the realistic multi-member dummy dataset and interactive workflows.

