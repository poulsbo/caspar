# Local Agent & Model Assessment Plan (`TODO_LOCAL_AGENT_TEST.md`)

> **Goal:** Establish a rigorous, low-risk test plan for evaluating local LLMs (`Ollama`) on the Dell OptiPlex 7050 for targeted Caspar tasks.  
> **Privacy & Hardware Alignment:** Per [`PRIVACY.md`](PRIVACY.md), Caspar runs deterministic CLI commands locally and solves redacted `ai_jobs/outbox/` bundles using **`agy` with `Enable Telemetry = OFF` (Tier B)** (requiring no Paid Gemini API key or Cloud Billing). Local model evaluation is **strictly optional and non-blocking**. Per [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md), the Dell 7050 is CPU-only (`i5-7500T`, 15 GiB RAM) where full local agent harnesses (`ZeroClaw` / `OpenCode`) take 1.5–6 minutes per trivial turn (30–60+ min/run), so active evaluation targets **raw Ollama `/api/chat` (`think: false`, `format: schema.json`)** for (1) a **pre-send local PII-leak audit gate** and (2) **stateless Tier 1 batch jobs (`categorize_batch`, `extract_statement`)** over Caspar's existing `outbox/` → `inbox/` JSON contract.

---

## 1. Context & Evaluation Surfaces

Caspar's deterministic CLI (`caspar import-ai --dry-run`, `caspar onboard finish --dry-run`, `caspar doctor`, and `caspar backtest`) provides an **automated, zero-side-effect mathematical and schema oracle**. Every AI job result can be graded programmatically before any ledger or configuration write occurs.

