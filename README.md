# Caspar

**Caspar** is a **local-first, single-household, single-operator** personal finance application built for multi-person households ($n > 1$). It is designed for calm financial clarity without transaction-level bookkeeping chores:

- **Periodic statements over brittle bank sync:** Upload monthly bank, credit card, and brokerage statements (PDF, CSV, OFX/QFX) and mathematically verify balances and holdings.
- **Deterministic math, probabilistic semantics:** LLMs extract, normalize, and classify transactions and surface anomalies, while all totals, FX conversions, ownership splits, and rolling median ± MAD bands are computed deterministically in code.
- **Transparent Household Memory:** Everything Caspar learns is stored as plain-English rules you can inspect, pause, edit, or export across LLM providers.
- **Authoritative one-click overrides:** Manual category, member, and one-off overrides are always preserved across future re-runs.
- **Pluggable, model-agnostic LLM routing:** Route each stage independently across commercial APIs or local OpenAI-compatible models (e.g., Ollama / LM Studio).

See [`docs/design.md`](docs/design.md) for the full product and technical architecture specification.

---

## Current Status — Phase 0 (Interactive UI Mock-Up)

Phase 0 delivers a live, interactive front-end Single Page Application (`frontend/`) built with **React 19 + Vite 8 + TypeScript 7 + Vanilla CSS**, backed by a stateful in-memory `MockApiClient` (`frontend/src/api/mockApiClient.ts`) implementing the `FinanceApiClient` contract (`frontend/src/api/client.ts`).

The mock-up comes pre-populated with a realistic household fixture:

- **8 months of history:** `Apr 2026` – `Nov 2026`
- **3 household members:** `Alex`, `Jordan`, and `Maya` (with joint and individual account ownership and card-holder attribution)
- **Multi-currency accounts & cached FX rates:** USD + EUR accounts with live reporting currency switching (`USD`, `EUR`, `GBP`, `CAD`)
- **Multi-brokerage holdings:** Individual ETF/stock positions (`VTI`, `VXUS`, `AAPL`, `BND`, `VMFXX`, etc.) rolled up across accounts
- **One-Off Life Event baseline isolation:** A June 2026 Home Purchase (`123 Oak St`) demonstrating equity transitions and operating cash-flow isolation
- **14 default categories, 8 Household Memory rules, 5 pending confirmations/anomalies, and 3 simulated ingestible statements**

> **No backend, database, or LLM API keys are required to run Phase 0.** All interactions mutate state live in browser memory and reset cleanly on page reload.

---

## Prerequisites

- **Required (Phase 0 Mock-Up):** **Node.js >= 20** and **npm**
- **Optional (Opaque-Box E2E Suite & Python Static Checks):** **Python 3.12+**, `pytest`, `playwright` (with Chromium installed), `mypy`, and `ruff` (declared in [`pyproject.toml`](pyproject.toml))

---

## Quick Start — Running the Interactive Mock-Up

Install dependencies and start the local Vite development server:

```bash
cd frontend
npm install
npm run dev
```

Open the local URL printed by Vite in your browser (default: **`http://localhost:5173`**).

To expose the dev server for LAN, container, or remote preview:

```bash
cd frontend
npm run dev -- --host
```

---

## Build, Preview, Lint & Test Commands

Run frontend build, preview, static analysis, and unit tests from `frontend/`:

```bash
cd frontend
npm run typecheck # Run strict TypeScript project-reference check (tsc -b)
npm run build     # Type-check (tsc -b) and build production bundle (vite build -> frontend/dist/)
npm run preview   # Serve the production build locally (default: http://localhost:4173)
npm run lint      # Run Oxlint static analysis (zero warnings / zero errors)
npm test          # Run Vitest unit tests (deterministic analytics + MockApiClient invariants)
```

Run the independent opaque-box Playwright end-to-end test suite (58 tests across Tiers 1–5) from the repository root:

```bash
pytest e2e/           # Launches a live Vite server and runs all 58 Playwright Chromium E2E tests (Tiers 1–5)
pytest -m tier5 e2e/  # Optional: run a single tier (tier1, tier2, tier3, tier4, or tier5)
```

---

## Type Safety & Static Checking

Caspar enforces strict build-time static type checking across both Python and TypeScript so type regressions, silent `Any` leaks, and unhandled union cases fail before runtime.

