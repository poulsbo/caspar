# Caspar — Privacy & PII Policy

> **Document Status:** Authoritative Privacy Policy & Architecture Decision Record  
> **Role:** Defines Caspar's PII threat model, `agy`/Gemini data-handling realities, PII risk taxonomy, complete data-field classification, architecture decision, operational procedures, and implementation roadmap.  
> **Companion Docs:** Behavioral contracts live in [`SPEC.md`](SPEC.md); engineering rules in [`AGENTS.md`](AGENTS.md); project overview in [`README.md`](README.md); behavioral tests in [`TESTING.md`](TESTING.md).

---

## 1. Executive Summary

Caspar is currently blocked on a privacy contradiction: the codebase implements ~3,000 lines of mandatory, non-switchable two-pass PII redaction (`export-ai` / `onboard start` → `ai_jobs/outbox/`), yet the [`caspar-ops`](.agents/skills/caspar-ops/SKILL.md) skill permits cloud-backed Antigravity (`agy`) sessions to read raw CSVs, PDFs, and `config/*.yaml` directly while emitting unredacted account names, filenames, merchants, and balances to CLI `stdout`. Running cloud `agy` on a live household workspace **directly violates our Category 2 blocker** (actionable harm enablers).

**Opinionated Decision — Hardened Redacted-Outbox Boundary First; Optional Local Drop-In Later:**

1. **Never point cloud `agy` at your live household workspace (`<data-dir>` or `<statements_dir>`).** Reserve cloud `agy` strictly for **code development on synthetic repo fixtures** (and, if ever needed, isolated `1-Redacted` outbox files with telemetry off).
2. **Keep and surgically harden Caspar's existing deterministic redaction boundary (`SPEC.md` §5.1)**—adding a user-owned `config/privacy.yaml` blocklist (for addresses, employers, third-party contacts, and sensitive medical/legal terms), tighter Pass 2 regexes (contextual 4-digit card/account suffixes, routing/SSN patterns, street addresses), a local pre-send redaction audit summary, and a corrected `caspar-ops` skill.
3. **Unblock onboarding and monthly analyses immediately using Paid Gemini API / Google Cloud ToS on `1-Redacted` outbox bundles** (contractual no-training, no human review, pennies per month, frontier accuracy on hard onboarding regexes and qualitative reviews), optionally paired with a thin local runner that submits *only* `ai_jobs/outbox/` files so manual copy-paste is eliminated without exposing raw files.
4. **Do NOT wait on local models or a Two-Zone `caspar-prep` mirror to start loading statements.** Once live onboarding and monthly reporting are running, optionally evaluate a local model on the Dell machine **specifically for Tier 1 (`categorize_batch` first, then `extract_statement`)** over the exact same `outbox/` → `inbox/` JSON contract. Adopt it if it meets the deterministic quality bar; ignore it cleanly if it does not.

---

## 2. How Antigravity (`agy`) and Gemini Handle Data & PII

Privacy policy must match how the tools actually transmit, retain, and isolate data—not how we wish they behaved.

### 2.1 What Leaves the Machine in an Agentic Loop (`agy`)

When an `agy` session (Antigravity App, CLI, or IDE extension) runs against a cloud model, **every tool interaction enters the cloud model context**:

- Your prompts, active rules (`AGENTS.md`), and loaded skills (`SKILL.md`).
- **Every byte read by file tools** (`view_file`, search/grep results, directory listings).
- **Every byte printed to `stdout`/`stderr`** by shell commands (`caspar scan`, `caspar validate`, `caspar ingest --dry-run`, `caspar backtest`, `caspar report`).
- Tool arguments (including file paths containing OS usernames or institution/account filenames like `Chase8492_202610.csv`).

**Key consequence:** In a cloud-backed agent session that has access to the live workspace, **per-job `outbox/` redaction provides zero protection**. Reading one raw CSV, one `config/accounts.yaml`, one `ai_jobs/.redaction_maps/*.json`, or one unredacted `caspar scan` output sends unredacted PII directly over the wire.

### 2.2 Cloud & Local Trust Tiers

| Trust Tier | Product / Auth Configuration | Model Training? | Human Reviewers? | Server-Side Retention | Provider-Level Account Linkage | Suitable For |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier A — Consumer (Telemetry / Training ON)** | Personal `@gmail.com` in `agy` with `Enable Telemetry = ON`, or Consumer Gemini App / Free Gemini API with training ON. *(Includes paid consumer AI Pro/Ultra plans unless telemetry is turned OFF.)* | **Yes** (prompts, tool outputs, read files may train models / R&D) | **Yes** (subset reviewed; reviewed logs retained up to 3 years even if chat deleted) | Retained for training/history | Yes (Google Account) | **Synthetic repo code & tests ONLY.** Never real household data (not even `1-Redacted`). |
| **Tier B — Consumer (Telemetry OFF)** | Personal `@gmail.com` in `agy` with `Enable Telemetry = OFF` (Settings → Account or `/config`), or Consumer Gemini with training disabled. | **No** | **No** (except narrow abuse/security/legal cases) | **Not Zero Data Retention (ZDR):** operational/abuse logs retained up to ~30 days + chat history sync; subject to legal disclosure; settings can drift across clients/re-auth. | Yes (Google Account) | Acceptable fallback for **isolated `1-Redacted` outbox files only**; never Category 2 or `1-Clear`. |
| **Tier C — Commercial / Cloud ToS** | Paid **Gemini API** (Google AI Studio with Cloud Billing enabled), **Vertex AI**, or `agy` connected to a **Google Cloud Project** (Pay-As-You-Go / `AGY_ADC_AUTH` / Gemini Enterprise). | **No** (contractual Google Cloud / Paid API Terms; `agy` telemetry is always off) | **No** (except narrow legal/abuse handling) | Short-lived operational / implicit-caching retention unless Vertex AI ZDR is explicitly configured. | Cloud project / billing account | **Recommended cloud tier for `1-Redacted` outbox bundles** (onboarding, extraction, reconciliation, categorization, monthly review). Still NEVER Category 2. |
| **Tier D — Local Hardware** | Local inference on user-owned hardware (Ollama / llama.cpp / vLLM, or Antigravity SDK `LiteRTAgentConfig` / `LocalOpenAIAgentConfig`). | **No** | **No** | **Zero external transmission** (100% on-device) | None | Safe for **all categories** (including `1-Clear`, Category 3/4, and raw local statements); constrained solely by local model capability and hardware speed. |

