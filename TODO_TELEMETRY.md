# TODO: Operational Instrumentation & Telemetry for Caspar

> **Status:** Non-normative design exploration and planning backlog.  
> **Workflow & Privacy Reminder:** Per [`AGENTS.md`](AGENTS.md), no behavioral change is active until specified in [`SPEC.md`](SPEC.md) first and propagated to `src/`, `tests/`, and [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md). Any persisted telemetry or shareable diagnostics MUST conform to the PII risk taxonomy and boundaries in [`PRIVACY.md`](PRIVACY.md) (strictly zero Categories 1–4).

---

## 1. Problem Statement & Current Blind Spots

Caspar has strong deterministic validation and reconciliation invariants, but its operational signals are designed for a human scanning terminal prose rather than an operations agent (such as an agent following `caspar-ops`) programmatically deciding whether a run or workspace is **healthy (`ok`)**, **borderline (`warn` / `degraded`)**, or **failing (`error`)**.

Codebase inspection identifies four structural blind spots today:

1. **Coarse Exit Codes (`0` / `1` / `2`):**
   - `run_cli` (`src/caspar/cli.py`) returns `0` equally for an immaculate ledger run and for runs with `--accept-mismatch` (`manual` reconciliation status), continuity gaps, heavy period slicing, high uncategorized transaction shares, stale snapshots, or partial consolidated-PDF coverage.
   - Exit `1` lumps hard integrity failures (SHA-256 mismatches, missing committed files, invalid YAML/FK state) together with routine operational friction (reconciliation deltas, ungrounded PDF figures, ambiguous CSV profiles).
2. **Prose-Only Output & Fragmented Health Surfaces:**
   - Health signals are scattered across `validate`, `scan`, `ingest`/`import-ai` stdout warnings, `payment-link list`, `backtest`, and `report`'s Data Health banner (`src/caspar/report.py`).
   - An ops agent must orchestrate multiple commands and parse human prose with regexes to reconstruct workspace health.
   - Even `--verbose` (`src/caspar/cli.py`) is currently wired only into `scan`.
3. **Silent or Buried Borderline Pipeline Degradation:**
   - **CSV parser drops (`src/caspar/parsers.py`):** `ignore_row_patterns`, `stop_row_pattern`, `stop_at_blank_row`, and `skip_rows` can silently discard a large share of rows (e.g., after an institution format shift) while still producing a "valid" parse.
   - **Period slicing (`src/caspar/ingest.py`):** `slice_to_period` emits a warning string when excluding out-of-window rows, without distinguishing expected multi-month CSV reuse from unexpected period cutoff leakage.
   - **Near-tolerance deltas (`src/caspar/reconcile.py`):** Reconciliation checks pass cleanly up to tolerance (`$0.01` banking, `$0.05` brokerage without cash) without surfacing near-boundary drift or near-miss transfer/credit-card payment candidates.
   - **PDF allowlist yield (`src/caspar/pdf_text.py`):** Financial-summary allowlist filtering can drop almost an entire page if a statement uses unexpected wording, leaving `export-ai` / `onboard start` bundles thin without an explicit low-yield signal.
   - **Pass 2 redaction spikes (`src/caspar/redaction.py`):** Heavy Pass 2 `NUM_XX` / `EMAIL_XX` / `PHONE_XX` replacements (often caused by missing `account_identifiers` in `config/accounts.yaml`) happen silently.
   - **Workflow & ledger drift:** Orphaned unapplied jobs in `ai_jobs/.redaction_maps/` (`applied: false`), partial consolidated-PDF account coverage, declining deterministic rule hit-rates, and snapshots approaching the `45d` / `90d` stale thresholds are not surfaced in one place.
4. **No Memory of Failed, Dry-Run, or Retried Operations:**
   - By design (`SPEC.md` §3.3, `src/caspar/ops_log.py`), `ops_log.jsonl` records *committed state mutations only*. Read-only runs, `--dry-run` attempts, exports, and failed commands leave zero trace—so an ops agent cannot detect retry storms on a `job_id`, rising error rates, or month-over-month metric drift.

---

## 2. Signal Taxonomy: Healthy vs. Borderline vs. Failing

Any instrumentation design needs to classify signals across two dimensions—**this command's execution** and **overall workspace health**—along three clear states:

| Tier | Examples in Caspar |
| :--- | :--- |
| **Going well (`ok`)** | Zero config/integrity issues; statements `verified` with `delta = 0.00`; clean parse with normal row yield; no orphaned unapplied `ai_jobs/`; strong rule coverage; CC statements `paid_in_full` or `pending` within `35d`; snapshots fresh. |
| **Borderline (`warn` / `degraded`)** | Statements committed as `manual` or `unverified_no_balance`; continuity gaps (`opening != prior closing`); period slicing dropping rows unexpectedly; high `ignore_row_patterns` skip ratio; near-tolerance reconciliation deltas; sparse PDF allowlist yield; heavy Pass 2 `NUM_XX` redaction hits; partial coverage on multi-account PDFs; approaching-stale or stale snapshots (`>30d`, `>45d`, `>90d`); elevated uncategorized or low-confidence AI (`<0.75`) transaction share; unmatched/unlinked likely CC payments; orphaned unapplied `ai_jobs/`; repeated retries on the same `job_id`. |
| **Failing (`error`)** | Schema, YAML, or SQLite FK violations; missing or SHA-256-mismatched committed source files; misplaced files at bare `statements_dir` root; ungrounded PDF values; reconciliation mismatch exceeding tolerance (rolled back); missing cached FX rates; ambiguous or zero CSV profile matches; `backtest` diffs. |

---

## 3. Proposals

### Option 1: Structured Machine-Readable CLI Envelopes (`--json`) with Coded `ok` / `warn` / `error` Findings

Add a global `--json` (or `--format text|json`) CLI option so every command emits a single strict Pydantic-typed JSON document (exact `Decimal` values serialized as strings) containing:

- `status`: `"ok" | "warn" | "error"`
- `command`, `dry_run`, `duration_ms`, `exit_code`
- `result`: typed command-specific summary (statement IDs, counts, deltas, coverage)
- `findings[]`: list of `{code, severity, subject, message, metrics, suggested_action}`—promoting both existing warnings and currently silent parser, PDF, redaction, and reconciliation counters into typed diagnostics.

- **Pros:**
  - Solves per-command visibility directly for agent loops without brittle prose scraping.
  - Strictly stateless and read-only safe—preserves `SPEC.md` §3.3's zero-write guarantee for read-only, `--dry-run`, and failed commands.
  - Fits Caspar's strict Pydantic + exact `Decimal` architecture cleanly with zero external runtime dependencies.
  - Keeps default text stdout and exit codes (`0`/`1`/`2`) backward-compatible (with an optional `--strict` flag if an operator wants `warn` to fail non-zero).
- **Cons:**
  - **Point-in-time per command only:** Cannot spot cross-command patterns (retry storms, silent multi-month parser drift, abandoned mid-flight workflows) unless the caller aggregates outputs externally.
  - Touches every command handler in `src/caspar/cli.py` and expands `SPEC.md` with per-command JSON payload contracts.
  - Risk of payload bloat if `result` vs. `findings` boundaries are not disciplined.

### Option 2: Dedicated Read-Only Health Command (`caspar doctor` / `caspar status`)

Add one read-only command (supporting both concise text and `--json`) that rolls up overall workspace health into a three-state verdict (`healthy` | `borderline` | `failing`) across domains:

1. **Integrity & Config:** runs `validate_workspace` (`src/caspar/workspace.py`) and `scan_statements` (`src/caspar/scan.py`) error checks.
2. **Workflow Queue:** unonboarded directories, pending extractions, ready standalone CSVs, and stale/orphaned unapplied jobs in `ai_jobs/.redaction_maps/` (`applied: false`).
3. **Ledger & Reconciliation Quality:** reuses `compute_needs_attention` (`src/caspar/analytics.py`) for non-`verified` statements, unmatched/unlinked CC payments, and uncategorized / `<0.75` AI shares, plus statement continuity gaps, holdings rollup deltas, and rule-coverage ratio.
4. **Freshness & Coverage:** stale and approaching-stale snapshots/valuations (`>30d`, `>45d`, `>90d`) and partial-month coverage disclosures.
5. **Optional `--backtest` flag:** runs `run_backtest` (`src/caspar/backtest.py`) replay verification when requested (kept opt-in since full backtest re-parses all historical CSVs and PDFs).

