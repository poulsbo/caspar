# Caspar — Local LLM & Agent Evaluation Reference

> **Role:** Documents hardware/runtime smoke-test baselines, architectural conclusions, and the optional evaluation protocol for running on-device LLMs (`Ollama`, Trust Tier D) alongside Caspar's `outbox/` → `inbox/` JSON contract.  
> **Alignment:** Strictly optional and non-blocking. Per [`PRIVACY.md`](PRIVACY.md), Caspar's primary workflow runs deterministic CLI commands locally and solves redacted `ai_jobs/outbox/` bundles (`SPEC.md` §5.1) using `agy` with `Enable Telemetry = OFF` (Tier B), requiring no external LLM API keys or Cloud Billing.

---

## 1. Executive Summary & Architectural Conclusions

Smoke-testing on CPU-only hardware (Dell OptiPlex 7050, `i5-7500T`, 15 GiB RAM) establishes three durable conclusions:

1. **Full local agent harnesses (`ZeroClaw`, `OpenCode`) are impractical on CPU-only hardware.** Even after trimming tool-schema bloat, a single trivial turn costs 1.5–6 minutes on CPU; a 6–12 turn `caspar-ops` run with real CSV/PDF context takes 30–60+ minutes. Full local agent control should remain deferred unless Ollama runs on a GPU-equipped host (~10–20× speedup).
2. **Direct raw Ollama `/api/chat` (`think: false`, `format: <schema.json>`) avoids harness overhead.** Calling Ollama directly eliminates the multi-minute system-prompt tax and lets Caspar's deterministic `--dry-run` CLI (`import-ai --dry-run`, `onboard finish --dry-run`) act as an automated, zero-side-effect grading oracle.
3. **Active local-model scope targets two optional, non-agentic uses** over the unchanged `SPEC.md` §5 contract:
   - **Tier 0 (Highest CPU leverage):** A pre-send local PII-leak audit gate scanning redacted `ai_jobs/outbox/<job_id>.md` bundles in seconds to flag residual Category 2–4 PII missed by deterministic redaction before handing bundles to `agy` (`Enable Telemetry = OFF`).
   - **Tier 1 (Optional unattended batch drop-in):** Solving recurring `categorize_batch` (highest Category 3/4 privacy leverage) and `extract_statement` jobs via raw Ollama `/api/chat` and writing `ai_jobs/inbox/<job_id>.json`, while keeping Tier 2 (`monthly_review`, `reconcile_statement`) and Tier 3 (`onboard_account`) on `agy` (`Enable Telemetry = OFF`).

| Dimension | 1. Full Local Agent (`ZeroClaw`/`OpenCode`) | 2. Hybrid: Local CLI + `agy` (`Telemetry OFF`) + Raw Ollama Worker | 3. Primary: Local CLI + Redacted Outbox + `agy` (`Telemetry OFF`) |
| :--- | :---: | :---: | :---: |
| **PII Exposure Risk** | Lowest (zero cloud) | Low (`1-Redacted` Tier 2/3 in `agy`; Tier 0/1 on-device) | Low–Moderate (`1-Redacted` `outbox/` in Tier B `agy`; hardened via `config/privacy.yaml`, Pass 2 regexes, & pre-send audit) |
| **Speed on Dell 7050 (CPU)** | Poor (30–60+ min/run) | Acceptable for unattended Tier 1 batch (5–15 min) | Fast (seconds–1 min) |
| **Tier 1 Accuracy (`extract`/`categorize`)** | Untested / likely mixed | Testable via Section 3 oracle | High |
| **Tier 2–3 Accuracy (`reconcile`/`onboard`)** | Weak | High (handled by `agy` on `outbox/`) | High |
| **Engineering Effort** | Medium (harness tuning) | Medium (thin raw-Ollama worker) | Low (uses existing `SPEC.md` §5.1 boundary) |

---

## 2. Dell OptiPlex 7050 Hardware & Smoke-Test Baseline

### 2.1 Environment

| Component | Observed Value |
| :--- | :--- |
| **Machine** | Dell OptiPlex 7050 |
| **CPU** | Intel Core i5-7500T @ 2.70 GHz (4 cores / 4 threads, no Hyper-Threading, 35W TDP) |
| **GPU** | None (CPU-only inference: `100% CPU` in `ollama ps`) |
| **System RAM** | 15 GiB total (~9.5 GiB available before model load) |
| **Inference Engine** | Ollama (`llamacpp` runner, local HTTP `http://127.0.0.1:11434`) |
| **Installed Models** | `granite4:tiny-h` (4.2 GB), `qwen3.5:4b` (3.3 GB), `qwen3.5:9b` (6.6 GB) |
| **Local Agent Harnesses Tested** | `zeroclaw` (`~/.cargo/bin/zeroclaw`), `opencode` (`~/.opencode/bin/opencode`) |