### 2.3 Antigravity Workspace, Sandbox & Permission Realities

- **Prompt rules are not a security boundary:** Telling an agent in `SKILL.md` *"do not read `statements/` or `.redaction_maps/`"* is honor-system guidance, not isolation. One mistaken `rg` or debugging read leaks raw files into the cloud context.
- **CLI `auto` mode reads outside the workspace by default:** In Antigravity CLI `auto` mode (`v1.5.14+`), reading files outside the active workspace directory is permitted without prompting (and `Turbo` mode has no filesystem restrictions). Merely putting raw statements in `~/caspar-statements` while running `agy` in `~/poulsbo/caspar` is **not** a hard boundary by itself.
- **Enforcing a real boundary in `agy`:** Antigravity evaluates explicit permission rules in strict precedence **`Deny > Ask > Allow`**, where `Deny` overrides presets (including `auto`) and `read_file(/abs/path)` denies recursive read and write access to that subtree. Combining **separate directories** + explicit **`read_file` `Deny` rules** + **Terminal Sandbox (`Request Review` preset)** creates a strong local defense-in-depth barrier preventing code-development `agy` sessions from ever touching household data.

---

## 3. Task 1: PII Risk Categories

Your intuition about two primary categories captures the core distinction between *privacy exposure* and *actionable harm*. For personal finance processed by cloud LLMs, two additional, structurally distinct risk categories also matter because they explain how "redacted" data can still leak identity or harm non-consenting people.

### 3.1 The Four Risk Categories

| Category | Name | Definition | Concrete Caspar Examples | Policy Stance |
| :--- | :--- | :--- | :--- | :--- |
| **Category 1-Redacted** | De-identified Financial Data | Exact monetary amounts, dates, asset allocations, and generic national merchants bound **only** to opaque or pseudonymous tokens—with no direct link to real names, addresses, or real account identifiers. | `"ACCT_BROKERAGE_01 closing balance $412,380.19; -$142.30 at TRADER JOE'S; 250 shares VTI"` | **Acceptable** on Tier C (Commercial/Cloud ToS) or Tier B (Telemetry OFF) cloud endpoints; never Tier A (Telemetry ON). |
| **Category 1-Clear** | Attributed Private Financial Information | Exact private financial or behavioral facts **directly linked** to an identifiable person, household, real institution/account name, or real asset/life event—even if not directly usable to steal funds. | `"Alex Rivera holds $412,380.19 in Fidelity Brokerage; spent $1,840/mo on dining; net worth $1.42M"` | **Concerning — Avoid in Cloud.** Keep strictly local (Tier D / local CLI). Do not expose via cloud `agy` reads or CLI stdout. |
| **Category 2** | Actionable Harm / Exploitation Enablers | Credentials, secrets, government IDs, bank/card routing & account numbers, and **Knowledge-Based Authentication (KBA) / social-engineering bundles** that a bad actor can weaponize for account takeover, unauthorized ACH/card fraud, phishing, or identity theft. | Full account + routing numbers, full card numbers, SSN/TIN/EIN, DOB, PDF passwords, or a KBA bundle combining `full legal name + mailing address + phone/email + bank name + account last-4 + exact recent balance/txn`. | **HARD BLOCKER.** Must **NEVER** leave the local machine to any cloud model, API, web chat, or public repo—regardless of telemetry settings or cloud ToS. |
| **Category 3** | Quasi-Identifiers, Mosaic Re-Identification & Session Linkage | Fields that appear redacted or benign individually, but **uniquely fingerprint the household** when combined—silently collapsing `1-Redacted` back into `1-Clear` (or enriching Category 2 phishing). Includes **provider-level account linkage** (your authenticated Google Account already ties `MEMBER_01` to you at the provider layer). | Employer payroll strings (`DIRECT DEP ACME CORP`), custom 401(k) plan names, local utilities/schools/ferries/small-town merchants (`KITSAP PUD`, `POULSBO BAKERY`), property street addresses or vehicle VINs in `assets_liabilities.yaml`, and authenticated `@gmail.com` session identity. | **Mitigate actively.** Scrub high-signal household quasi-identifiers via `config/privacy.yaml` before export; eliminate human review/training via Tier C (or Tier B) so provider-level metadata is not exposed to trainers/reviewers. |
| **Category 4** | Third-Party & Sensitive-Domain PII | Personal data belonging to **non-consenting third parties** (children, relatives, landlords, contractors, Zelle/Venmo payees, financial advisors) and **high-sensitivity non-financial domains** (medical/mental health providers, legal counsel, political/religious affiliations) embedded in transaction descriptions, memos, or PDFs. | `"ZELLE TO MARIA GARCIA"`, `"CHECK #1042 JOHN SMITH"`, `"DR JONES PSYCHIATRY"`, `"SMITH FAMILY LAW"`, dependent child's school/camp name, advisor name/phone on brokerage PDFs. | **Elevated `1-Clear` / Collateral Harm Risk.** Scrub known contacts & sensitive keywords via `config/privacy.yaml` before cloud export; long-term best eliminated by running `categorize_batch` locally (Tier D). |

