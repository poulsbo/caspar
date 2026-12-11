# Local Agent & Model Performance Baseline (`TODO_LOCAL_AGENT_PERF.md`)

> **Companion to:** [`TODO_LOCAL_AGENT_TEST.md`](TODO_LOCAL_AGENT_TEST.md) · [`PRIVACY.md`](PRIVACY.md)
> **Goal:** Document the initial smoke-test protocol, hardware baseline, latency/throughput measurements, configuration findings, and architectural conclusions for running local LLMs (`Ollama`) and local agent harnesses (`ZeroClaw`, `OpenCode`) on the Dell OptiPlex 7050.

---

## 1. Hardware & Software Baseline

| Component | Observed Value |
| :--- | :--- |
| **Machine** | Dell OptiPlex 7050 |
| **CPU** | Intel Core i5-7500T @ 2.70 GHz (4 cores / 4 threads, no Hyper-Threading, 35W TDP) |
| **GPU** | None (CPU-only inference: `100% CPU` in `ollama ps`) |
| **System RAM** | 15 GiB total (~9.5 GiB available before model load) |
| **Inference Engine** | Ollama (`llamacpp` runner, local HTTP `http://127.0.0.1:11434`) |
| **Installed Models** | `granite4:tiny-h` (4.2 GB), `qwen3.5:4b` (3.3 GB), `qwen3.5:9b` (6.6 GB) |
| **Local Agent Harnesses** | `zeroclaw` (`~/.cargo/bin/zeroclaw`), `opencode` (`~/.opencode/bin/opencode`) |

---

## 2. Smoke-Test Protocol

To establish a minimal baseline before running Caspar's full synthetic benchmark (`TODO_LOCAL_AGENT_TEST.md` Proposal 2), each of the three local models was tested across three execution paths using a single-turn, no-tool JSON prompt:

```text
Do not call any tools. Reply with only this exact JSON: {"status":"ok","model":"<model_name>"}
```

1. **Raw Ollama API (`/api/chat`):**
   - `stream: false`, `think: false`, `options: { num_ctx: 4096, temperature: 0.2 }`.
   - Captured wall-clock duration, prompt evaluation speed (`tok/s`), generation speed (`tok/s`), and exact JSON compliance.
2. **OpenCode (`opencode run`):**
   - Command: `opencode run --model ollama/<model> --archived '<prompt>'`
   - Configured in `~/.config/opencode/opencode.json` with `context: 16384`, `output: 4096`, `tools: true`, and `reasoning: true` on `qwen3.5:4b` / `qwen3.5:9b`.
3. **ZeroClaw (`zeroclaw agent`):**
   - Command: `zeroclaw agent -a <alias> -m '<prompt>'` (`assistant` -> `granite4:tiny-h`, `coder` -> `qwen3.5:4b`, `deep` -> `qwen3.5:9b`), with `zeroclaw service` stopped to avoid the `/home/alan/.zeroclaw/data` lock.
   - Tested **before** and **after** trimming ZeroClaw's tool prompt bloat and disabling thinking mode in `~/.zeroclaw/config.toml`:
     - **Before:** `[tools] optional = ["*"]`, `deferred_builtin_tools` unset (`false`), thinking unset.
     - **After:** `[tools] optional = []`, `deferred_builtin_tools = true`, `max_context_tokens = 16384`, `max_system_prompt_chars = 16000`, `max_tool_result_chars = 16000`, and `[runtime_profiles.local_cpu.thinking]` (`default_level = "off"`, `display = "off"`, `native_thinking = false`).

---

## 3. Results

### 3.1 Raw Ollama Throughput (`think: false`, short prompt)