### 2.2 Smoke-Test Protocol & Results

Each model was tested with a single-turn, no-tool JSON prompt (`Do not call any tools. Reply with only this exact JSON: {"status":"ok","model":"<model_name>"}`) across:

1. **Raw Ollama `/api/chat`:** `stream: false`, `think: false`, `options: { num_ctx: 4096, temperature: 0.2 }`.
2. **OpenCode (`opencode run`):** `opencode run --model ollama/<model> --archived '<prompt>'` (`~/.config/opencode/opencode.json`: `context: 16384`, `output: 4096`, `tools: true`, `reasoning: true` on `qwen3.5:*`).
3. **ZeroClaw (`zeroclaw agent`):** `zeroclaw agent -a <alias> -m '<prompt>'` (with `zeroclaw service` stopped to avoid locking `~/.zeroclaw/data`), before and after trimming tool bloat in `~/.zeroclaw/config.toml` (`[tools] optional = []`, `deferred_builtin_tools = true`, `max_context_tokens = 16384`, `max_system_prompt_chars = 16000`, `max_tool_result_chars = 16000`, and thinking disabled via `[runtime_profiles.local_cpu.thinking]`).

**Raw Ollama Throughput (`think: false`, short prompt):**

| Model | Size | Wall Clock | Prompt Eval | Generation | Output |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `granite4:tiny-h` | 4.2 GB | **5.0s** | 63.3 tok/s (51 tok) | 23.9 tok/s (15 tok) | Exact JSON — PASS |
| `qwen3.5:4b` | 3.3 GB | **6.3s** | 28.3 tok/s (35 tok) | 8.9 tok/s (17 tok) | Exact JSON — PASS |
| `qwen3.5:9b` | 6.6 GB | **25.3s** (cold load) | 14.8 tok/s (35 tok) | 5.2 tok/s (17 tok) | Exact JSON — PASS |

**Agent Harness Smoke Tests (Single Trivial Turn):**

| Model | ZeroClaw (Before Trim) | ZeroClaw (After Trim) | OpenCode |
| :--- | :--- | :--- | :--- |
| `granite4:tiny-h` | 34.7s (warm) — PASS | **1m 05s** (cold load) — PASS | **1m 29s** — PASS |
| `qwen3.5:4b` | **Stalled >8m 10s** (cancelled at 490s) — FAIL | **2m 38s** — PASS | **3m 38s** — PASS |
| `qwen3.5:9b` | *Skipped* (would exceed 600s timeout) | **4m 14s** — PASS | **5m 52s** — PASS |

### 2.3 Operational & Configuration Findings

- **Prompt bloat dominates CPU latency:** ZeroClaw's default `[tools] optional = ["*"]` injected thousands of prompt tokens (and caused `granite4:tiny-h` to spontaneously attempt calling unrelated tools). Disabling optional tools and deferring built-in tool schemas eliminated the `qwen3.5:4b` stall, yet both harnesses still incur a 1.5–6 minute per-turn tax on CPU.
- **Thinking mode is expensive on CPU and risky for strict JSON:** At 5–9 tok/s, reasoning blocks add minutes per turn and can interfere with Draft 2020-12 JSON schemas (`additionalProperties: false`). Always set `think: false` for raw Ollama Caspar calls.
- **Context (`16384`) and OpenCode output cap (`4096`) are tight:** Large `categorize_batch` jobs (50 `few_shot_examples[]` + 100+ transactions) or multi-page consolidated brokerage PDFs can push against `16384` context and risk output truncation at `4096`.
- **ZeroClaw sandbox & daemon locks:** `[risk_profiles.balanced]` sets `workspace_only = true` (default `~/.zeroclaw/data`) and lists `/tmp` and `/home` in `forbidden_paths`; running `zeroclaw service` also locks `~/.zeroclaw/data`, blocking `zeroclaw agent` CLI runs unless stopped first.

---

## 3. Optional Evaluation Protocol (Raw Ollama `/api/chat`)

If exploring on-device Tier 0 or Tier 1 helpers, evaluate models using Caspar's deterministic CLI as a zero-side-effect oracle in the following order:

### 3.1 Capability Ladder & Go/No-Go Targets (CPU Baseline)