### 3.2 Exposure Vectors (How Data Actually Leaks in Caspar)

Risk categories describe *what* is exposed; exposure vectors describe *how* it escapes:

1. **Direct agent file reads (`view_file`, `rg`, `ls`)** into a cloud `agy` session.
2. **CLI `stdout`/`stderr`** captured by a cloud `agy` session (`scan`, `validate`, `ingest --dry-run`, `backtest`, `report` all print real member/account names, filenames, merchants, and balances).
3. **Filenames & OS paths** (`Chase8492_202610.csv`, `/Users/jdoe/finances/...`) embedded in `argv`, `ops_log.jsonl`, or error diagnostics.
4. **AI job export payloads (`ai_jobs/outbox/`)** when Pass 1/Pass 2 redaction misses an unconfigured identifier, address, employer, or third-party payee.
5. **Local redaction maps (`ai_jobs/.redaction_maps/`)**—the single highest-concentration PII artifact on disk (a Rosetta Stone mapping every token back to real names, account identifiers, emails, phones, and numerals).
6. **Git commits / cloud sync / backups** accidentally tracking `<data-dir>` or `<statements_dir>`.

---

## 4. Tasks 2 & 3: Caspar PII Field Inventory & Risk Classification

Every data store and I/O surface in Caspar (audited against [`SPEC.md`](SPEC.md) and [`src/caspar/models.py`](src/caspar/models.py)) is categorized below.

### 4.1 Raw Institution Statement Files (`<statements_dir>/<source_dir>/<YYYY>/`)