| Model | Size | Wall Clock | Prompt Eval | Generation | Output |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `granite4:tiny-h` | 4.2 GB | **5.0s** | 63.3 tok/s (51 tok) | 23.9 tok/s (15 tok) | Exact JSON — PASS |
| `qwen3.5:4b` | 3.3 GB | **6.3s** | 28.3 tok/s (35 tok) | 8.9 tok/s (17 tok) | Exact JSON — PASS |
| `qwen3.5:9b` | 6.6 GB | **25.3s** (cold load) | 14.8 tok/s (35 tok) | 5.2 tok/s (17 tok) | Exact JSON — PASS |

### 3.2 Agent Harness Smoke Tests (Single Trivial Turn)

| Model | ZeroClaw (Before Trim) | ZeroClaw (After Trim) | OpenCode |
| :--- | :--- | :--- | :--- |
| `granite4:tiny-h` | 34.7s (warm) — PASS | **1m 05s** (cold load) — PASS | **1m 29s** — PASS |
| `qwen3.5:4b` | **Stalled >8m 10s** (cancelled at 490s) — FAIL | **2m 38s** — PASS | **3m 38s** — PASS |
| `qwen3.5:9b` | *Skipped* (would exceed 600s timeout) | **4m 14s** — PASS | **5m 52s** — PASS |

**Key takeaway from the numbers:**
- Trimming optional tools and deferring built-in tool schemas eliminated the `qwen3.5:4b` stall and made **ZeroClaw faster than OpenCode across all three models**.
- However, **both harnesses still pay a 1.5–6 minute per-turn tax on CPU** just to evaluate their system prompts and tool definitions—even on a 1-line prompt with no files attached.

---

## 4. Configuration Findings vs. Caspar Workflows

1. **Prompt bloat dominates CPU latency:** ZeroClaw's default `[tools] optional = ["*"]` injected thousands of prompt tokens (and caused `granite4:tiny-h` to spontaneously attempt calling `send_message_to_peer` on `discord.main` during an earlier test). Setting `optional = []` and `deferred_builtin_tools = true` is mandatory on CPU.
2. **Thinking mode is expensive on CPU and risky for strict JSON:** `qwen3.5:4b` and `qwen3.5:9b` generate reasoning tokens by default (`"reasoning": true` in `opencode.json`). At 5–9 tok/s, reasoning blocks add minutes per turn and can interfere with Caspar's strict Draft 2020-12 JSON schemas (`additionalProperties: false`).
3. **Context (`16384`) and OpenCode output cap (`4096`) are tight:** Caspar's larger jobs (`categorize_batch` with 50 `few_shot_examples[]` + 100+ transactions, or multi-page consolidated brokerage PDFs) can push against `16384` context, and OpenCode's `output: 4096` limit risks truncating large `categorize_batch` JSON arrays.
4. **ZeroClaw sandbox/path rules block Caspar scratch dirs:** `[risk_profiles.balanced]` sets `workspace_only = true` (default `/home/alan/.zeroclaw/data`) and lists `/tmp` and `/home` in `forbidden_paths`, which would block Proposal 1 (`--data-dir /tmp/caspar-eval`) unless adjusted.
5. **ZeroClaw daemon lock:** Running `zeroclaw service` locks `/home/alan/.zeroclaw/data`, preventing `zeroclaw agent` CLI runs unless the daemon is stopped first (or interaction goes through the web dashboard on port `42617`).

---

## 5. Architecture Trade-Offs & Conclusions

| Dimension | 1. Full Local Agent (`ZeroClaw`/`OpenCode`) | 2. Hybrid: Local CLI + `agy` (`Telemetry OFF`) + Raw Ollama Worker | 3. Local CLI + Redacted Outbox + `agy` (`Telemetry OFF`) |
| :--- | :---: | :---: | :---: |
| **PII Exposure Risk** | Lowest (zero cloud) | Low (`1-Redacted` Tier 2/3 in `agy`; Tier 1 & audit on-device) | Low–Moderate (`1-Redacted` `outbox/` in Tier B `agy`; depends on redaction + local pre-send check) |
| **Speed on Dell 7050** | Poor (30–60+ min per `caspar-ops` run) | Acceptable for unattended Tier 1 batch (5–15 min) | Fast (seconds–1 min) |
| **Tier 1 Accuracy (`extract`/`categorize`)** | Untested / likely mixed | Testable via Proposal 2 oracle | High |
| **Tier 2–3 Accuracy (`reconcile`/`onboard`)** | Weak | High (handled by `agy` on `outbox/`) | High |
| **Engineering Effort** | Medium (harness tuning) | Medium (thin raw-Ollama worker) | Low (uses existing `SPEC.md` §5.1 boundary) |