- **Pros:**
  - Gives an ops agent **one canonical "check the patient" command** to run before and after operations instead of stitching together 4–5 separate commands (`validate`, `scan`, `report`, `payment-link list`, `backtest`).
  - Completely deterministic, stateless, and derived from authoritative workspace state (`config/`, `ledger/caspar.db`, `statements_dir`, `ai_jobs/`).
  - Smallest surface area—one new subcommand and one typed health report model without altering existing commands.
- **Cons:**
  - Does not capture ephemeral execution telemetry from *during* a specific `ingest`, `onboard finish`, or `import-ai` run (e.g., why one CSV dropped 35% of rows via `ignore_row_patterns`, or why a rejected AI import failed grounding).
  - Still blind to execution history (failed attempts, retries, latency regressions).

### Option 3: Dedicated Operational Telemetry Log (`telemetry.jsonl`, Separate from `ops_log.jsonl`) + Summary Query

Leave `ops_log.jsonl` strictly untouched as the committed-mutation provenance log, and append **every** CLI invocation—including **failures, `--dry-run` runs, exports, and read-only checks**—to a separate append-only operational telemetry log (e.g., opt-in via `CASPAR_TELEMETRY_LOG` / `--telemetry-log`, or written outside `<data-dir>` under `$XDG_STATE_HOME/caspar/`). Each entry stores **PII-free operational metrics only**:

- `run_id`, optional `session_id` (e.g., via `CASPAR_OP_SESSION`), `timestamp`, `duration_ms`, `command`, `dry_run`, `exit_code`, `status` (`ok|warn|error`)
- `error_code`, `warning_codes[]`
- Pipeline counters: `rows_read`, `rows_ignored`, `rows_sliced_out`, `txns_added`, `txns_deduped`, `recon_delta`, `pdf_allowlist_kept_ratio`, `redaction_pass1_count`, `redaction_pass2_count`, `rule_match_rate`, `uncategorized_count`

Optionally pair with a query command (e.g., `caspar ops-health`) that detects retry loops, recent error spikes, and metric drift against historical runs for the same account or profile.

- **Pros:**
  - The **only** option that gives longitudinal and process-level observability: detects agent retry loops on a `job_id`, rising error rates, and silent format drift (e.g., `rows_ignored` jumping from 2% to 45% or `rule_match_rate` decaying over months).
  - Preserves `ops_log.jsonl`'s strict audit semantics.
  - Storing only typed counters and enum/finding codes (never raw descriptions, member names, or balances) keeps telemetry inherently PII-free.
- **Cons:**
  - **Direct tension with `SPEC.md` §3.3:** read-only, `--dry-run`, and failed commands currently guarantee zero disk mutations. Enabling writes inside `<data-dir>` by default would violate that contract; keeping it opt-in or external adds setup friction.
  - Introduces log lifecycle questions (growth/rotation, concurrent appends, schema evolution).
  - Largest internal plumbing footprint because `parsers.py`, `pdf_text.py`, `redaction.py`, and `reconcile.py` must return typed metric structs upward to the CLI layer.

### Option 4: Declarative Health Thresholds / Guardrails (SLO-Style Checks)

Define explicit numeric thresholds separating `ok` / `warn` / `fail`—starting as documented constants in `SPEC.md` and optionally overridable in `config/` (e.g., `health_thresholds` in `household.yaml` or `config/health.yaml`)—such as:

- `max_ignored_row_ratio` (e.g., warn `>20%`, fail `>50%`)
- `max_uncategorized_ratio` (e.g., warn `>5%`, fail `>20%`)
- `min_pdf_summary_lines` / `max_pass2_num_tokens`
- `stale_statement_warn_days` (e.g., `30d` early warning before the `45d` stale flag)
- `max_manual_statements` / `max_unlinked_cc_payments`
- Per-profile historical volume guards (e.g., warn if transaction count drops `>70%` vs. prior statements for the same account, excluding dormant 0-transaction statements that reconcile cleanly).

Evaluated by `caspar doctor` / `caspar check` and/or during `ingest` / `import-ai --dry-run`.

- **Pros:**
  - Eliminates LLM judgment variance: different agent runs agree deterministically on what is "borderline" vs. "failing".
  - Catches silent real-world breakage (such as a bank subtly changing its CSV footer or date format so a profile keeps "succeeding" while skipping half the rows).
  - Allows a household to tune thresholds per account if specific streams are legitimately sparse or noisy.