| Source / Field | Example Values | Primary Risk | Secondary Risk | Current `0065d9d` Protection | Policy Requirement |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **PDF passwords / encryption** | Locked bank PDF password | **Cat 2** | — | Rejected locally (`pdf_text.py`); never exported. | Keep strictly local; decrypt locally with `qpdf`. |
| **SSN / TIN / EIN / DOB** (rare; tax/retirement PDFs) | `123-45-6789` | **Cat 2** | — | Pass 2 catches `\d{3}-\d{2}-\d{4}` (`NUM_XX`); allowlist drops non-financial lines. | Never expose raw PDFs; extend Pass 2 for EIN (`\d{2}-\d{7}`) and `privacy.yaml` fragments. |
| **Full account numbers, routing numbers, full card numbers** | `Z12-345678`, `021000021`, `4111-xxxx-...` | **Cat 2** | Cat 1-Clear | Pass 1 redacts configured `account_identifiers` (flex separators); Pass 2 catches `6+` digits (`NUM_XX`). | Never expose raw CSVs/PDFs to cloud `agy`. Register in `accounts.yaml` / `privacy.yaml` + audit Pass 2 `NUM_XX` hits. |
| **Masked account / card last-4 suffixes** | `****8492`, `XXXX-8492`, `ending in 8492` | **Cat 2** (KBA component) | Cat 1-Clear | Pass 1 if configured; Pass 2 catches `****`/`XXXX` + 4 digits, but **misses** unmasked `"ending in 8492"` if unconfigured. | Add contextual 4-digit regex in Pass 2; register all suffixes in `accounts.yaml`. |
| **Full legal names, middle names/initials** (PDF headers, CSV banners, `card_member_column`) | `Jane M. Doe` | **Cat 2** (KBA bundle) | Cat 1-Clear | Pass 1 redacts configured `household.members` (incl. middle-name variants); allowlist drops salutations. **Misses** unconfigured joint holders/advisors in CSV banners. | Add unconfigured family/co-owner/advisor names to `config/privacy.yaml`. |
| **Home mailing address** (upright & 90°-rotated PDF margins, CSV headers) | `123 Oak St, Poulsbo, WA 98370` | **Cat 2** (KBA bundle) | Cat 3 (location) | `pdf_text.py` drops rotated chars + non-financial lines. **Gap:** addresses on financial lines or CSV banners are not redacted by Pass 1/2. | Register street/city/ZIP tokens in `config/privacy.yaml` + add street-address Pass 2 heuristic. |
| **Emails & phone numbers** (PDFs, CSV descriptions) | `jane@example.com`, `206-555-0199` | **Cat 2** (KBA / phishing) | Cat 4 (advisor) | Pass 2 redacts (`EMAIL_XX`, `PHONE_XX`). | Keep Pass 2 + warn locally on hits. |
| **Statement filenames** | `Chase8492_Activity_202610.csv` | **Cat 2** / **Cat 1-Clear** | Cat 3 | `onboard start` runs `redact_text` on `redacted_filename_hint`; `extract` uses opaque `pair_id`. **Gap:** `scan`/`ingest` stdout & `ops_log.jsonl` print raw filenames. | Keep raw filenames strictly local (never pass to cloud `agy`); ensure `onboard start` strips institution/account hints cleanly. |
| **`raw_description` — Generic national merchants** | `TRADER JOE'S #123`, `COSTCO WHSE`, `AMAZON.COM` | **Cat 1-Redacted** (when tokenized) | Cat 3 (store # / city) | Preserved intentionally for categorization. | Acceptable in `1-Redacted` Tier C/B `outbox/`; optionally keep 100% local via Tier D `categorize_batch`. |
| **`raw_description` — Employer payroll & local utilities/town** | `DIRECT DEP ACME CORP PAYROLL`, `KITSAP PUD` | **Cat 3** | Cat 1-Clear | **Not redacted today.** | Add employer & high-signal local identifiers to `config/privacy.yaml` (`EMPLOYER_XX`). |
| **`raw_description` — P2P payees, checks, medical/legal/sensitive** | `ZELLE TO MARIA GARCIA`, `DR SMITH PSYCHIATRY`, `JONES LAW` | **Cat 4** | Cat 1-Clear / Cat 3 | **Not redacted today** (unless email/phone/long ID embedded). | Add recurring personal contacts & sensitive provider terms to `config/privacy.yaml`; primary motivation for optional Tier D local `categorize_batch`. |
| **Balances, amounts, totals, statement dates, holdings qty/price/value** | `$412,380.19`, `2026-10-31`, `250 VTI` | **Cat 1-Redacted** (tokenized) / **Cat 1-Clear** (with identity) | Cat 2 (only if bundled with KBA identity) | Preserved intentionally for exact reconciliation & analysis. | Acceptable in `1-Redacted` Tier C/B `outbox/` once identity & KBA fields are stripped. |
| **Holdings names — Public tickers vs. Employer 401(k) plans** | `VTI` (public) vs. `ACME CORP 401K TRUST` (employer) | **Cat 1-Redacted** (public) / **Cat 3** (employer plan) | — | Public tickers preserved; employer plan names **not redacted today**. | Add employer/plan name to `config/privacy.yaml`. |

### 4.2 Workspace Configuration (`~/.config/caspar.yaml` & `<data-dir>/config/*.yaml`)

| Config File & Fields | Primary Risk | Secondary Risk | Current `0065d9d` Protection | Policy Requirement |
| :--- | :--- | :--- | :--- | :--- |
| **`~/.config/caspar.yaml`** (`data_dir`, `statements_dir`) | **Cat 3** (OS username / paths) | Cat 1-Clear | Local only; never exported. | Never read by cloud `agy`. |
| **`config/household.yaml`** (`members[].member_id`, `members[].name`, `role`) | **Cat 1-Clear** | Cat 2 (KBA name) | Pass 1 tokenizes to `MEMBER_XX` in `outbox/`. | Never read by cloud `agy`. |
| **`config/accounts.yaml`** (`account_identifiers[]`) | **Cat 2** (real account/card #s) | Cat 1-Clear | Pass 1 tokenizes to `ACCT_*` in `outbox/`. | **Strict local-only secret.** Never read by cloud `agy`; never committed to public repos. |
| **`config/accounts.yaml`** (`name`, `institution`, `account_id`, `source_dir`, `ownership`) | **Cat 1-Clear** | Cat 2 (bank + identity KBA) | Pass 1 tokenizes to `ACCT_*` in `outbox/`. | Never read by cloud `agy`. |
| **`config/assets_liabilities.yaml`** (`name`, `valuations[].value`, `notes`) | **Cat 1-Clear** | **Cat 3** (home address / vehicle / lender) / **Cat 4** (private lender name) | Pass 1 tokenizes `entry_id` & `name` to `ASSET_XX` / `LIABILITY_XX`. `notes` not exported today. | Never read by cloud `agy`; avoid putting VINs/street addresses in `name` or add to `privacy.yaml`. |
| **`config/rules.yaml`** (`pattern`, `notes`, `expected_amount_min/max`) | **Cat 1-Clear** / **Cat 3** / **Cat 4** | — | Active `pattern` redacted via Pass 1+2 in `categorize` `outbox/`. | Never read by cloud `agy`; `privacy.yaml` will also scrub employer/contact patterns exported to `categorize`. |
| **`config/overrides.yaml`** (`notes`, `override_category_id`, `override_member_ids`) | **Cat 1-Clear** / **Cat 4** | Cat 3 | `notes` not exported; classifications inform redacted `few_shot_examples[]`. | Never read by cloud `agy`. |
| **`config/life_events.yaml`** (`title`, `event_date`, `notes`) | **Cat 1-Clear** / **Cat 3** / **Cat 4** | — | `title` passed through `redact_text` in `review` `outbox/`. | Never read by cloud `agy`; keep `title` generic (e.g. `"Primary Home Purchase"`, not street address). |
| **`config/csv_profiles/*.yaml`** (`filename_patterns`, regexes, `source_dir`) | **Cat 1-Clear** (institution) | **Cat 2** (if account suffix put in `filename_patterns`) | Local config. | Avoid hardcoding real account numbers in `filename_patterns`; prefer generic patterns scoped by `source_dir`. |
| **`config/categories.yaml`, `config/fx_rates.yaml`** | **Low / Non-PII** | Cat 4 (only if custom category reveals medical/legal condition) | Exported cleanly. | Safe; avoid overly sensitive custom category names. |
| **`config/privacy.yaml`** *(Proposed Stage 1)* | **Cat 2 / Cat 3 / Cat 4** (concentrated blocklist) | — | Does not exist yet. | **Strict local-only secret.** Consumed solely by local Pass 1 redactor; NEVER exported or read by cloud `agy`. |

### 4.3 Ledger, Logs, AI Job Artifacts & Outputs

| Artifact / Surface | Primary Risk | Secondary Risk | Current `0065d9d` Protection | Policy Requirement |
| :--- | :--- | :--- | :--- | :--- |
| **`ledger/caspar.db`** & **`export-csv` backups** | **Cat 1-Clear** | Cat 3 / Cat 4 (`raw_description`, `source_file`, `monthly_reviews`) | Local SQLite only. | Never read or queried by cloud `agy`. |
| **`ai_jobs/.redaction_maps/<job_id>.json`** | **Cat 2** (concentrated Rosetta Stone: `account_identifiers`, emails, phones, `NUM_XX`, member/account names, file paths) | Cat 1-Clear | Excluded from exported bundles; stored locally. | **Highest-sensitivity generated file.** Never read by cloud `agy`; always `.gitignore`d even in private config repos. |
| **`ai_jobs/outbox/<job_id>.md\|.zip`** | **Cat 1-Redacted** | Residual Cat 3/4 (unconfigured employers/payees/addresses) | Mandatory two-pass redaction + PDF upright/allowlist filter. | **The ONLY artifact permitted to cross to a cloud AI (Tier C or Tier B)**—and only after Stage 1 hardening + local audit check. |
| **`ai_jobs/inbox/` & `ai_jobs/applied/`** | **Cat 1-Redacted** | Residual echo of outbox text | Tokenized JSON only. | Safe as `1-Redacted`; verify no raw PII echoed on local review. |
| **`ops_log.jsonl`** | **Cat 1-Clear** | **Cat 2 / Cat 3** (raw filenames & CLI `argv` flags like `--notes`, `--name`, `--title`) | Local append-only provenance log. | Never read by cloud `agy`; keep sensitive identifiers out of mutating CLI `argv` where possible. |
| **`reports/*.md`** & **CLI `stdout`/`stderr`** | **Cat 1-Clear** | Cat 3 / Cat 4 (flagged transactions, institution/member names, full net worth) | Local terminal & local Markdown files only. | **Strictly local.** Never run live-workspace CLI commands inside a cloud `agy` session. |

---

## 5. Task 4: Opinionated Recommendation & Architecture Decision

### 5.1 Honest Assessment of Local Models for Caspar

Before choosing an architecture, we must be realistic about what local open-weight models (e.g., 14B–32B class models such as Gemma 4 26B A4B, Qwen 2.5/3, or Llama 3.3 running on a Dell workstation via Ollama, llama.cpp, vLLM, or Antigravity SDK `LocalOpenAIAgentConfig`) can and cannot do reliably for Caspar:

- **Where local models CAN work well (Tier 1 — High Volume, Constrained Output, Hard Oracle):**
  - **`categorize_batch`:** Classifying uncategorized merchants into a closed list of ~15 categories with 50 post-override `few_shot_examples[]` and JSON-schema constrained decoding. Errors are non-destructive (overrides are never clobbered; `< 0.75` confidence is flagged in Needs Attention). **This is also the single highest-privacy-leverage job** because it sees the long tail of `raw_description` strings (Category 3 employers/localities and Category 4 P2P/medical/legal payees).
  - **`extract_statement`:** Extracting 4–6 dates/balances from 1–2 pages of allowlist-filtered summary text into strict JSON. Protected by Caspar's hard verbatim PDF text-layer grounding and `$0.01` arithmetic reconciliation oracle (`pass@2` with deterministic error feedback).
- **Where local models STRUGGLE or have poor ROI:**
  - **`onboard_account` (Tier 3):** Authoring fragile multi-section CSV regexes (`header_row_pattern`, `stop_row_pattern`, `table_section`, `date_extract_regex`, `transfer_row_patterns`) across messy real-world bank exports. This is the hardest job, happens rarely (only once per new account), and is **literally the first step required to unblock Caspar today**.
  - **`reconcile_statement` & `monthly_review` (Tier 2):** Multi-cause reconciliation debugging and high-signal executive narrative synthesis strongly favor frontier cloud models and happen infrequently.
  - **Multi-turn agentic CLI orchestration (`caspar-ops`):** Smaller local models struggle with long multi-turn tool trajectories, flag accuracy, reading verbose CLI diagnostics, and consistently obeying `--dry-run` / confirmation guardrails without looping.

**Conclusion on local models:** Treating a full local-model + local-agent stack as a prerequisite blocks onboarding for weeks on the exact task (`onboard_account`) where local models are weakest. Conversely, treating local models as an **optional, drop-in Tier 1 backend behind Caspar's existing JSON contract** captures nearly all of their privacy upside with zero schedule risk.

### 5.2 Comparison of Architecture Options

| Architecture Option | Cat 2 Blocker Safe? | Cat 1-Clear Protected? | Cat 3/4 Protected? | Time to Unblock Onboarding | Code Complexity | Local Model Synergy | Verdict |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **1. Status Quo (`0065d9d` + cloud `agy` on live workspace)** | **NO (Fails)** | **NO** | **NO** | Immediate (unsafe) | High (redaction theater) | Poor | **Reject** — violates Category 2 blocker. |
| **2. Pure Option B (Drop redaction; use cloud `agy` w/ Telemetry OFF or GCP ToS)** | **NO (Fails)** | **NO** | **NO** | 1–2 days | Lowest | None | **Reject** — raw account/routing numbers, addresses, and KBA bundles still leave the machine to cloud servers (not ZDR; config-drift risk). |
| **3. Strict-Privacy Cloud `agy` Inside Live Workspace (Skill-only prohibition)** | **NO (False security)** | **NO** (CLI stdout leaks) | **NO** | Immediate (unsafe) | High | Poor | **Reject** — skill rules are not a sandbox; `scan`/`ingest`/`report` stdout leaks `1-Clear` anyway. |
| **4. Wait for 100% Local Model + Local Agent Stack First** | **Yes** | **Yes** | **Yes** | **Weeks** (blocked on eval/tuning + hard onboarding) | Medium | Full | **Reject as Day-1 gate** — stalls real usage on the hardest task for local models. |
| **5. Two-Zone Physical Sanitized Mirror (`caspar-prep` + drop per-job redaction)** | **Yes** | **Yes** (inside clean zone) | Partial (via `pii_vault.yaml`) | **2–4 weeks** (new subsystem, `.pdf.txt`, `caspar-unmask`, `txn_id` migration) | Medium-High (new boundary + core rewrite) | Neutral | **Defer** — solves a problem (interactive cloud `agy` over live ledger) you do not need in order to start onboarding and receiving analyses. |
| **6. RECOMMENDED: Hardened Redacted-Outbox Boundary + Local CLI + Tier C Cloud API (Optional Tier 1 Local Drop-In)** | **YES (Hard zero)** | **YES (Hard zero in cloud)** | **Strong** (`privacy.yaml` + no-training Tier C + optional local Tier 1) | **1–2 days** (surgical hardening of existing code) | **Low delta** (reuses tested `SPEC.md` §5.1 core) | **Ideal** (drop-in for Tier 1; safely ignorable) | **ADOPT** |

### 5.3 The Recommended Architecture (Decision)

Adopt **Option 6 — Hardened Redacted-Outbox Boundary + Local-First CLI + Commercial Cloud Solver (with Optional Local Tier 1 Drop-In)**:

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ LOCAL TRUST ZONE (User's Machine — ZERO cloud agy access)               │
│                                                                         │
│  <statements_dir>/   <data-dir>/config/ (incl. privacy.yaml)            │
│  <data-dir>/ledger/caspar.db   ai_jobs/.redaction_maps/   reports/*.md  │
│                                                                         │
│  User runs Caspar CLI locally:                                          │
│    validate · scan · onboard start/finish · ingest · export-ai ·        │
│    import-ai · backtest · report                                        │
└───────────────────────────┬──────────────────────────▲──────────────────┘
                            │                          │
              ONLY 1-Redacted outbox/           Strict JSON (tokens only)
              (Pass 1 + privacy.yaml            validated by schema.json,
               + Pass 2 + PDF allowlist         verbatim PDF grounding, &
               + local audit summary)           exact Decimal math
                            │                          │
                            ▼                          │
┌─────────────────────────────────────────────────────────────────────────┐
│ STATELESS AI SOLVER (Never sees live workspace, raw files, or maps)     │
│                                                                         │
│  • Phase 1 (Now): Paid Gemini API / Google Cloud ToS (Tier C)           │
│    — All 5 jobs; zero training, zero human review; pennies/month.       │
│    — Solved via thin local runner script OR manual paste (Telemetry OFF)│
│                                                                         │
│  • Phase 2 (Optional): Local Dell Model (Tier D, OpenAI-compatible)     │
│    — Drop-in for Tier 1 (categorize_batch first, then extract_statement)│
│    — Keep if it clears deterministic bar; ignore cleanly if it doesn't. │
└─────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────┐
│ SEPARATE CODE-DEV ZONE (Cloud agy permitted — Synthetic Fixtures ONLY)  │
│  poulsbo/caspar/ repo  (agy Deny rules block <data-dir> & <statements>) │
└─────────────────────────────────────────────────────────────────────────┘
```

### 5.4 Workflow × Execution Tier Matrix

| Workflow | Frequency | Cloud Exposure | Phase 1 (Unblock Now) | Phase 2 (Optional Dell Upgrade) |
| :--- | :--- | :--- | :--- | :--- |
| Deterministic CLI (`validate`, `scan`, `ingest`, `backtest`, `report`, `rule`, `override`, `payment-link`) | Every run | **None** | Local terminal | Local terminal (no LLM needed) |
| `onboard_account` (Tier 3) | Rare (new account) | `1-Redacted` sample | **Tier C Paid Gemini API** | Stay on Tier C (ignore local) |
| `reconcile_statement` (Tier 2) | Occasional | `1-Redacted` mismatch | **Tier C Paid Gemini API** | Stay on Tier C (ignore local) |
| `monthly_review` (Tier 2) | Monthly | `1-Redacted` summary | **Tier C Paid Gemini API** | Stay on Tier C (ignore local) |
| `extract_statement` (Tier 1) | Monthly | `1-Redacted` PDF summary | **Tier C Paid Gemini API** | Optional **Tier D Local** if `>= 95%` pass@2 |
| `categorize_batch` (Tier 1) | Monthly (shrinks via rules) | `1-Redacted` unmatched txns | **Tier C Paid Gemini API** + aggressive `caspar rule add` | **Primary Tier D Local target** (keeps all `raw_description` on-device) |
| Caspar software development | As needed | Synthetic fixtures only | **Cloud `agy`** on `poulsbo/caspar` | Same |

### 5.5 Why Not Rip Out Per-Job Redaction or Build `caspar-prep` Now?

- **Preserves native local ergonomics:** `ledger/caspar.db`, `config/*.yaml`, and `reports/*.md` remain natively human-readable with real household names and unmodified institution source files—no `caspar-unmask` post-processor and no retroactive `txn_id` migration when a new PII literal is discovered.
- **Zero-wait path to real analyses:** Caspar's deterministic 5-section Markdown report (`caspar report`) + redacted qualitative `monthly_review` already deliver complete balance-sheet, holdings, cash-flow, anomaly, and narrative analyses without needing cloud `agy` inside the live workspace.
- **Revisit trigger for Two-Zone `caspar-prep`:** Only reconsider `TODO_PII.md`'s Two-Zone Sanitized Mirror if, after running real monthly closes, local CLI orchestration feels too manual **and** local agents prove unable to drive `caspar-ops` on-device.

---

## 6. Operational Best Practices, Procedures & Guardrails

### 6.1 One-Time Operator Setup Checklist (Mandatory Before Loading Real Data)

1. **Physical Directory Separation:**
   - Code repo: e.g. `~/src/caspar` (or `~/poulsbo/caspar`) — synthetic fixtures only.
   - Live household data: e.g. `~/finance/caspar-data` and `~/finance/caspar-statements` — completely outside the code repo.
2. **Antigravity (`agy`) Permission Guardrails:**
   - Configure explicit **`Deny`** rules in Antigravity Permissions blocking recursive access to your live directories:
     - `read_file(/abs/path/to/caspar-data)`
     - `read_file(/abs/path/to/caspar-statements)`
     - `read_file(/abs/path/to/.config/caspar.yaml)`
   - Because Antigravity enforces **`Deny > Ask > Allow`** and `Deny read` implies `Deny write`, this blocks accidental reads even if `agy` is in `auto` mode.
   - Set **`Enable Telemetry = OFF`** across all Antigravity surfaces (App: `Settings > Account > Enable Telemetry`; CLI: `/config` → `Enable Telemetry = off`) as defense-in-depth.
3. **Provision a Tier C Cloud Solver Endpoint:**
   - Create a Google Cloud Billing-linked **Paid Gemini API** key (Google AI Studio Paid Services terms: no training, no human review) or Vertex AI endpoint. At household scale (~10–30 jobs/month), expected cost is well under \$1/month.
4. **Git & Backup Hygiene:**
   - Never copy real statements, logs, or configs into the `poulsbo/caspar` repo.
   - If you back up `<data-dir>/config/` in a separate private Git repo, strictly `.gitignore` `ai_jobs/.redaction_maps/`, `ai_jobs/outbox/`, `statements/`, and `reports/` (or keep full backups encrypted at rest, e.g., restic/age/FileVault/LUKS).
5. **Seed `config/privacy.yaml` *(once Stage 1 ships)*:**
   - Populate street address fragments, employer name(s), custom 401(k) plan names, unconfigured family/advisor/landlord names, and any sensitive medical/legal provider keywords before running your first `onboard start` or `export-ai`.

### 6.2 Safe Day-to-Day Operating Procedure

1. **Triage locally in your own terminal (not cloud `agy`):**
   ```bash
   uv run caspar validate
   uv run caspar --verbose scan
   ```
2. **Export redacted AI job locally:**
   ```bash
   uv run caspar onboard start ...        # or: uv run caspar export-ai extract|categorize|reconcile|review ...
   ```
3. **Pre-Send Audit Gate (10-second check):**
   - Review Caspar's printed Pass 1 / Pass 2 redaction summary. If unexpected `NUM_XX`, `EMAIL_XX`, or `PHONE_XX` hits appear (especially during onboarding), verify whether a missing account identifier or `privacy.yaml` entry should be added first.
   - Eyeball `ai_jobs/outbox/<job_id>.md` (it is small—typically 1–3 pages of filtered text) to verify zero Category 2 data survived.
4. **Solve via Stateless Tier C (Paid API) or Tier D (Local Model):**
   - Pass **only** `ai_jobs/outbox/<job_id>.md` (or `.zip` contents) to the stateless solver, writing JSON output to `ai_jobs/inbox/<job_id>.json`.
   - Never paste raw CSV rows, raw PDF text, or CLI error traces containing real account names/numbers into cloud chat to "help it debug." If a job fails `--dry-run`, share only the redacted diagnostic or re-export via `export-ai reconcile`.
5. **Verify locally with `--dry-run`, confirm, commit, and backtest:**
   ```bash
   uv run caspar import-ai ai_jobs/inbox/<job_id>.json --dry-run
   uv run caspar import-ai ai_jobs/inbox/<job_id>.json
   uv run caspar report --month YYYY-MM
   ```
6. **Shrink future AI exposure over time:**
   - After each `categorize` import, graduate recurring `proposed_rules[]` into `config/rules.yaml` via `caspar rule add ...` so fewer transactions ever need AI categorization in future months.

### 6.3 Incident Response (If PII Accidentally Leaks)

- **If Category 2 leaks to Tier A (Telemetry ON):** Immediately rotate/freeze any exposed credentials or compromised payment instruments (not typically present in bank statements, except full routing+account or card numbers if exposed alongside KBA); turn `Enable Telemetry = OFF`; request deletion via `antigravity-support@google.com` / Google Account activity deletion; update `config/privacy.yaml` / `accounts.yaml` and add a regression test in `tests/test_cli_flows.py`.
- **If Category 3 or 4 leaks into `outbox/`:** Add the missed literal to `config/privacy.yaml` before the next export (no ledger rebuild required because historical `txn_id`s are unaffected).

---

## 7. Implementation Roadmap (Next Steps to Unblock Onboarding)

Per [`AGENTS.md`](AGENTS.md), every behavioral change below starts in [`SPEC.md`](SPEC.md) first, then propagates to `src/`, `tests/`, and [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md).

### Stage 0 — Immediate Operational Setup (Today, 0 Code Changes)
- [ ] Ratify this policy (`PRIVACY.md`).
- [ ] Configure Antigravity `Deny` rules for your real `<data-dir>` and `<statements_dir>`, and set `Enable Telemetry = OFF`.
- [ ] Provision a Paid Gemini API key (or GCP project) for Tier C outbox solving.

### Stage 1 — Targeted Privacy Hardening PR (1–2 Days; **Unblocks Real Onboarding & Analyses**)
1. **`config/privacy.yaml` (Optional User PII Blocklist in `SPEC.md` §3.2 & §5.1):**
   - Add a validated optional YAML config (`addresses`, `employers`, `contacts`, `sensitive_terms`, `extra_identifiers`) folded into Pass 1 tokenization (`ADDR_XX`, `EMPLOYER_XX`, `PERSON_XX`, `SENSITIVE_XX`, `ID_XX`), strictly excluded from all exported bundles.
2. **Hardened Pass 2 Patterns (`src/caspar/redaction.py`):**
   - Add contextual 4-digit account/card suffix matching (`ending in 8492`, `card #8492`, `acct 8492`), EIN (`\d{2}-\d{7}`), and conservative street-address / `STATE ZIP` heuristics for CSV banners and transaction descriptions.
3. **Pre-Send Local Redaction Audit Summary:**
   - Have `onboard start` and `export-ai` print Pass 1 / Pass 2 token counts locally and emit an explicit warning whenever Pass 2 catches unrecognized numerals/emails/phones so operators catch missing `account_identifiers` or `privacy.yaml` entries before sending.
4. **Update [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md):**
   - Remove the blanket permission for cloud agents to read raw statements/configs. Define strict separation between **Local-Only Operator** and **Stateless Redacted-Outbox Solver** (referencing `PRIVACY.md`).
5. **Optional Stateless Outbox Runner (Eliminates Copy-Paste Friction):**
   - Add a small, strictly opt-in helper (outside Caspar's mandatory offline core, preserving `SPEC.md` §1.4's zero-required-API-keys guarantee) that reads *only* `ai_jobs/outbox/<job_id>.zip|.md`, calls either a Tier C Paid Gemini API endpoint or a Tier D local OpenAI-compatible server with `schema.json` structured output, and writes `ai_jobs/inbox/<job_id>.json`.

> **Milestone after Stage 1:** Begin onboarding real household accounts, loading historical statements, promoting rules, and generating monthly reports and qualitative reviews with **zero Category 2** and **zero Category 1-Clear** exposure.

### Stage 2 — Optional Local-Model Evaluation on Dell (Non-Blocking)
- Run the zero-PII synthetic benchmark and local historical replay from [`TODO_LOCAL_AGENT_TEST.md`](TODO_LOCAL_AGENT_TEST.md), scoped strictly to **Tier 1 (`categorize_batch` first, then `extract_statement`)** via the stateless outbox runner.
- **Go / No-Go:** If the Dell model clears `>= 95%` pass@2 on `extract_statement` and hits strong categorization agreement with calibrated `< 0.75` flags, switch Tier 1 to local (`--backend local`); otherwise leave all jobs on Tier C Paid Gemini API and ignore local models.

### Stage 3 — Deferred / Orthogonal Improvements
- **Ledger rebuild & plain-text local anchor cache:** Tracked in [`TODO_PII.md`](TODO_PII.md) (orthogonal durability improvement; does not require weakening redaction).
- **Operational telemetry (`caspar doctor` / `--json`):** Tracked in [`TODO_TELEMETRY.md`](TODO_TELEMETRY.md), bound by this policy's PII taxonomy so any persisted telemetry remains strictly free of Categories 1–4.
- **Two-Zone `caspar-prep` mirror:** Deferred indefinitely unless post-onboarding operational friction justifies building it.