### Python (2026 Typing Standards & Build-Time Type Assertions)

All Python code in the repository (`e2e/**/*.py`, and the planned Phase 1–3 `backend/`) follows 2026 Python 3.12+ typing best practices configured centrally in [`pyproject.toml`](pyproject.toml):

- **Modern Python 3.12+ annotations:** PEP 585 built-in generics (`list[T]`, `dict[K, V]`) and `collections.abc` (`Iterator`, `Mapping`), PEP 604 `X | Y` unions, PEP 695 `type` aliases (`CurrencyCode`, `TabId`, `MemberFilterLabel`, `ServerMode`), and PEP 735 `[dependency-groups]` in `pyproject.toml`.
- **Precision types with zero escape hatches:** Structural `Protocol` interfaces (`DevServerFactory`), `TypedDict` schemas with PEP 655 `NotRequired` fields (`BrowserHealth`, `ViewportMetrics`, `CompiledPromptPayload`) paired with runtime-validating boundary parsers (`parse_compiled_prompt_json`, `eval_bool`, `get_viewport_metrics`, `eval_str_list`), `Final` constants, `Literal` domains, and `if TYPE_CHECKING:` blocks (Ruff `TC`), with **zero `Any`** (`disallow_any_explicit = true`, Ruff `ANN401`) and **zero `# type: ignore`** suppressions.
- **Build-time type assertions:** Uses `typing.assert_type(...)` to statically verify inferred and narrowed types at check time (for example, Playwright event attributes in `attach_health_listeners`, `CompiledPromptPayload` from `parse_compiled_prompt_json`, `BrowserHealth` in `conftest.py`, and `dev_url: str` from `DevServerFactory`, catching silent `Any` or type-widening regressions immediately) and `typing.assert_never(...)` to enforce static exhaustiveness on `Literal` unions (`ServerMode` in `managed_vite_server`, `CurrencyCode` in `currency_symbol`, and `TabId` in `tab_title`). Both are verified at build time by `mypy` strict mode (`strict = true`, `disallow_any_explicit = true`, `warn_unreachable = true`, `strict_equality_for_none = true`, plus `ignore-without-code`, `redundant-expr`, `truthy-bool`, `possibly-undefined`, `explicit-override`, `mutable-override`, and `unused-awaitable`) alongside `ruff` typing and pytest lint rules (`ANN`, `FA`, `TC`, `UP`, `PYI`, `PT`, `I`, `B`, `SIM`, `RUF`).
- **2026 checker ecosystem rationale:** Among 2026 Python static checkers (`mypy 2.x`, `basedpyright`, `pyrefly 1.x`, and Astral's beta `ty`), Caspar adopts **`mypy` (strict) + `ruff`** as its authoritative build-time gate for its mature FastAPI/Pydantic/SQLite plugin ecosystem (matching Phases 1–3) and zero-config portability, while keeping annotations clean for dual-checker workflows (`basedpyright` / `pyrefly`).

Run Python build-time static type checking and lint from the repository root:

```bash
# Standard single-virtualenv / uv / CI environment
mypy              # Strict build-time static type check + assert_type / assert_never verification
ruff check e2e/   # Typing, annotation, import & pytest style checks
```

If `pytest` and `playwright` live in separate environments (for example, `pytest` in a `pipx` venv and `playwright` in `pyenv`), bridge the `pytest` site-packages path via `MYPYPATH` without hardcoding machine paths in `pyproject.toml`:

```bash
MYPYPATH=/opt/pipx/venvs/pytest/lib/python3.12/site-packages \
  mypy --python-executable="$(which python3)"
ruff check e2e/
```

### Frontend TypeScript Audit (100% Strict TypeScript 7)

The frontend is already **100% strict TypeScript 7** — no JavaScript-to-TypeScript migration is required:

- **23 `.ts`/`.tsx` files** (`22` under `frontend/src/` plus `frontend/vite.config.ts`) and **0** `.js`/`.jsx`/`.mjs`/`.cjs` files anywhere in the repository (outside `node_modules/` and `dist/`).
- **0** `@ts-ignore`, `@ts-expect-error`, `@ts-nocheck`, `: any`, `as any`, or `<any>` escape hatches.
- Explicit `"strict": true` in both `frontend/tsconfig.app.json` and `frontend/tsconfig.node.json` (self-documenting alongside TypeScript 7's default strict mode), paired with `noUnusedLocals`, `noUnusedParameters`, `erasableSyntaxOnly`, `noFallthroughCasesInSwitch`, and `verbatimModuleSyntax`.

Run frontend build-time type checking from `frontend/`:

```bash
cd frontend
npm run typecheck # Runs tsc -b across tsconfig.app.json and tsconfig.node.json (incremental info only in node_modules/.tmp/)
npm run build     # Runs tsc -b && vite build
```

---

## Interactive Phase 0 Mock-Up Walkthrough

### The 6 Views

1. **`Overview`** — Top KPI strip (Household Net Worth with MoM signed delta, Liquid Cash & Invested, Active Month Cash Flow & savings rate, Needs Attention count), 4-segment Asset Mix bar + hover-scrub Net Worth Trajectory chart, reactive Calm AI Monthly Digest, and inline top Confirmations & Anomalies cards.
2. **`Net Worth & Holdings`** — Member ownership filter bar (`Everyone`, `Shared`, `Alex`, `Jordan`, `Maya`) slicing balances proportionally by ownership share, `Show native currency` switch, `+ Add One-Off Asset / Event`, Net Worth Trajectory chart showing the smooth June 2026 home-purchase equity transition, Cross-Brokerage Equity & ETF Holdings rollup (`GROUP BY symbol`), and Accounts & Balance Sheet table.
3. **`Cash Flow & Behavior`** — Member attribution filter bar, `Include One-Off Events (e.g. Home Down Payment)` switch, month selector + clickable 8-month Monthly Cash Flow bar chart (excluding internal credit card payments and transfers), 4 cash-flow KPIs, and anomalies-first Category Behavior cards comparing current spend against rolling median ± MAD bands. Click any category card to open the Category Evidence drawer.
4. **`Confirmations & Anomalies`** — `Pending Review` and `Resolved` queue views with supporting statement evidence rows, inline category/member editor, and one-click actions (`Confirm & Save to Memory`, `Edit Category / Member`, `One-Off Only`, `Mark as One-Off (Exclude from Baseline)`, `Looks Expected`, `Flag to Investigate / Dispute`).
5. **`Household Memory`** — Plain-English `MEMORY_RULE` table (pause/activate or delete rules), Quick Add Rule form, collapsible `Inspect Compiled Prompt JSON` preview (excluding paused rules and portable across LLM providers), and recorded `One-Off Life Events`.
6. **`Models & Settings`** — Pluggable LLM Adapter (LiteLLM Per-Stage Routing) for `1. PDF Statement Extraction`, `2. Categorization & Attribution`, and `3. Semantic Anomaly & Digest` (Anthropic, Google Gemini, OpenAI, OpenRouter, Ollama / Local OpenAI-Compat with Local Base URL), `Save Routing`, override-safe `Re-Run Nov Batch with Current Model`, `Household Reporting Currency` switcher (`USD`, `EUR`, `GBP`, `CAD`), editable `Cached FX Rates (vs. USD Pivot)`, and `Recent Statements & Reconciliation Log`.

### Key Demo Workflows to Try

1. **Upload a simulated statement:** Click **`Ingest Statement`** in the top bar → drop a PDF/CSV/OFX file or choose one of the 3 sample statements (`Chase Sapphire Reserve — Late Nov / Holiday PDF`, `Wise Euro Reserve — Multi-Currency CSV`, `Vanguard Taxable Brokerage — Holdings PDF`) → click **`Run Simulated Ingest`** to watch the 4-stage pipeline verify and commit balances, holdings, transactions, and a new confirmation item. Re-ingesting the same sample triggers the duplicate-upload guard.
2. **Confirm a queue item into Household Memory:** Open **`Confirmations & Anomalies`** → click **`Confirm & Save to Memory`** (or **`Edit Category / Member`**) → switch to **`Household Memory`** and click **`Inspect Compiled Prompt JSON`** to verify the newly learned rule is compiled into prompt context.
3. **Drill into Category Evidence (rule vs. item override):** Open **`Cash Flow & Behavior`** → click any Category Behavior card (for example, `Shopping` or `Utilities & Bills`) → click **`Override`** on a transaction to either **`Save Rule for All "<Merchant>"`** (updates matching transactions and adds a Household Memory rule) or **`Override This Item Only`** (applies a single-item category/member/one-off exception without altering future rules).
4. **Record a one-off life event & inspect baseline isolation:** Click **`+ One-Off Event`** in the top bar → submit the form (e.g., `Purchase of Family EV (Rivian R1S)`) to create linked asset/loan balance snapshots and a Household Memory fact. On **`Cash Flow & Behavior`**, click **`Jun`** and toggle **`Include One-Off Events (e.g. Home Down Payment)`** to compare operating cash flow with and without the `$130,000` home down payment.
5. **Slice by household member:** Switch between `Everyone`, `Shared`, `Alex`, `Jordan`, and `Maya` on **`Net Worth & Holdings`** and **`Cash Flow & Behavior`** to see proportional account ownership and member-attributed spending update live.
6. **Switch base currency & edit cached FX rates:** Open **`Models & Settings`** → switch **`Household Reporting Currency`** (`USD` / `EUR` / `GBP` / `CAD`) or edit a cached FX rate and click **`Update`** → observe deterministic recalculation across all views while native statement amounts stay unchanged.
7. **Swap LLM routing & run an override-safe batch re-run:** Open **`Models & Settings`** → change any stage provider/model (including `Ollama / Local OpenAI-Compat`), click **`Save Routing`**, and click **`Re-Run Nov Batch with Current Model`** to reclassify AI-tagged November transactions while preserving all manual overrides and deterministic memory rules.

---

## Repository Layout

```text
caspar/
├── README.md           # Project overview, Phase 0 quick start, commands & walkthrough
├── pyproject.toml      # PEP 735 dev dependency group + strict mypy, ruff & pytest config
├── docs/
│   └── design.md       # Authoritative architecture & design specification (Phases 0–3)
├── frontend/           # Phase 0 React 19 + Vite 8 + TypeScript 7 + Vanilla CSS SPA
│   ├── src/
│   │   ├── api/        # FinanceApiClient interface, stateful MockApiClient & unit tests
│   │   ├── lib/        # Pure deterministic analytics, FX, focus trap & unit tests
│   │   ├── data/       # 8-month, 3-member household seed fixture & simulated statements
│   │   ├── state/      # Thin React context coordinator wired to FinanceApiClient
│   │   ├── pages/      # 6 domain screens (Overview, Net Worth, Cash Flow, Queue, Memory, Settings)
│   │   └── components/ # Inline SVG charts, evidence drawer, filter bar, modals
│   └── package.json    # dev, typecheck, build, preview, lint, test scripts
├── e2e/                # Strictly typed opaque-box pytest + Playwright Chromium E2E suite
└── backend/            # (Planned, Phase 1+) Python 3.12 + FastAPI + SQLite modular monolith
```

---

## Planned Roadmap (Phases 1–3)

Phase 0 validates the full UI/UX and data contracts in browser memory. Follow-on backend milestones are specified in detail in [`docs/design.md`](docs/design.md):

- **Phase 1 — Core Statement Loop & Pluggable AI (MVP):** Build `backend/` with **Python 3.12 + FastAPI + Pydantic + SQLite (WAL mode)**, **`pdfplumber`** / **`ofxparse`** statement parsing, and a **`litellm`** adapter supporting Anthropic, Gemini, OpenAI, OpenRouter, and local Ollama/OpenAI-compatible endpoints; swap `MockApiClient` for an HTTP `FinanceApiClient` with real reconciliation checks, internal transfer pairing, and persisted overrides.
- **Phase 2 — Learning, Multi-Member Attribution & One-Offs:** Persist `MEMORY_RULE` records and prompt compilation, power the live post-upload Confirmation Queue, map authorized-user card hints to household members, compute rolling median ± MAD category ranges from real history, and support real One-Off Life Event ingestion (including Closing Disclosure PDFs).
- **Phase 3 — Brokerage Holdings, Multi-Currency & Anomalies:** Parse brokerage statements into `HOLDING_SNAPSHOT` with holdings-to-balance reconciliation and cross-brokerage ticker rollups, automate cached `FX_RATE` lookup (Frankfurter/ECB API with manual fallback), run Tier 1 statistical + Tier 2 semantic anomaly review and monthly digests, and support safe cross-model historical re-runs.