- **Cons:**
  - **Threshold calibration burden:** Fixed percentages produce false positives across heterogeneous accounts (dormant brokerages, annual-fee credit cards, and reused multi-month CSVs behave very differently from daily checking).
  - Adds another YAML config surface to validate, document in `SPEC.md`, and maintain.
  - Must carefully respect valid edge cases already protected in `SPEC.md` (e.g., dormant 0-transaction statements).

### Option 5: Standard Structured Logging (`stderr` JSONL) or OpenTelemetry Instrumentation

Emit structured diagnostic events from pipeline stages (`parse_csv`, `extract_pdf`, `redact`, `ground`, `reconcile`, `transfer_match`, `rule_apply`, `sqlite_commit`):

- **(5a) Stdlib structured JSONL events to `stderr` or `--log-file`** (e.g., `--log-format json`), or
- **(5b) OpenTelemetry traces and metrics** exported via OTLP to a collector.

- **Pros:**
  - `(5a)` Integrates cleanly with external agent harnesses that already capture `stderr`; exposes stage-level timings and failure localization without altering `stdout` human output.
  - `(5b)` Standard telemetry model if Caspar is ever embedded in a broader multi-service observability stack.
- **Cons:**
  - `(5b)` OpenTelemetry is a heavy mismatch for Caspar's local-first, minimalist, zero-daemon CLI—adding dependencies, collector infrastructure, and ceremony for a single household.
  - `(5a)` Raw event streams are verbose for an LLM context window; an agent still needs a rolled-up verdict (`ok`/`warn`/`error`), so `stderr` logs alone do not replace Option 1 or Option 2.

### Side-by-Side Comparison

| Option | Per-Command Borderline Signals | Whole-Workspace Health | Retries & Drift Over Time | Preserves Read-Only Invariant | Implementation Complexity |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **1. `--json` Envelope (`ok`/`warn`/`error` + coded findings)** | Strong | Partial | No | Yes | Medium |
| **2. `caspar doctor` / `status` Health Rollup** | No | Strong | Partial (via ledger state) | Yes | Low–Medium |
| **3. Separate Opt-In `telemetry.jsonl` + Summary** | Strong | No (alone) | Strong | Yes (if opt-in / external path) | Medium–High |
| **4. Configurable SLO / Threshold Guardrails** | Strong (if wired in) | Strong | Partial (profile baselines) | Yes | Medium (+ tuning risk) |
| **5. `stderr` JSON Logs / OpenTelemetry** | Stage-level only | No | Via external collector | Yes (`stderr`) | Low (5a) / High (5b) |

### Leading Direction (Phased Hybrid)

1. **Phase 1 — Combine Option 2 + Option 1 (with built-in Option 4 defaults, no new YAML config yet):**
   - Add a **read-only `caspar doctor` (or `caspar status`)** with `--json` returning `healthy | borderline | failing` across integrity/config, workflow queue + orphaned `ai_jobs/`, reconciliation & CC settlement quality, rule/categorization coverage, and snapshot freshness using documented built-in thresholds in `SPEC.md`.
   - Add **`--json` envelopes** (`status: ok | warn | error` + typed `findings[]`) to core operational commands (`validate`, `scan`, `onboard finish`, `ingest`, `export-ai`, `import-ai`, `backtest`, `report`), surfacing currently silent parser, PDF, redaction, and reconciliation signals.
   - Preserve human text `stdout` and `0`/`1`/`2` exit codes by default.
2. **Phase 2 (if needed later) — Add opt-in Option 3 (`CASPAR_TELEMETRY_LOG`):**
   - Because Phase 1 already standardizes the typed run summary and finding codes, persisting PII-free run records (including failed runs, dry runs, and retry counts) to an opt-in telemetry JSONL log becomes a thin persistence wrapper rather than a separate instrumentation framework.

---

## 4. Open Questions

1. **Read-Only & Zero-Mutation Contract (`SPEC.md` §3.3):**
   - `validate`, `scan`, `backtest`, `report`, `export-ai`, `--dry-run`, and all failed commands currently guarantee zero disk mutations. Should operational telemetry ever be allowed to write to disk during those runs, and if so, should it require an explicit opt-in (`CASPAR_TELEMETRY_LOG` / user config) or live strictly outside `<data-dir>` (e.g., `$XDG_STATE_HOME/caspar/`) so `<data-dir>` remains untouched and Git-clean?