| Tier | Tasks | Built-In Safety Net | Target Bar for Local Viability (Dell 7050 CPU) |
| :--- | :--- | :--- | :--- |
| **Tier 0 (Audit Gate)** | Pre-send PII-leak audit on `ai_jobs/outbox/<job_id>.md` | Advisory local check; zero ledger/config mutation | High recall on planted/real Category 2–4 leaks; low false positives on generic merchants & Caspar tokens (`ACCT_*`, `NUM_*`); `< 30–60s` on CPU |
| **Tier 1 (Monthly Batch)** | `categorize_batch` (first), `extract_statement` (second) via raw Ollama `/api/chat` | Non-clobbered overrides + `< 0.75` flags; verbatim PDF grounding + `$0.01` reconciliation | `>= 95%` `pass@2` on `extract`; strong category agreement + calibrated `< 0.75` flags; `5–15 min` unattended CPU batch runtime |
| **Tier 2–3 (Periodic / Rare)** | `monthly_review`, `reconcile_statement`, `onboard_account` | Deterministic verification gates | Keep on `agy` (`Enable Telemetry = OFF`); evaluate locally only on GPU hardware |

### 3.2 Evaluation Methods

1. **Zero-PII Synthetic Benchmark (Start Here):**
   - Generate authentic `ai_jobs/outbox/<job_id>.md` bundles from purely synthetic fixtures modeled after [`tests/test_cli_flows.py`](tests/test_cli_flows.py) (consolidated multi-account PDFs + `account_column` CSVs, stacked `table_section` brokerage CSVs, prior-day closing-date grounding, `slice_to_period: false` CSVs, non-ticker 401(k) holdings, and planted Category 2–4 residual PII cases).
   - Run `granite4:tiny-h`, `qwen3.5:4b`, and `qwen3.5:9b` via raw Ollama `/api/chat` (`think: false`, comparing unconstrained fenced-JSON vs. `format: <schema.json>`), grading deterministically with `caspar import-ai --dry-run` against `agy` (`Enable Telemetry = OFF`) as the frontier ceiling.
   - Measure:
     - **Tier 0:** PII-leak recall, false-positive rate, and wall-clock time.
     - **Tier 1:** `pass@1` and `pass@2`/`pass@3` (feeding Caspar's exact `--dry-run` diagnostic error text back on retry), redaction-token fidelity (token-swap, unknown-token, and raw-PII-echo rates), categorization agreement & `< 0.75` confidence calibration, `num_ctx` scaling (`8192` / `16384` / `32768`) vs. batch chunking, and peak RAM.
2. **100% Local Historical "Time-Machine" Shadow Replay (Follow-Up on Real Statements):**
   - Clone an existing workspace and real statements into an isolated local scratch directory (e.g., `--data-dir /tmp/caspar-eval`) and grade raw Ollama `/api/chat` against committed ground truth (`ledger/caspar.db`, `config/overrides.yaml`):
     - **PII-leak audit (`outbox/` scan):** Recall on real residual Category 3/4 strings (employers, local utilities, P2P payees, addresses) vs. false alarms.
     - **Categorization holdout:** Clear AI/override labels on the latest 1–2 months while keeping earlier months intact so `export-ai categorize` emits realistic post-override `few_shot_examples[]` (`SPEC.md` §5.3).
     - **Extraction replay:** Grade `export-ai extract` → raw Ollama → `import-ai --dry-run` against committed `statements` rows across checking, credit card, and consolidated brokerage PDFs.
3. **GPU-Only Deferred Surface (End-to-End Local Agent Dress Rehearsal):**
   - Only if Ollama moves to a GPU-equipped host (adding a compatible GPU to the Dell 7050 subject to chassis/PCIe/PSU limits, or hosting Ollama on a GPU machine), benchmark a local agent running `caspar-ops` on a cloned scratch workspace—grading read-only start (`doctor`, `--verbose scan`), mandatory `--dry-run` confirmation pauses, token fidelity, and recovery from planted traps (bare-root file, reconciliation mismatch, SHA-256 tamper, encrypted/scanned PDF, unlinked likely card payment).

### 3.3 Adoption Decision Paths

After running the synthetic benchmark and local replay:

- **Adopt Tier 0 PII-Leak Audit Gate:** Keep an opt-in local script calling raw Ollama (`think: false`) on `ai_jobs/outbox/<job_id>.md` before cloud `agy` handoff.
- **Adopt Hybrid Tier 1 Worker (only if bars are met):** Route `categorize_batch` (and optionally `extract_statement`) through a thin raw-Ollama worker writing `ai_jobs/inbox/<job_id>.json` with a bounded `--dry-run` retry cap (e.g., `pass@2`), falling back to `agy` (`Enable Telemetry = OFF`) on retry exhaustion.
- **Stay Purely on Primary Tier B Workflow:** If CPU models miss accuracy or runtime targets, stay on local CLI + deterministic redaction (`config/privacy.yaml`, tightened Pass 2 regexes, and pre-send audit per [`PRIVACY.md`](PRIVACY.md)) + `agy` (`Enable Telemetry = OFF`) + aggressive `config/rules.yaml` graduation.