### Conclusions
- **Full local *agents* (`ZeroClaw` / `OpenCode`) are not practical for interactive `caspar-ops` on this CPU-only Dell 7050.** A 6–12 turn workflow with real PDF/CSV context on `qwen3.5:4b` or `9b` would take 30–60+ minutes per run, while smaller/faster models (`granite4:tiny-h`) are unlikely to meet reliability bars for multi-step CLI orchestration and trap handling.
- **Per [`PRIVACY.md`](PRIVACY.md), deterministic CLI commands run in the local terminal and only redacted `ai_jobs/outbox/` bundles enter `agy` (`Enable Telemetry = OFF`).** Paying ZeroClaw/OpenCode's 1.5–4 minute system-prompt tax per turn adds zero value when a thin script can call **raw Ollama `/api/chat`** directly with `think: false` and `format: <schema.json>`.
- **Raw local Ollama remains viable for targeted non-agentic sub-tasks** where there is no interactive tool loop and Caspar's deterministic `--dry-run` oracle (or a simple audit prompt) can grade output automatically.

---

## 6. Recommendations

1. **Use local CLI execution + Caspar's mandatory redaction (`SPEC.md` §5.1) + `agy` (`Enable Telemetry = OFF`) at the redacted `outbox/` boundary (Architecture 3, per [`PRIVACY.md`](PRIVACY.md)) as the primary workflow** for all AI jobs—requiring no external API keys or Cloud Billing.
2. **Add a local Ollama PII-leak audit gate before cloud handoff:** Run a lightweight local script calling raw Ollama (`qwen3.5:4b` or `granite4:tiny-h`, `think: false`) on redacted `ai_jobs/outbox/<job_id>.md` bundles to flag residual PII (names, addresses, check payees, employer names, memo lines, account fragments) that deterministic regex redaction missed before passing the bundle to `agy`. This reduces Tier B redaction risk without relying on a small local model for accounting math or schema authoring.
3. **Run [`TODO_LOCAL_AGENT_TEST.md`](TODO_LOCAL_AGENT_TEST.md) Proposal 2 (Synthetic Benchmark) against raw Ollama `/api/chat` before committing to local Tier 1 jobs:**
   - Test `granite4:tiny-h`, `qwen3.5:4b`, and `qwen3.5:9b` with `think: false` and JSON-schema constrained decoding (`format: schema.json`) on synthetic `extract_statement` and `categorize_batch` jobs (plus the PII-leak audit prompt).
   - If `qwen3.5:4b` or `9b` hits `>= 95%` `pass@2` within acceptable batch runtime, adopt **Architecture 2 (Hybrid Local Tier 1 Worker)** over the unchanged `outbox/` → `inbox/` JSON contract. Otherwise, stay on **Architecture 3 (`agy` with `Enable Telemetry = OFF` on `outbox/`) + the local PII-leak audit gate**.
4. **Hardware upgrade path (if 100% local execution becomes a hard requirement):** The current bottleneck is strictly CPU-only inference on the i5-7500T. Investigate adding a modest compatible GPU to the Dell 7050 (subject to chassis form factor, PCIe slot availability, and PSU wattage) or moving Ollama to a GPU-equipped host, which would improve `qwen3.5:9b` throughput by ~10–20× and reopen local agent viability.