2. **Exit Code Semantics for `warn` / `borderline`:**
   - Should borderline findings still exit `0` by default (relying on the `--json` `status` field or `doctor` summary) with an opt-in `--strict` / `--fail-on-warn` flag, or should `caspar doctor` use a distinct exit code (e.g., `0` = healthy, `3` = borderline, `1` = failing, `2` = usage)? Does adding a new exit code risk breaking existing scripts or `SPEC.md` §4.1?
3. **Command Scope for `--json`:**
   - Should `--json` be supported universally across every CLI command (including `override`, `payment-link`, `rule`, `asset`, `liability`, `life-event`, `fx`, `init`, `inspect-csv`), or scoped first to the triage/ingestion/verification loop (`validate`, `scan`, `onboard`, `ingest`, `export-ai`, `import-ai`, `backtest`, `report`, `doctor`)?
4. **PII Boundaries in Telemetry vs. Local CLI Output:**
   - `caspar report` and local `ingest` stdout naturally include local workspace identifiers (account names, merchant names). If Phase 1 `--json` output mirrors local CLI fidelity, how do we enforce a hard structural boundary so Phase 2 persisted telemetry (`telemetry.jsonl`) or shareable diagnostics never accidentally serialize `account_identifiers`, merchant strings, member names, or balances?
5. **Threshold Calibration Across Heterogeneous Accounts:**
   - How should borderline heuristics handle legitimate edge cases already supported in `SPEC.md`—such as dormant 0-transaction statements, quarterly brokerage statements, single-CSV multi-account exports where filtering selects 10% of rows, and reused multi-month CSVs where `slice_to_period` legitimately drops 75%+ of out-of-window rows?
6. **Overlap Between `caspar doctor`, `validate`, `scan`, `backtest`, and `report`:**
   - `validate`, `scan`, and `report`'s Data Health banner already compute overlapping subsets of health signals. How should `caspar doctor` compose them without duplicating logic or creating divergent rules between `doctor` and `report`?
7. **Multi-Step Session & Retry Correlation:**
   - A single `caspar-ops` workflow spans multiple CLI invocations (`scan` -> `export-ai` -> `import-ai --dry-run` -> `import-ai` -> `report`). Is correlating by `job_id` / `statement_id` enough, or should Caspar recognize an optional `CASPAR_OP_SESSION` env var / `--session` tag?
8. **Latency Budget at Scale:**
   - Re-hashing every historical statement file (`validate` / `scan`) and re-parsing PDFs (`backtest`) takes time as years of statements accumulate. What belongs in a fast default `caspar doctor` check vs. opt-in deep checks (`--verify-hashes`, `--backtest`)?
9. **Schema Stability & Versioning:**
   - Once an ops agent consumes `--json` output and `finding.code` enums, what schema versioning (`schema_version`) and compatibility guarantees should `SPEC.md` enforce?

---

## 5. Decisions to Make

Before editing `SPEC.md`, settle the following concrete decisions:

- **D1 — Architecture Scope:**
  - Pick **Option 2 only** (`caspar doctor`), **Option 1 only** (`--json` envelopes), **Phase 1 Hybrid** (Option 2 + Option 1 + built-in Option 4 thresholds), or **Phase 1 + Phase 2** (including opt-in `telemetry.jsonl`).
- **D2 — CLI Surface & Naming:**
  - Choose command name (`caspar doctor` vs. `caspar status` vs. `caspar health`).
  - Choose output selector (`--json` boolean flag vs. `--format text|json`, noting `export-ai`/`onboard start` already use `--format md|zip` for bundle output).
  - Decide whether `--strict` / `--fail-on-warn` is part of v1.
- **D3 — Exit Code Contract:**
  - Confirm whether `SPEC.md` §4.1 stays strictly `{0, 1, 2}` (with `warn` conveyed in JSON/text and optional `--strict` -> `1`) or introduces a borderline exit code for `doctor`.
- **D4 — Initial Finding Code Catalog (`v1`):**
  - Lock down the exact closed set of `finding.code` identifiers and which currently silent pipeline metrics (`parsers.py`, `pdf_text.py`, `redaction.py`, `reconcile.py`, `ai_jobs/`) are promoted in v1 vs. deferred.
- **D5 — Threshold Governance:**
  - Decide whether borderline thresholds live strictly as normative constants in `SPEC.md` (like `STALE_STATEMENT_DAYS = 45` and `LOW_CONFIDENCE_THRESHOLD = 0.75`) or become user-configurable in `config/`.