Given the CPU-only Dell 7050 baseline ([`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md)), local evaluation splits into two active raw-Ollama surfaces and one deferred GPU-only surface:

1. **Pre-Send Local PII-Leak Audit Gate (Active — Highest Practical Leverage on CPU):** Can raw Ollama (`granite4:tiny-h` or `qwen3.5:4b`, `think: false`) scan redacted `ai_jobs/outbox/<job_id>.md` bundles in seconds and flag residual Category 3/4 PII (unconfigured names, addresses, employer strings, check/Zelle payees, sensitive providers) missed by deterministic redaction—with high recall and low false-positive noise—before handing the bundle to `agy` (`Enable Telemetry = OFF`)?
2. **Stateless Tier 1 Batch Solving (Active — Optional On-Device Drop-In):** Can raw Ollama (`qwen3.5:4b` or `qwen3.5:9b`, `think: false`, `format: <schema.json>`) generate valid, verbatim-grounded, reconciling JSON conforming to Draft 2020-12 schemas (`additionalProperties: false`) and opaque redaction tokens for **`categorize_batch`** (highest Category 3/4 privacy leverage) and **`extract_statement`** within acceptable unattended CPU batch runtime?
3. **Agentic CLI Control (`caspar-ops` Harness) *(Deferred — Requires GPU Host)*:** Full multi-turn local agent harnesses (`ZeroClaw`, `OpenCode`) are impractical on the CPU-only Dell 7050 (30–60+ min/run per [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md)) and should only be benchmarked if a GPU-equipped host is added later.

---

## 2. Proposed Assessment Methods

### Proposal 1: Historical "Time-Machine" Shadow Replay (Real Statements, 100% Local)
Clone an existing workspace and real statements into an isolated scratch directory on the Dell (e.g., `--data-dir /tmp/caspar-eval`) and replay historical periods against raw Ollama `/api/chat`, grading against committed ground truth (`ledger/caspar.db`, `config/csv_profiles/`, `config/overrides.yaml`):

- **Pre-Send PII-Leak Audit (`outbox/` scan):** Run `caspar export-ai` / `caspar onboard start` on real past statements, feed the redacted `ai_jobs/outbox/<job_id>.md` to raw Ollama (`granite4:tiny-h` / `qwen3.5:4b`), and measure recall on real residual Category 3/4 strings (employers, local utilities, P2P payees, addresses) vs. false positives on legitimate generic merchants or redaction tokens.
- **Categorization Holdout (`categorize_batch`):** Clear AI/override labels on the most recent 1–2 months in the scratch ledger while keeping earlier months intact (so `export-ai categorize` generates realistic post-override `few_shot_examples[]` per `SPEC.md` §5.3). Score category agreement, member-attribution accuracy, and whether uncertain items receive `confidence < 0.75`.
- **Extraction (`extract_statement`):** Run `caspar export-ai extract` on real past CSV+PDF pairs (checking, credit cards, consolidated multi-account brokerage PDFs). Feed each `ai_jobs/outbox/<job_id>.md` to raw Ollama (`think: false`, `format: schema.json`) and grade via `caspar import-ai --dry-run` (verifying schema compliance, verbatim PDF text-layer grounding, and reconciliation within `$0.01` / brokerage tolerance) plus diffing against committed `statements` records.
- *(Optional / GPU-only)* **Onboarding (`onboard_account`) & Fault-Injected Reconciliation (`reconcile_statement`):** Rare Tier 2/3 tasks remain on `agy` (`Enable Telemetry = OFF`) by default; only include them in replay if evaluating a larger GPU-backed model.

*Why test locally here:* Exercises actual banks' PDF layouts, merchant strings, and household categories with zero PII leaving the Dell.

---

### Proposal 2: Zero-PII Synthetic Benchmark Harness (Model Tuning & `agy` Baseline)
Build a repeatable eval runner backed by purely synthetic fixtures modeled after `tests/test_cli_flows.py` (cataloged in `TESTING.md`) covering Caspar's tricky edge cases:
- Consolidated multi-account PDFs + `account_column` CSVs
- Stacked multi-section (`table_section`) brokerage CSVs
- Prior-period closing-date grounding (`period_start - 1 day`)
- Statement-scoped `slice_to_period: false` CSV exports
- Non-ticker 401(k) holdings without `symbol_column`
- Synthetic residual PII cases (planted street addresses, employer payroll lines, Zelle payees, unconfigured last-4 suffixes) for grading the local PII-leak audit gate

Workflow per scenario:
1. Generate authentic `ai_jobs/outbox/<job_id>.md` bundles via the Caspar CLI (starting with `extract_statement`, `categorize_batch`, and PII-leak audit cases).
2. Submit each bundle to raw local Ollama `/api/chat` (`think: false`, testing with and without `format: <schema.json>`) across `granite4:tiny-h`, `qwen3.5:4b`, and `qwen3.5:9b`, recording **`pass@1`** and **`pass@2` / `pass@3`** (feeding Caspar's exact `--dry-run` diagnostic error text back on retry) alongside wall-clock duration.
3. Grade deterministically using `caspar import-ai --dry-run` plus expected-value assertions, using `agy` (`Enable Telemetry = OFF`) as the frontier reference ceiling.

*Why start here:* With zero PII, the exact same benchmark can cleanly compare local models, quantizations, context windows, and JSON-schema constrained decoding before touching real statements.

---

### Proposal 3: End-to-End "Shadow Month" Dress Rehearsal *(Deferred — Requires GPU Host)*
> **Status:** Deferred per [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md) — `ZeroClaw` and `OpenCode` incur 1.5–6 minutes per trivial turn on the CPU-only Dell 7050 (30–60+ minutes per multi-turn `caspar-ops` run). Reopen only if Ollama moves to a GPU-equipped host.

If a GPU host is added later, give a local agent a cloned scratch workspace, the `caspar-ops` skill, and a normal user prompt (e.g., *"Triage and prepare last month's statements"*), grading:
- **Workflow discipline:** Read-only start (`doctor`, `--verbose scan`), accurate flag/pairing selection.
- **Safety gates:** Mandatory `--dry-run` + confirmation pause before mutations; untouched `config/overrides.yaml` and in-place `statements_dir`.
- **Error recovery & planted red-team traps:** Bare-root file in `statements_dir/`, intentional reconciliation mismatch, SHA-256 tampering, encrypted/scanned PDF, and unlinked likely credit card autopay.

---

### Proposal 4: Redaction-Token Fidelity Check (Mode A Active; Mode B Deferred)
Smaller local models can stumble on Caspar's opaque redaction tokens (`ACCT_CREDIT_CARD_01`, `MEMBER_01`, `TXN_000042`, `NUM_01`)—swapping tokens, inventing unknown tokens, or echoing raw entity strings.

- **Mode A (Active — Strict `outbox/` Redacted Bundle via Raw Ollama):** Model sees only `ai_jobs/outbox/<job_id>.md` (exact `SPEC.md` §5.1 contract) and emits token-compliant JSON to `ai_jobs/inbox/`. Measure token-swap, unknown-token, and schema-rejection rates directly in Proposal 2.
- **Mode B *(Deferred — GPU Local Agent Only)*:** An on-device Tier D local agent inspecting raw local CSV/PDF files directly while emitting token-compliant JSON. Only relevant if Proposal 3 is reopened on GPU hardware.

---

### Proposal 5: Tiered Capability Ladder & Scorecard
Evaluate tasks by operational frequency, privacy leverage, and CPU viability:

| Tier | Tasks | Frequency | Built-in Safety Net | Target Bar for Local Viability (Dell 7050 CPU) |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 0 (Audit Gate)** | Pre-send PII-leak audit on `ai_jobs/outbox/` | Before every cloud `agy` job | Advisory local check; zero ledger/config mutation | High recall on planted/real Category 2–4 leaks; low false positives; `< 30–60s` wall-clock on CPU |
| **Tier 1 (Core Monthly Batch)** | `categorize_batch` (first), `extract_statement` (second) via raw Ollama `/api/chat` | Every month | Non-clobbered overrides + `< 0.75` flags; verbatim PDF grounding + `$0.01` reconciliation | `>= 95%` pass@2 on `extract`; strong category agreement + calibrated `< 0.75` flags; acceptable unattended batch runtime (5–15 min) |
| **Tier 2 (Periodic)** | `monthly_review`, `reconcile_statement` | Monthly / occasional | Deterministic verification gate on `reconcile`; pre-computed stats for `review` | Keep on `agy` (`Enable Telemetry = OFF`); only evaluate locally on GPU hardware |
| **Tier 3 (Rare / Hardest)** | `onboard_account` (complex multi-section/regex `csv_profiles`) | Only when adding a new bank/card | `onboard finish` proves full CSV+PDF math before writing YAML | Keep on `agy` (`Enable Telemetry = OFF`) |

**Scorecard Metrics to Log per Run:**
- [ ] PII-leak audit recall, false-positive rate, and CPU wall-clock time (Tier 0)
- [ ] Schema & token validity (`pass@1` and `pass@2`/`pass@3` with Caspar error feedback)
- [ ] Deterministic gate pass rate (`import-ai --dry-run` exit `0` or `3`)
- [ ] Categorization accuracy & confidence calibration (`>= 0.75` accuracy vs. `< 0.75` flag recall)
- [ ] Dell 7050 CPU ergonomics (prompt/generation tok/s, wall-clock duration, context scaling, peak RAM)

### Suggested Execution Order
1. **Run Proposal 2 (Synthetic Benchmark + PII-Leak Audit)** against raw Ollama `/api/chat` (`granite4:tiny-h`, `qwen3.5:4b`, `qwen3.5:9b`, `think: false`, `format: schema.json`) with `agy` (`Enable Telemetry = OFF`) as the ceiling reference.
2. **Run Proposal 1 (Historical Replay)** on 2–3 real past months from your own accounts (PII-leak audit, `categorize_batch`, and `extract_statement`).
3. **Defer Proposal 3 (Full Local Agent)** unless a GPU upgrade is pursued per [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md).

---

## 3. Open Questions

1. **Context Scaling & Batch Chunking on 15 GiB RAM:** At what `num_ctx` (e.g., `8192` vs. `16384` vs. `32768`) do `qwen3.5:4b` and `qwen3.5:9b` maintain acceptable CPU latency on real `categorize_batch` payloads (50 `few_shot_examples[]` + 100+ transactions) and multi-page consolidated PDFs, or does chunking `categorize_batch` into smaller sub-batches help?
2. **Ollama `format: <schema.json>` Compatibility:** Does Ollama's `llamacpp` JSON-schema constrained decoding reliably enforce Caspar's Draft 2020-12 `schema.json` (including `additionalProperties: false`, nested objects, and decimal strings) across `granite4:tiny-h`, `qwen3.5:4b`, and `qwen3.5:9b` with `think: false`?
3. **PII-Leak Audit Signal-to-Noise:** Can `granite4:tiny-h` or `qwen3.5:4b` reliably distinguish genuine residual PII (personal names, street addresses, employer names, sensitive clinics) from benign national merchants (`TRADER JOE'S`) and intentional Caspar tokens (`ACCT_CHECKING_01`, `NUM_01`) without excessive false alarms?
4. **Categorization Acceptance Bar:** What categorization agreement rate and `< 0.75` flagging calibration feel good enough to route `categorize_batch` locally instead of solving in `agy` (`Enable Telemetry = OFF`) + graduating rules?
5. **Retry Cap (`pass@2`):** How many automated `--dry-run` diagnostic retries should a thin local Ollama worker attempt before handing the redacted `outbox/` bundle back to `agy` (`Enable Telemetry = OFF`)?
6. **GPU Upgrade Worthiness:** If CPU-only `qwen3.5:4b`/`9b` proves too slow or inaccurate on Tier 1 batches, is upgrading hardware (adding a compatible GPU to the Dell 7050 or hosting Ollama elsewhere) worth it compared to staying on `agy` (`Enable Telemetry = OFF`) + `rules.yaml` graduation + `config/privacy.yaml`?

---

## 4. Decisions to Make

- [x] **Document Dell hardware & runtime baseline:** Recorded in [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md) (Dell OptiPlex 7050, i5-7500T CPU-only, 15 GiB RAM, Ollama `llamacpp`, `granite4:tiny-h`, `qwen3.5:4b`, `qwen3.5:9b`; full local agent harnesses `ZeroClaw` / `OpenCode` ruled out on CPU).
- [ ] **Decide on eval harness packaging:** Keep the Proposal 2 zero-PII raw-Ollama benchmark as a lightweight standalone script outside `src/` or commit under `evals/`.
- [ ] **Set go/no-go thresholds:** Define minimum pass bars and maximum acceptable CPU wall-clock time for Tier 0 (PII-leak audit) and Tier 1 (`categorize_batch`, `extract_statement`).
- [ ] **Make the local adopt-or-ignore decision (per [`PRIVACY.md`](PRIVACY.md) §5 & [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md) §6):**
  - **Adopt Local PII-Leak Audit Gate (Tier 0):** Run raw Ollama locally on `ai_jobs/outbox/<job_id>.md` before handing bundles to `agy` (`Enable Telemetry = OFF`).
  - **Adopt Hybrid Local Tier 1 (If bar is met):** Route recurring `categorize_batch` (highest Category 3/4 privacy leverage) and optionally `extract_statement` to a thin raw-Ollama worker over the unchanged `outbox/` → `inbox/` JSON contract, while keeping Tier 2 (`reconcile_statement`, `monthly_review`) and Tier 3 (`onboard_account`) on `agy` (`Enable Telemetry = OFF`).
  - **Ignore Local Batch Solving:** If CPU models miss Tier 1 accuracy or runtime bars, keep all 5 AI jobs on `agy` (`Enable Telemetry = OFF`) over Caspar's redacted `outbox/` boundary (optionally retaining the Tier 0 PII-leak audit gate) plus aggressive `rules.yaml` promotion.
- [ ] **Decide on prompt/diagnostic refinements:** Determine whether raw-Ollama failure modes warrant non-breaking prompt or diagnostic improvements in `src/caspar/ai_jobs.py` (following `AGENTS.md` spec-first workflow if any behavioral contract changes).

---

## 5. Lines of Investigation

1. **Pre-Send PII-Leak Audit Prompting & Precision (Tier 0):** Craft and test a minimal JSON prompt for `granite4:tiny-h` and `qwen3.5:4b` (`think: false`) to detect residual Category 2–4 PII inside `ai_jobs/outbox/<job_id>.md` bundles while ignoring Caspar tokens and national merchants.
2. **Context Window & Payload Sizing on CPU:** Measure actual token counts and wall-clock times across `categorize_batch` (varying `few_shot_examples[]`: 10 vs. 25 vs. 50, and batch size) and multi-page consolidated brokerage PDFs in `extract_statement`.
3. **Ollama JSON-Schema Constrained Decoding (`format: schema.json`):** Compare unconstrained fenced-JSON output vs. passing Caspar's exported `schema.json` into Ollama's `format` parameter (`think: false`), checking `additionalProperties: false` fidelity and latency impact.
4. **Diagnostic Feedback Loop (`pass@1` vs. `pass@2`):** Measure how reliably `qwen3.5:4b` and `qwen3.5:9b` self-repair when fed Caspar's exact `--dry-run` error diagnostics (ungrounded PDF values, sign inversion hints, unknown token errors).
5. **Redaction-Token Fidelity (Proposal 4 Mode A):** Measure token-swap, unknown-token, and raw-PII-echo rates on `outbox/` bundles across `granite4:tiny-h`, `qwen3.5:4b`, and `qwen3.5:9b`.
6. **Categorization Rule Graduation Impact:** Measure precision of `proposed_rules[]` from local vs. `agy` runs for shrinking future uncategorized batches.
