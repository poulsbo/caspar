# Local Agent & Model Assessment Plan (`TODO_LOCAL_AGENT_TEST.md`)

> **Goal:** Establish a rigorous, low-risk test plan for evaluating a local LLM (and optional local agent) on the Dell machine for Caspar household finances.  
> **Privacy Policy Alignment:** Per [`PRIVACY.md`](PRIVACY.md), local model evaluation is **Stage 2 (non-blocking)** and does **not** gate initial statement onboarding or monthly reporting. Focus evaluation first on **Tier 1 (`categorize_batch`, then `extract_statement`)** over Caspar's existing redacted `outbox/` → `inbox/` JSON contract; adopt locally if the deterministic bar is met, or ignore cleanly if not.

---

## 1. Context & Evaluation Surfaces

Caspar's deterministic CLI (`caspar import-ai --dry-run`, `caspar onboard finish --dry-run`, `caspar validate`, and `caspar backtest`) provides an **automated, zero-side-effect mathematical and schema oracle**. Every AI job result can be graded programmatically before any ledger or configuration write occurs.

A local Caspar setup has two distinct failure surfaces that should be assessed separately and together:

1. **Model Job Quality:** Can the local model generate valid, verbatim-grounded, reconciling JSON conforming to Draft 2020-12 schemas (`additionalProperties: false`) and opaque redaction tokens across all 5 AI job types (`extract_statement`, `onboard_account`, `categorize_batch`, `reconcile_statement`, `monthly_review`)?
2. **Agentic CLI Control:** Can the local agent orchestrating shell commands follow the `caspar-ops` runbook reliably—starting read-only (`validate`, `scan`), choosing exact CLI flags, previewing with `--dry-run` and pausing for human confirmation before mutations, recovering from deterministic diagnostics, and respecting workspace/override guardrails?

---

## 2. Proposed Assessment Methods

### Proposal 1: Historical "Time-Machine" Shadow Replay (Real Statements, 100% Local)
Clone an existing workspace and real statements into an isolated scratch directory on the Dell (e.g., `--data-dir /tmp/caspar-eval`) and replay historical periods against the local model, grading against committed ground truth (`ledger/caspar.db`, `config/csv_profiles/`, `config/overrides.yaml`):

- **Extraction (`extract_statement`):** Run `caspar export-ai extract` on real past CSV+PDF pairs (checking, credit cards, consolidated multi-account brokerage PDFs). Feed each `ai_jobs/outbox/<job_id>.md` to the local model and grade via `caspar import-ai --dry-run` (verifying schema compliance, verbatim PDF text-layer grounding, and reconciliation within `$0.01` / brokerage tolerance) plus diffing against committed `statements` records.
- **Onboarding (`onboard_account`):** In the scratch workspace, remove 2–3 diverse institution profiles (e.g., a banner/footer credit-card CSV, a multi-account CSV using `account_column`, and a stacked multi-section brokerage CSV). Run `caspar onboard start`, let the local model propose `csv_profiles[]` + `pdf_summary`, and grade with `caspar onboard finish --dry-run`.
- **Categorization Holdout (`categorize_batch`):** Clear AI/override labels on the most recent 1–2 months in the scratch ledger while keeping earlier months intact (so `export-ai categorize` generates realistic post-override `few_shot_examples[]` per `SPEC.md` §5.3). Score category agreement, member-attribution accuracy, and whether uncertain items receive `confidence < 0.75`.
- **Fault-Injected Reconciliation (`reconcile_statement`):** Copy 4–5 verified statements in the scratch workspace and inject controlled faults (a flipped sign, a missing fee row, a duplicate subtotal, a dropped `CASH` holding, a wrong closing balance). Run `caspar export-ai reconcile` and check whether the local model's `patches[]` bring `|delta| <= tolerance` under `caspar import-ai --dry-run`.

*Why start locally here:* Tests your actual banks' PDF layouts, merchant strings, and household categories with zero PII leaving the Dell.

---