- **D6 — Persisted Telemetry Policy (if Option 3 is selected):**
  - Decide opt-in mechanism, default storage location (outside `<data-dir>` vs. inside `<data-dir>`), rotation/retention policy, and strict PII-free schema enforcement.
- **D7 — `caspar-ops` Runbook Integration:**
  - Decide how [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) should invoke the new instrumentation (e.g., pre-flight `doctor --json`, dry-run check on `findings[]`, post-flight `doctor --json` + `backtest` gate).

---

## 6. Lines of Investigation

Concrete empirical and technical investigations to run against the codebase and real/synthetic workspaces before locking down `SPEC.md`:

1. **Audit Historical Operational Friction & Past Defect Patterns:**
   - Review real household operational runs and prior bug fixes (e.g., commit `781b390` covering `slice_to_period`, refund-adjusted CC AutoPay, suspected-card tags, and multi-month CSV reuse) to list every "silent success" or "confusing failure" an ops agent actually encountered and map each to a concrete `finding.code`.
2. **Measure CSV Parser Skip & Slice Distributions (`src/caspar/parsers.py`, `src/caspar/ingest.py`):**
   - Measure typical ratios of `ignored_rows / total_rows`, `stop_row` triggers, and `slice_to_period` exclusions across single-month CSVs, multi-month/quarterly CSVs, multi-account exports, and dual-table brokerage CSVs.
   - Goal: distinguish expected structural slicing (e.g., slicing a 12-month CSV down to 1 month, or filtering a multi-account export to 1 account) from broken framing or unexpected date shifts.
3. **Profile PDF Allowlist Yield & Pass 2 Redaction Spikes (`src/caspar/pdf_text.py`, `src/caspar/redaction.py`):**
   - Measure `summary_lines_kept / total_upright_lines` and `grounding_numbers` density across real bank, credit card, and brokerage PDFs to find safe lower bounds for sparse-extraction warnings.
   - Check how often `NUM_XX` Pass 2 hits occur when `account_identifiers` are properly configured vs. omitted, to validate `NUM_XX` count as a reliable "missing account identifier" borderline signal.
4. **Trace `ai_jobs/` Lifecycle States (`outbox/`, `inbox/`, `applied/`, `.redaction_maps/`):**
   - Inspect how incomplete, retried, and abandoned jobs currently sit on disk (e.g., `.redaction_maps/<job_id>.json` with `applied: false`, stale `outbox/` bundles, or unconsumed `inbox/` files) and define unambiguous criteria for "in-flight" vs. "orphaned/stale" jobs (including age thresholds).
5. **Evaluate Internal Plumbing Under `AGENTS.md` Typing Rules:**
   - Audit `parsers.py`, `pdf_text.py`, `redaction.py`, `reconcile.py`, and `ingest.py` to see what small typed structs (e.g., `ParseStats`, `PdfExtractionStats`, `RedactionStats`) are needed to surface pipeline counters cleanly with **zero** `Any`, **zero** `cast()`, and **zero** untyped dict side channels.
   - Check which functions can stay pure while returning metrics alongside domain objects without breaking existing callers or `backtest.py` replay symmetry.
6. **Benchmark Read-Only Health Check Latency at Scale:**
   - Time `validate_workspace`, `scan_statements`, `compute_needs_attention`, and `run_backtest` on synthetic workspaces with 12, 60, and 240+ statements and realistic PDFs to establish what belongs in a fast default `caspar doctor` pass vs. `--deep` / `--backtest`.
7. **Inspect Transfer-Pairing & CC-Payment Near-Misses (`src/caspar/reconcile.py`):**
   - Examine `find_transfer_pairs` (e.g., `TRANSFER_MAX_DAYS = 5` and FX tolerance) and `reconcile_credit_card_payments` (`CC_PAYMENT_WINDOW_DAYS = 35`, ambiguous multi-subset matches) to see whether surfacing near-miss candidates (6–7 day lags or tied multi-subset matches) meaningfully improves agent diagnosis without flooding normal runs.
8. **Prototype Agent Triage Ergonomics (`caspar-ops` Loop):**
   - Draft sample JSON outputs for `doctor --json` and `ingest --dry-run --json` across three scenarios (clean month, borderline month with manual/slicing/stale/missing-identifier warnings, failing mismatch/SHA error) and verify whether an ops agent can make the exact right proceed/investigate/abort decision in one tool call without falling back to raw prose parsing.