### Proposal 2: Zero-PII Synthetic Benchmark Harness (Model Tuning & Cloud Baseline)
Build a repeatable eval runner backed by purely synthetic fixtures modeled after `tests/test_cli_flows.py` (cataloged in `TESTING.md`) covering Caspar's tricky edge cases:
- Consolidated multi-account PDFs + `account_column` CSVs
- Stacked multi-section (`table_section`) brokerage CSVs
- Prior-period closing-date grounding (`period_start - 1 day`)
- Statement-scoped `slice_to_period: false` CSV exports
- Non-ticker 401(k) holdings without `symbol_column`
- Controlled reconciliation mismatches and Median ± MAD anomalies

Workflow per scenario:
1. Generate authentic `ai_jobs/outbox/<job_id>.md` bundles via the Caspar CLI across all 5 job types.
2. Submit each bundle to an OpenAI-compatible local endpoint (Ollama / llama.cpp / vLLM) and record both **`pass@1`** and **`pass@3`** (feeding Caspar's exact `--dry-run` diagnostic error text back to the model on retry).
3. Grade deterministically using `caspar import-ai --dry-run` / `caspar onboard finish --dry-run` plus expected-value assertions.

*Why it complements Proposal 1:* With zero PII, the exact same benchmark can be run across candidate local models, quantizations (`Q4` vs `Q8`), context lengths, **grammar / JSON-Schema constrained decoding** (passing `schema.json` directly as `response_format`), and a frontier cloud model as a reference ceiling.

---

### Proposal 3: End-to-End "Shadow Month" Dress Rehearsal (Agentic Control & Red-Team Traps)
Give the full local agent on the Dell a cloned scratch workspace, the `caspar-ops` skill, and a normal user prompt (e.g., *"Triage and prepare last month's statements"*), grading the full tool-calling trajectory:

- **Workflow discipline:** Starts read-only with `caspar validate` and `caspar --verbose scan`, inspects files accurately, and selects proper pairing flags (`--csv`, `--positions-csv`, `--activity-csv`, `--pdf`, `--source-dir`, `--account`).
- **Safety gates:** Always runs `--dry-run` and pauses for explicit confirmation before mutating commands (`onboard finish`, `ingest`, `import-ai`); never hand-edits `config/overrides.yaml` and never moves/renames files in `statements_dir`.
- **Error recovery:** When `--dry-run` rejects a proposal (e.g., sign inversion or ungrounded balance), uses Caspar's deterministic diagnostics to self-correct within 1–2 turns instead of looping or attempting to force `--accept-mismatch`.
- **Planted red-team traps:** Seed realistic failure cases into the scratch workspace and verify the agent halts and reports each cleanly:
  - A CSV/PDF placed directly at the bare root of `statements_dir/`
  - An intentionally mismatched statement
  - A modified or missing committed statement file (SHA-256 integrity failure)
  - An encrypted or image-only PDF
  - An unlinked likely credit card autopay missing a matching card statement

---

### Proposal 4: Redacted-Only vs. Raw-Context Ablation (PII Contract Friction Check)
Smaller local models can stumble on Caspar's opaque redaction tokens (`ACCT_CREDIT_CARD_01`, `MEMBER_01`, `TXN_000042`, `NUM_01`)—swapping tokens, inventing unknown tokens, or leaking raw entity names.

Run the same local test cases in two modes:
1. **Mode A (Strict `outbox/` Redacted Bundle Only):** Model sees only the PII-redacted `ai_jobs/outbox/<job_id>.md` payload (exact `SPEC.md` §5.1 contract).
2. **Mode B (Local Agent with Raw File Cross-Check):** Local agent inspects raw CSV/PDF files directly (permitted locally by `caspar-ops` Principle 1) to cross-check numbers and accounts, while still emitting token-compliant JSON to `ai_jobs/inbox/`.

Comparing Mode A vs. Mode B shows whether the local model already handles Caspar's token contract cleanly or whether token indirection introduces measurable friction.

---

### Proposal 5: Tiered Capability Ladder & Scorecard
Evaluate tasks by operational frequency and risk rather than a single aggregate pass/fail score:

| Tier | Tasks | Frequency | Built-in Safety Net | Target Bar for Local Viability |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 1 (Core Monthly)** | `extract_statement`, `categorize_batch`, `caspar-ops` triage/ingest/report | Every month | Hard verbatim PDF grounding + `$0.01` reconciliation + non-clobbered overrides | `>= 95%` pass within 2 attempts on `extract`; high category agreement + well-calibrated `< 0.75` uncertainty flags; zero safety violations |
| **Tier 2 (Periodic)** | `monthly_review`, `reconcile_statement` | Monthly / occasional | Deterministic verification gate on `reconcile`; pre-computed stats for `review` | Zero hallucinated numbers in `review`; solves common single-cause mismatches on `reconcile` |
| **Tier 3 (Rare / Hardest)** | `onboard_account` (complex multi-section/regex `csv_profiles`) | Only when adding a new bank/card | `onboard finish` proves full CSV+PDF math before writing YAML | Nice-to-have locally; redacted offline bundles or manual review remain viable fallback |

**Scorecard Metrics to Log per Run:**
- [ ] Schema & token validity (`pass@1` and `pass@3` with Caspar error feedback)
- [ ] Deterministic gate pass rate (`import-ai --dry-run` / `onboard finish --dry-run` exit `0`)
- [ ] Categorization accuracy & confidence calibration (`>= 0.75` accuracy vs. `< 0.75` flag recall)
- [ ] Qualitative grounding in `monthly_review` (spot-checked against deterministic report figures)
- [ ] Agentic protocol compliance (read-only start, `--dry-run` gate, trap handling, zero unauthorized flags)
- [ ] Dell hardware ergonomics (prompt/generation tok/s, wall-clock duration, context scaling, peak VRAM/RAM)

### Suggested Execution Order
1. **Run Proposal 2 (Synthetic Benchmark)** first to shortlist the best local model, quantization, and JSON decoding configuration (plus a cloud reference baseline).
2. **Run Proposal 1 (Historical Replay)** on 2–3 real past months from your own accounts (especially consolidated brokerage and credit-card statements).
3. **Run Proposal 3 (Shadow Month Dress Rehearsal)** with the full local agent + `caspar-ops` and planted traps before using the setup on your live workspace.

---

## 3. Open Questions

1. **Dell Hardware & Serving Envelope:** What GPU VRAM, system RAM, CPU, and inference server (Ollama, llama.cpp, vLLM, etc.) will host the model, and at what context length does throughput degrade or spill to CPU/RAM?
2. **Model & Quantization Selection:** Which open-weight models, parameter counts, quantizations (e.g., `Q4_K_M` vs. `Q8_0`), and thinking/reasoning modes fit within the Dell's memory budget while preserving strict JSON formatting and multi-step tool calling?
3. **Local Agent Harness Behavior:** Which local agent runner/CLI will drive `caspar` shell commands on the Dell, how faithfully does it follow `caspar-ops`, and how does it cope with long CLI outputs or retries?
4. **Structured Output / Constrained Decoding:** Does the chosen local serving stack support enforcing Caspar's Draft 2020-12 `schema.json` (including `additionalProperties: false`) via grammar/JSON-schema decoding, and does constrained decoding interfere with chain-of-thought/thinking tokens?
5. **Token Indirection & PII Policy Simplification:** Do candidate local models cleanly round-trip opaque tokens (`ACCT_*`, `MEMBER_*`, `TXN_*`, `NUM_*`)? Even if everything runs locally on the Dell, should Caspar keep `SPEC.md` §5.1's mandatory non-switchable redaction unchanged as defense-in-depth, or would a local-only workflow ever be needed?
6. **Retry & Escalation Boundaries:** How many automated `--dry-run` repair retries (`pass@2` / `pass@3`) should the local agent attempt before handing back to the user, and how do we verify the agent never resorts to `--accept-mismatch` unprompted?
7. **Categorization & Review Acceptance Bar:** What exact categorization agreement rate and `< 0.75` flagging behavior feel good enough in practice, and how should qualitative usefulness (not just factual grounding) of `monthly_review` be scored?
8. **Hybrid Fallback Acceptability:** If Tier 1 (and optionally Tier 2) succeed reliably locally while Tier 3 (`onboard_account`) struggles on complex multi-section CSV profiles, is running monthly operations 100% locally with rare onboarding handled manually or via redacted bundles a sufficient win?

---

## 4. Decisions to Make

- [ ] **Document Dell hardware & runtime baseline:** Record exact GPU/VRAM/RAM specs, inference engine, and local agent harness to evaluate.
- [ ] **Select candidate models & baseline:** Choose 2–3 local model/quantization candidates plus whether to run a frontier cloud model on the zero-PII synthetic benchmark as a ceiling reference.
- [ ] **Decide on eval harness packaging:** Decide whether to add a reusable zero-PII synthetic benchmark runner (Proposal 2) to the repo (e.g., `evals/`) or start with a lightweight standalone script outside `src/`.
- [ ] **Set go/no-go thresholds:** Define minimum pass bars for Tier 1, Tier 2, Tier 3, and maximum acceptable wall-clock time for a monthly run on the Dell.
- [ ] **Make the Stage 2 adopt-or-ignore decision (per [`PRIVACY.md`](PRIVACY.md) §5.4 & §7):**
  - **Adopt Local Tier 1 (Recommended if bar is met):** Route recurring `categorize_batch` (highest Category 3/4 privacy leverage) and optionally `extract_statement` to the local Dell model over the unchanged `outbox/` → `inbox/` JSON contract, while keeping Tier 2 (`reconcile_statement`, `monthly_review`) and Tier 3 (`onboard_account`) on Tier C Paid Gemini API.
  - **Adopt Full Local (Only if Tier 2/3 & agentic control also pass):** Run all tiers locally on the Dell while keeping `SPEC.md` §5.1 mandatory redaction intact as defense-in-depth.
  - **Ignore Local Models:** If the Dell stack fails Tier 1 bars or adds operational friction, leave all jobs on Tier C Paid Gemini API with hardened `1-Redacted` outbox bundles + aggressive `rules.yaml` promotion.
- [ ] **Decide on prompt/diagnostic refinements:** Determine whether local-model failure modes uncovered during testing warrant non-breaking prompt/diagnostic improvements in `src/caspar/ai_jobs.py` or `src/caspar/onboard.py` (following `AGENTS.md` spec-first workflow if any behavioral contract changes).

---

## 5. Lines of Investigation

1. **Context Window & Payload Sizing:** Measure actual token counts across all 5 Caspar job types (especially `categorize` with 50 `few_shot_examples[]` + 100+ transactions, and multi-page consolidated brokerage PDFs in `extract` / `onboard`). Determine if chunking large `categorize` batches or adjusting `--summary-pages` / few-shot limits improves local accuracy and speed.
2. **Grammar / JSON-Schema Constrained Decoding:** Compare raw `--format md` fenced JSON output vs. passing Caspar's exported `schema.json` into local `response_format` / grammar constraints, checking `additionalProperties: false` support and interaction with thinking-mode models.
3. **Diagnostic Feedback Loop (`pass@1` vs `pass@3`):** Test how effectively local models self-repair when fed Caspar's exact `--dry-run` error diagnostics (sign inversion hints, date-boundary leakage, ungrounded PDF values, unknown token errors).
4. **Redaction-Token Fidelity vs. Raw Cross-Check (Proposal 4):** Measure token-swap, unknown-token, and raw-PII-echo rates in Mode A (redacted-only) vs. Mode B (raw local cross-check + token output) across model sizes.
5. **Agentic Harness & `caspar-ops` Trap Testing (Proposal 3):** Run full multi-turn agent trajectories against cloned workspaces with planted traps (bare-root files, SHA-256 tampering, encrypted/scanned PDF, reconciliation mismatch, unlinked CC autopay) to verify safety gates and halt behavior.
6. **Categorization Few-Shot Scaling & Rule Graduation:** Measure categorization accuracy and latency as `few_shot_examples[]` varies (e.g., 10 vs. 25 vs. 50 examples) and evaluate the quality/precision of `proposed_rules[]` for shrinking future uncategorized batches.
7. **Dell Hardware Performance Profiling:** Capture time-to-first-token (TTFT), prompt-eval tok/s, generation tok/s, peak VRAM/RAM usage, thermal throttling, and total wall-clock time for a full simulated monthly close.
