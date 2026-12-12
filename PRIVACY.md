# Caspar — Privacy & PII Policy

> **Document Status:** Authoritative Privacy Policy & Threat Model  
> **Role:** Defines Caspar's PII threat model, `agy` / LLM data-handling realities, PII risk taxonomy, workspace data-field classification, privacy boundary architecture, and operator guardrails.  
> **Companion Docs:** Behavioral contracts live in [`SPEC.md`](SPEC.md); step-by-step operational procedures in [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md); engineering rules in [`AGENTS.md`](AGENTS.md); optional local-model benchmarks in [`LOCAL_AGENT.md`](LOCAL_AGENT.md); project overview in [`README.md`](README.md); behavioral tests in [`TESTING.md`](TESTING.md).

---

## 1. Executive Summary

Caspar is a local-first household personal finance CLI that keeps raw statements, household configuration, the SQLite ledger, and reports on the operator's machine while supporting optional AI batch jobs (`onboard_account`, `extract_statement`, `categorize_batch`, `reconcile_statement`, `monthly_review`) across a mandatory, non-switchable PII-redacted outbox boundary (`SPEC.md` §5.1).

**Privacy & Execution Model:**

1. **Keep the live household workspace strictly local.** Run all deterministic CLI commands (`doctor`, `scan`, `onboard start`/`finish`, `ingest`, `export-ai`, `import-ai`, `backtest`, `report`, and config helpers) locally—never pointing a cloud `agy` session at `<data-dir>`, `<statements_dir>`, or `$XDG_STATE_HOME/caspar/`.
2. **Enforce Caspar's redacted-outbox boundary.** Only `1-Redacted` bundles written to `ai_jobs/outbox/` (after mandatory two-pass tokenization and PDF upright/allowlist filtering) cross to cloud AI, and every returned JSON payload is validated locally against its JSON schema, verbatim PDF text-layer grounding, and exact `Decimal` arithmetic before any write.
3. **Solve redacted outbox bundles using `agy` with `Enable Telemetry = OFF` (Tier B).** Caspar requires **no** external LLM API keys or Google Cloud Billing setup. Using `agy` with telemetry disabled eliminates model training and routine human review while consciously accepting Tier B's consumer-account compromise (provider-level Google Account linkage, non-ZDR ~30-day operational/abuse retention and chat history sync, and the need to guard against client settings drift).
4. **Minimize residual exposure operationally and reserve code-dev `agy` for synthetic fixtures.** Register all account identifiers, prefer the zero-AI manual paired fast path when summary figures are already known, handle sensitive payees locally via rules/overrides before exporting categorization batches, audit `outbox/` before sending, and enforce Antigravity `Deny` rules separating code development on `poulsbo/caspar` from live household directories and local telemetry logs.

---

## 2. How Antigravity (`agy`) and LLMs Handle Data & PII

Privacy policy must match how agentic and inference tools actually transmit, retain, and isolate data.

### 2.1 What Leaves the Machine in an Agentic Loop (`agy`)

When an `agy` session (Antigravity App, CLI, or IDE extension) runs against a cloud model, **every tool interaction enters the cloud model context**:

- Operator prompts, active rules (`AGENTS.md`), and loaded skills (`SKILL.md`).
- **Every byte read by file tools** (`view_file`, search/grep results, directory listings).
- **Every byte printed to `stdout`/`stderr`** by shell commands (`caspar doctor`, `caspar scan`, `caspar ingest --dry-run`, `caspar backtest`, `caspar report`).
- Tool arguments (including file paths containing OS usernames or institution/account filenames like `Chase8492_202610.csv`).

**Key consequence:** In a cloud-backed agent session that can read the live workspace or execute live CLI commands, per-job `outbox/` redaction provides zero protection. Reading one raw CSV, one `config/accounts.yaml`, one `ai_jobs/.redaction_maps/*.json`, or one unredacted `caspar scan` output sends raw PII directly over the wire.

### 2.2 Cloud & Local Trust Tiers

| Trust Tier | Product / Auth Configuration | Model Training? | Human Reviewers? | Server-Side Retention | Provider-Level Account Linkage | Caspar Policy Stance |
| :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| **Tier A — Consumer (Telemetry / Training ON)** | Personal `@gmail.com` in `agy` with `Enable Telemetry = ON`, or Consumer Gemini App / Free Gemini API with training ON. *(Includes consumer AI Pro/Ultra plans unless telemetry is turned OFF.)* | **Yes** (prompts, tool outputs, read files may train models / R&D) | **Yes** (subset reviewed; reviewed logs retained up to 3 years even if chat deleted) | Retained for training/history | Yes (Google Account) | **Synthetic repo code & tests ONLY.** Never real household data (not even `1-Redacted`). |
| **Tier B — Consumer (`agy` with Telemetry OFF)** *(Adopted Cloud Tier)* | Personal `@gmail.com` in `agy` with `Enable Telemetry = OFF` (App Settings → Account and CLI `/config`), or consumer chat with training disabled. | **No** | **No** (except narrow abuse/security/legal cases) | **Not Zero Data Retention (ZDR):** operational/abuse logs retained up to ~30 days + chat history sync; subject to legal disclosure; settings can drift across clients or re-auth. | Yes (Google Account) | **Adopted cloud tier for `1-Redacted` outbox bundles.** Requires zero API keys or Cloud Billing; operator explicitly accepts Tier B's non-ZDR & account-linkage compromise. Never Category 2 or `1-Clear`. |
| **Tier C — Commercial / Cloud ToS** *(Optional Upgrade)* | Paid Gemini API (Google AI Studio with Cloud Billing), Vertex AI, or `agy` connected to a Google Cloud Project (`AGY_ADC_AUTH` / Gemini Enterprise). | **No** (contractual Cloud / Paid API Terms; `agy` telemetry off) | **No** (except narrow legal/abuse handling) | Short-lived operational / implicit-caching retention unless Vertex AI ZDR is explicitly configured. | Cloud project / billing account | **Optional higher-isolation alternative** for `1-Redacted` outbox bundles if contractual separation from a consumer Google Account is desired; never required by Caspar. Still NEVER Category 2. |
| **Tier D — Local Hardware** *(Optional On-Device)* | Local inference on user-owned hardware (Ollama / llama.cpp / vLLM). | **No** | **No** | **Zero external transmission** (100% on-device) | None | Safe for **all categories** (including `1-Clear`, Category 3/4, and raw local files); constrained solely by local hardware throughput and model accuracy. |

### 2.3 Accepted Privacy Compromise of Tier B (`agy` with Telemetry OFF)

Using `agy` with `Enable Telemetry = OFF` (Tier B) avoids provisioning external API keys or a Google Cloud Billing account while retaining frontier model accuracy across all five AI job types. In exchange, the operator explicitly accepts four bounded compromises—and mitigates each through Caspar's redaction boundary and operational guardrails:

1. **Provider-level account linkage:** The authenticated Google Account ties `1-Redacted` job sessions to the operator at the provider layer, even when member names and account names are tokenized inside the payload.
2. **No Zero Data Retention (ZDR):** Short-term operational/abuse logs (~30 days) and synced chat history remain subject to provider retention and legal disclosure rules.
3. **No contractual enterprise DPA / Cloud ToS:** Protections rest on consumer telemetry settings rather than commercial Google Cloud terms.
4. **Settings-drift risk:** Switching surfaces (App, CLI, IDE) or re-authenticating can reset telemetry state, making periodic verification of `Enable Telemetry = OFF` mandatory before solving household bundles.

Because of these compromises, Caspar treats **Category 2** data as a hard local-only boundary and keeps **Category 1-Clear** data strictly out of cloud `agy` context.

### 2.4 Antigravity Workspace, Sandbox & Permission Realities

- **Prompt rules are not a security boundary:** Telling a cloud agent in a prompt or skill *"do not read `statements/` or `.redaction_maps/`"* is honor-system guidance, not isolation. One mistaken search or debugging read leaks raw files into cloud context.
- **CLI `auto` mode reads outside the workspace by default:** Antigravity CLI `auto` mode permits reading files outside the active workspace without prompting (and `Turbo` mode removes filesystem restrictions). Separate directories alone do not isolate live household data from a code-development session.
- **Enforcing a real boundary in `agy`:** Antigravity evaluates explicit permission rules in strict precedence **`Deny > Ask > Allow`**, where `Deny` overrides presets (including `auto`) and `read_file(/abs/path)` denies recursive read and write access to that subtree. Combining **separate directories** + explicit **`read_file` `Deny` rules** + **Terminal Sandbox (`Request Review`)** creates a strong local defense-in-depth barrier.

---

## 3. PII Risk Taxonomy & Exposure Vectors

Personal finance workflows involve four structurally distinct PII risk categories—separating *de-identified numbers*, *attributed privacy exposure*, *actionable exploitation enablers*, *re-identifying quasi-identifiers*, and *third-party / sensitive-domain disclosures*.

### 3.1 The Four Risk Categories

| Category | Name | Definition | Concrete Caspar Examples | Policy Stance |
| :--- | :--- | :--- | :--- | :--- |
| **Category 1-Redacted** | De-identified Financial Data | Exact monetary amounts, dates, asset allocations, and generic national merchants bound **only** to opaque or pseudonymous tokens—with no direct link to real names, addresses, or real account identifiers. | `"ACCT_BROKERAGE_01 closing balance $412,380.19; -$142.30 at TRADER JOE'S; 250 shares VTI"` | **Acceptable** in `agy` with `Enable Telemetry = OFF` (Tier B), optional Tier C, or Tier D; never Tier A (Telemetry ON). |
| **Category 1-Clear** | Attributed Private Financial Information | Exact private financial or behavioral facts **directly linked** to an identifiable person, household, real institution/account name, or real asset/life event—even if not directly usable to steal funds. | `"Alex Rivera holds $412,380.19 in Fidelity Brokerage; spent $1,840/mo on dining; net worth $1.42M"` | **Keep Strictly Local.** Do not expose via cloud `agy` file reads or live CLI `stdout`. |
| **Category 2** | Actionable Harm / Exploitation Enablers | Credentials, secrets, government IDs, bank/card routing & account numbers, and **Knowledge-Based Authentication (KBA) / social-engineering bundles** usable for account takeover, unauthorized ACH/card fraud, phishing, or identity theft. | Full account + routing numbers, full card numbers, SSN/TIN/EIN, DOB, PDF passwords, or a KBA bundle combining `full legal name + mailing address + phone/email + bank name + account last-4 + exact recent balance/txn`. | **HARD BLOCKER.** Must **NEVER** leave the local machine to any cloud model, API, web chat, or public repo—regardless of telemetry settings or cloud ToS. |
| **Category 3** | Quasi-Identifiers, Mosaic Re-Identification & Session Linkage | Fields that appear redacted or benign individually, but **uniquely fingerprint the household** when combined—collapsing `1-Redacted` back toward `1-Clear`. Includes **provider-level account linkage** inherent to Tier B. | Employer payroll strings (`DIRECT DEP ACME CORP`), custom 401(k) plan names, local utilities/schools/small-town merchants, property street addresses or vehicle VINs in `assets_liabilities.yaml`, and authenticated `@gmail.com` session identity. | **Minimize actively.** Avoid putting addresses/VINs in config names or life-event titles; handle recurring employer/local payees locally via rules/overrides before `export-ai categorize`; ensure `Enable Telemetry = OFF` so session metadata is excluded from training and routine human review. |
| **Category 4** | Third-Party & Sensitive-Domain PII | Personal data belonging to **non-consenting third parties** (children, relatives, landlords, contractors, Zelle/Venmo payees, advisors) and **high-sensitivity non-financial domains** (medical/mental health providers, legal counsel, political/religious affiliations) in descriptions, memos, or PDFs. | `"ZELLE TO MARIA GARCIA"`, `"CHECK #1042 JOHN SMITH"`, `"DR JONES PSYCHIATRY"`, `"SMITH FAMILY LAW"`, dependent child's school/camp name, advisor name/phone on brokerage PDFs. | **Elevated `1-Clear` / Collateral Harm Risk.** Handle sensitive or third-party transactions locally with `caspar override set` or `caspar rule add` prior to `export-ai categorize` (so they are omitted from exported batches), and audit `outbox/` bundles before solving in `agy`. |

### 3.2 Exposure Vectors

1. **Direct agent file reads (`view_file`, `rg`, `ls`)** into a cloud `agy` session.
2. **CLI `stdout`/`stderr`** captured by a cloud `agy` session (`doctor`, `scan`, `ingest --dry-run`, `backtest`, `report` all emit real member/account names, filenames, merchants, and balances).
3. **Filenames & OS paths** (`Chase8492_202610.csv`, `/home/<user>/finances/...`) embedded in `argv`, `ops_log.jsonl`, relative `source_file` fields in `$XDG_STATE_HOME/caspar/telemetry.jsonl`, or error diagnostics.
4. **AI job export payloads (`ai_jobs/outbox/`)** if an unconfigured account suffix, address, employer, or third-party payee appears in free text or CSV headers.
5. **Local redaction maps (`ai_jobs/.redaction_maps/`)**—the highest-concentration PII artifact on disk, mapping every opaque token back to real names, account identifiers, emails, phones, numerals, and file paths.
6. **Git commits / cloud sync / unencrypted backups** inadvertently tracking `<data-dir>`, `<statements_dir>`, or `$XDG_STATE_HOME/caspar/`.

---

## 4. Caspar Data-Field Inventory & Risk Classification

Every data store and I/O surface in Caspar (aligned with [`SPEC.md`](SPEC.md)) is classified below.

### 4.1 Raw Institution Statement Files (`<statements_dir>/<source_dir>/<YYYY>/`)

| Source / Field | Example Values | Primary Risk | Secondary Risk | Built-In Protection | Policy & Operator Mitigation |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **PDF passwords / encryption** | Locked bank PDF password | **Cat 2** | — | Rejected locally (`SPEC.md` §5.1); never exported. | Keep strictly local; decrypt locally with `qpdf`. |
| **SSN / TIN / EIN / DOB** (rare; tax/retirement PDFs) | `123-45-6789`, `12-3456789` | **Cat 2** | — | Pass 2 redacts SSN (`\d{3}-\d{2}-\d{4}`) and EIN (`\d{2}-\d{7}`) (`NUM_XX`); PDF financial-summary allowlist drops non-financial lines. | Never expose raw PDFs to cloud `agy`; inspect locally with `caspar inspect-pdf` and review `outbox/` before sending. |
| **Full account numbers, routing numbers, full card numbers** | `Z12-345678`, `021000021`, `4111-xxxx-...` | **Cat 2** | Cat 1-Clear | Pass 1 redacts configured `account_identifiers` and `config/privacy.yaml` `extra_identifiers` (flexible separator matching for 6+ chars); Pass 2 catches standalone `6+` integer digits (`NUM_XX`). | Never expose raw CSVs/PDFs to cloud `agy`; register all account numbers in `config/accounts.yaml` `account_identifiers` (or extra IDs in `config/privacy.yaml`). |
| **Masked account / card last-4 suffixes** | `****8492`, `XXXX-8492`, `ending in 8492`, `card #8492`, `acct 8492` | **Cat 2** (KBA component) | Cat 1-Clear | Pass 1 redacts configured suffixes; Pass 2 redacts `****`/`XXXX` + 4 digits and contextual 4-digit suffixes (`ending in 8492`, `card #8492`, `acct 8492`, `account ending 8492`) → `NUM_XX` without corrupting monetary amounts or calendar years. | Register all card/account last-4 suffixes in `config/accounts.yaml` `account_identifiers` so Pass 1 catches them cleanly with zero `REDACTION_PASS2_HIT` warnings. |
| **Full legal names, middle names/initials** (PDF headers, CSV banners, `card_member_column`) | `Jane M. Doe` | **Cat 2** (KBA bundle) | Cat 1-Clear | Pass 1 redacts configured `household.members` and `config/privacy.yaml` `contacts` (including middle-name and middle-initial variants); PDF allowlist drops salutations and unconfigured advisor/recipient blocks. | Keep raw files local; add recurring co-owners/contacts to `config/privacy.yaml` `contacts[]` and audit `outbox/` bundles. |
| **Home mailing address** (upright & 90°-rotated PDF margins, CSV headers) | `123 Oak St, Poulsbo, WA 98370` | **Cat 2** (KBA bundle) | Cat 3 (location) | Local PDF extraction drops rotated non-upright characters and non-financial lines/columns via the financial-summary allowlist (`SPEC.md` §5.1); Pass 1 redacts `config/privacy.yaml` `addresses[]` (`ADDR_XX`); Pass 2 redacts conservative US street-address lines (`PO Box`, street suffixes) and `STATE ZIP` (`ADDR_XX`). | Register household addresses in optional `config/privacy.yaml` `addresses[]`; verify PDF stripping locally with `caspar inspect-pdf`. |
| **Emails & phone numbers** (PDFs, CSV descriptions) | `jane@example.com`, `206-555-0199` | **Cat 2** (KBA / phishing) | Cat 4 (advisor) | Pass 2 redacts (`EMAIL_XX`, `PHONE_XX`) and emits `REDACTION_PASS2_HIT` (exit `3`). | Keep Pass 2 active; inspect `outbox/` if unexpected tokens appear. |
| **Statement filenames** | `Chase8492_Activity_202610.csv` | **Cat 2** / **Cat 1-Clear** | Cat 3 | `onboard start` redacts `redacted_filename_hint`; `extract` uses opaque `pair_id`s. Local `scan`/`ingest` stdout and `ops_log.jsonl` record raw filenames. | Keep raw filenames strictly local (never run `scan`/`ingest` inside cloud `agy`). |
| **`raw_description` — Generic national merchants** | `TRADER JOE'S #123`, `COSTCO WHSE`, `AMAZON.COM` | **Cat 1-Redacted** (when tokenized) | Cat 3 (store # / city) | Preserved intentionally for categorization. | Acceptable in `1-Redacted` Tier B `outbox/`; graduate recurring merchants to `config/rules.yaml` to reduce repeat exports. |
| **`raw_description` — Employer payroll & local utilities/town** | `DIRECT DEP ACME CORP PAYROLL`, `KITSAP PUD` | **Cat 3** | Cat 1-Clear | Pass 1 redacts `config/privacy.yaml` `employers[]` (`EMPLOYER_XX`) and `sensitive_terms[]` (`SENSITIVE_XX`) across all 5 AI job types; matched rules omit rows from `categorize`. | Register employers in `config/privacy.yaml` `employers[]` and add deterministic `config/rules.yaml` rules locally before `export-ai categorize`. |
| **`raw_description` — P2P payees, checks, medical/legal/sensitive** | `ZELLE TO MARIA GARCIA`, `DR SMITH PSYCHIATRY`, `JONES LAW` | **Cat 4** | Cat 1-Clear / Cat 3 | Pass 1 redacts `config/privacy.yaml` `contacts[]` (`PERSON_XX`) and `sensitive_terms[]` (`SENSITIVE_XX`); Pass 2 redacts embedded emails/phones/addresses/long IDs. | Register recurring payees/providers in `config/privacy.yaml` and categorize sensitive transactions locally via `caspar override set` or `caspar rule add` before `export-ai categorize`. |
| **Balances, amounts, totals, statement dates, holdings qty/price/value** | `$412,380.19`, `2026-10-31`, `250 VTI` | **Cat 1-Redacted** (tokenized) / **Cat 1-Clear** (with identity) | Cat 2 (only if bundled with KBA identity) | Preserved intentionally for exact reconciliation and analysis. | Acceptable in `1-Redacted` Tier B `outbox/` once identity and KBA fields are stripped. |
| **Holdings names — Public tickers vs. Employer 401(k) plans** | `VTI` (public) vs. `ACME CORP 401K TRUST` (employer) | **Cat 1-Redacted** (public) / **Cat 3** (employer plan) | — | Both `reconcile` and `review` pass holding `symbol` and `name` through Pass 1+2 redaction (so `config/privacy.yaml` `employers[]` redacts employer 401(k) trust names). | Register employer names in `config/privacy.yaml` `employers[]` and inspect `outbox/` before sending. |

### 4.2 Workspace Configuration (`~/.config/caspar.yaml` & `<data-dir>/config/*.yaml`)

| Config File & Fields | Primary Risk | Secondary Risk | Built-In Protection | Policy & Operator Mitigation |
| :--- | :--- | :--- | :--- | :--- |
| **`~/.config/caspar.yaml`** (`data_dir`, `statements_dir`) | **Cat 3** (OS username / paths) | Cat 1-Clear | Local only; never exported. | Block with `agy` `Deny` rules; never read by cloud `agy`. |
| **`config/household.yaml`** (`members[].member_id`, `members[].name`, `role`) | **Cat 1-Clear** | Cat 2 (KBA name) | Pass 1 tokenizes to `MEMBER_XX` in `outbox/`. | Never read by cloud `agy`. |
| **`config/accounts.yaml`** (`account_identifiers[]`) | **Cat 2** (real account/card #s) | Cat 1-Clear | Pass 1 tokenizes to `ACCT_*` in `outbox/`. | **Strict local-only secret.** Register all real numbers/suffixes here; never read by cloud `agy`; never commit to public repos. |
| **`config/accounts.yaml`** (`name`, `institution`, `account_id`, `source_dir`, `ownership`) | **Cat 1-Clear** | Cat 2 (bank + identity KBA) | Pass 1 tokenizes to `ACCT_*` in `outbox/`. | Never read by cloud `agy`. |
| **`config/privacy.yaml`** *(optional personal blocklist: `addresses[]`, `employers[]`, `contacts[]`, `sensitive_terms[]`, `extra_identifiers[]`)* | **Cat 2** / **Cat 3** / **Cat 4** | Cat 1-Clear | Optional (workspace valid when absent); validated strictly when present; folded deterministically into Pass 1 (`ADDR_XX`, `EMPLOYER_XX`, `PERSON_XX`, `SENSITIVE_XX`, `ID_XX`) across all 5 AI job types; strictly excluded from `outbox/` and never echoed raw. | **Strict local-only file.** Populate recurring home addresses, employers, third-party contacts, medical/legal terms, and extra IDs here to close residual Cat 3/4 exposure and avoid Pass 2 fallback warnings; never read by cloud `agy` or commit to public repos. |
| **`config/assets_liabilities.yaml`** (`name`, `valuations[].value`, `notes`) | **Cat 1-Clear** | **Cat 3** (home address / vehicle / lender) / **Cat 4** (private lender name) | Pass 1 tokenizes `entry_id` and `name` to `ASSET_XX` / `LIABILITY_XX`; `notes` is not exported. | Never read by cloud `agy`; use generic `name` values (e.g., `"Primary Residence"`, not street address or VIN). |
| **`config/rules.yaml`** (`pattern`, `notes`, `expected_amount_min/max`) | **Cat 1-Clear** / **Cat 3** / **Cat 4** | — | Active `pattern` values are passed through Pass 1+2 before `categorize` export; paused rules and `notes` are excluded. | Never read by cloud `agy`; keep sensitive patterns generic or use `overrides.yaml` for one-off sensitive third parties. |
| **`config/overrides.yaml`** (`notes`, `override_category_id`, `override_member_ids`) | **Cat 1-Clear** / **Cat 4** | Cat 3 | `notes` is not exported; effective classifications inform redacted `few_shot_examples[]` (up to 50). | Never read by cloud `agy`. |
| **`config/life_events.yaml`** (`title`, `event_date`, `notes`) | **Cat 1-Clear** / **Cat 3** / **Cat 4** | — | `title` passes through `redact_text` in `review` `outbox/`; `notes` is not exported. | Never read by cloud `agy`; keep `title` generic (e.g., `"Primary Home Purchase"`, not street address). |
| **`config/csv_profiles/*.yaml`** (`filename_patterns`, regexes, `source_dir`) | **Cat 1-Clear** (institution) | **Cat 2** (if account suffix put in `filename_patterns`) | Local config. | Never embed real account numbers in `filename_patterns`; scope generic patterns via `source_dir`. |
| **`config/categories.yaml`, `config/fx_rates.yaml`** | **Low / Non-PII** | Cat 4 (only if custom category reveals medical/legal condition) | Exported cleanly. | Avoid overly sensitive custom category names. |

### 4.3 Ledger, Logs, AI Job Artifacts & Outputs

| Artifact / Surface | Primary Risk | Secondary Risk | Built-In Protection | Policy & Operator Mitigation |
| :--- | :--- | :--- | :--- | :--- |
| **`ledger/caspar.db`** & **`export-csv` backups** | **Cat 1-Clear** | Cat 3 / Cat 4 (`raw_description`, `source_file`, `monthly_reviews`) | Local SQLite only. | Never read or queried by cloud `agy`. |
| **`ai_jobs/.redaction_maps/<job_id>.json`** | **Cat 2** (concentrated Rosetta Stone: `account_identifiers`, emails, phones, `NUM_XX`, member/account names, file paths) | Cat 1-Clear | Excluded from all exported bundles; single-use per `job_id`. | **Highest-sensitivity generated file.** Never read by cloud `agy`; strictly `.gitignore`d even in private config repos. |
| **`ai_jobs/outbox/<job_id>.md\|.zip`** | **Cat 1-Redacted** | Residual Cat 3/4 (unconfigured employers/payees/addresses) | Mandatory two-pass redaction + PDF upright/allowlist filter; zero raw PDFs. | **The ONLY artifact permitted to cross to `agy` (Telemetry OFF)**—and only after a quick local pre-send check. |
| **`ai_jobs/inbox/` & `ai_jobs/applied/`** | **Cat 1-Redacted** | Residual echo of outbox text | Tokenized JSON only. | Safe as `1-Redacted`; verify no raw PII echoed during local `--dry-run` review. |
| **`ops_log.jsonl`** | **Cat 1-Clear** | **Cat 2 / Cat 3** (raw filenames & CLI `argv` flags like `--notes`, `--name`, `--title`) | Local append-only provenance log. | Never read by cloud `agy`; avoid placing sensitive identifiers in mutating CLI `argv` where unnecessary. |
| **`$XDG_STATE_HOME/caspar/telemetry.jsonl`** *(rotated local forensic log)* | **Cat 1-Clear** (`account_id`, `source_dir`, `profile_id`, relative `source_file`, signed `recon_delta`) | Cat 2 (only if institution filename contains a card/account suffix) | Strictly excludes Cat 2 secrets and Cat 3/4 free text/balances per `SPEC.md` §8.3; `0600` rotated log outside `<data-dir>` (`SPEC.md` §8.1). | **Strictly local (Local Trust Zone).** Block with `agy` `Deny` rules; never paste raw telemetry lines into cloud `agy`. |
| **`reports/*.md`** & **CLI `stdout`/`stderr`** | **Cat 1-Clear** | Cat 3 / Cat 4 (flagged transactions, institution/member names, full net worth) | Local terminal and local Markdown files only. | **Strictly local.** Never run live-workspace CLI commands inside a cloud `agy` session. |

---

## 5. Privacy Architecture & Boundary Model

Caspar enforces a hard separation between the **Local Trust Zone** (all household data and CLI execution), the **Stateless AI Solver** (`agy` with `Enable Telemetry = OFF`, seeing only `1-Redacted` outbox bundles), and the **Code-Dev Zone** (synthetic repo fixtures only):

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ LOCAL TRUST ZONE (Operator's Machine — ZERO cloud agy workspace access) │
│                                                                         │
│  <statements_dir>/   <data-dir>/config/   <data-dir>/ledger/caspar.db   │
│  ai_jobs/.redaction_maps/   ops_log.jsonl   reports/*.md                │
│  $XDG_STATE_HOME/caspar/telemetry.jsonl (rotated 0600 forensic log)     │
│                                                                         │
│  Operator runs Caspar CLI locally in terminal:                          │
│    doctor · scan · onboard start/finish · ingest · export-ai ·          │
│    import-ai · backtest · report · rule · override · payment-link       │
└───────────────────────────┬──────────────────────────▲──────────────────┘
                            │                          │
              ONLY 1-Redacted outbox/           Strict JSON (tokens only)
              (Pass 1 + Pass 2 + PDF            validated by schema.json,
               upright/allowlist filter         verbatim PDF grounding, &
               + local pre-send review)         exact Decimal math
                            │                          │
                            ▼                          │
┌─────────────────────────────────────────────────────────────────────────┐
│ STATELESS AI SOLVER (Never sees live workspace, raw files, or maps)     │
│                                                                         │
│  • Standard Cloud Tier: agy with Enable Telemetry = OFF (Tier B)        │
│    — Zero API keys or Cloud Billing required; frontier accuracy on all  │
│      5 AI jobs; operator accepts Tier B non-ZDR & account linkage.      │
│                                                                         │
│  • Optional Alternatives (Same outbox/ -> inbox/ JSON Contract):        │
│    — Tier C Commercial API / GCP-authenticated agy (contractual ToS)    │
│    — Tier D Local Hardware (e.g., raw Ollama for on-device Tier 1 jobs) │
└─────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────┐
│ SEPARATE CODE-DEV ZONE (Cloud agy permitted — Synthetic Fixtures ONLY)  │
│  poulsbo/caspar/ repo  (agy Deny rules block live dirs & telemetry log) │
└─────────────────────────────────────────────────────────────────────────┘
```

### 5.1 Workflow × Execution Environment Matrix

| Workflow | Frequency | Exposure Beyond Local Machine | Execution Environment |
| :--- | :--- | :--- | :--- |
| Deterministic CLI (`doctor`, `scan`, `ingest`, `backtest`, `report`, `rule`, `override`, `payment-link`, `export-csv`) | Every run | **None** | Local terminal |
| Manual paired CSV + PDF fast path (`caspar ingest --csv ... --pdf ... --period ... --opening ... --closing ...`) | Whenever balances are known | **None** | Local terminal (zero AI) |
| `onboard_account` (new account / CSV profile) | Rare (new account) | `1-Redacted` CSV sample + PDF summary | Local `onboard start` → **`agy` (Telemetry OFF)** on `outbox/` → Local `onboard finish` |
| `extract_statement` (CSV + PDF / consolidated PDF) | Monthly | `1-Redacted` PDF summary text | Local `export-ai extract` → **`agy` (Telemetry OFF)** on `outbox/` → Local `import-ai` |
| `categorize_batch` (unmatched transactions) | Monthly (shrinks via rules) | `1-Redacted` unmatched transactions | Local `export-ai categorize` → **`agy` (Telemetry OFF)** on `outbox/` → Local `import-ai` + `rule add` |
| `reconcile_statement` (mismatch patches) | Occasional | `1-Redacted` mismatch + diagnostics | Local `export-ai reconcile` → **`agy` (Telemetry OFF)** on `outbox/` → Local `import-ai` |
| `monthly_review` (optional qualitative digest) | Monthly | `1-Redacted` pre-computed summary | Local `export-ai review` → **`agy` (Telemetry OFF)** on `outbox/` → Local `import-ai` |
| Caspar software development | As needed | Synthetic fixtures only | Cloud `agy` on `poulsbo/caspar` with `Deny` rules blocking live dirs |

### 5.2 Architectural Rationale (Durable Problem-Space Trade-Offs)

- **Why a per-job redacted outbox instead of letting cloud `agy` drive the live workspace:** Any cloud agent loop inside a live workspace sends raw statements, configs, and CLI `stdout` into cloud context, breaching the Category 2 hard blocker. Keeping the redacted outbox boundary preserves natively human-readable local configs, unmodified institution statements, and local Markdown reports without introducing a separate sanitized workspace mirror or report un-masker.
- **Why `agy` with `Enable Telemetry = OFF` over external API keys or mandatory local models:** Requiring a Google Cloud Billing-linked API key adds billing, key management, and external runner overhead that Caspar's zero-API-key design (`SPEC.md` §1.4) deliberately avoids. Conversely, mandating 100% local models forces fragile small-model performance on rare, high-complexity jobs (`onboard_account`, `reconcile_statement`) and slow CPU turnaround (see [`LOCAL_AGENT.md`](LOCAL_AGENT.md)). Tier B `agy` with `Enable Telemetry = OFF` gives frontier accuracy immediately with zero API setup, while Caspar's identical `outbox/` → `inbox/` JSON contract leaves the door cleanly open for optional Tier C or Tier D (local Ollama) solvers at any time.

---

## 6. Operator Guardrails & Incident Response

This section defines the **privacy controls and setup rules**. Step-by-step CLI commands and PII-minimizing workflow habits live in [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md).

### 6.1 Mandatory One-Time Operator Setup

1. **Physical Directory Separation:**
   - Code repository: e.g., `~/src/caspar` (or `~/poulsbo/caspar`) — synthetic fixtures only.
   - Live household data: e.g., `~/finance/caspar-data` and `~/finance/caspar-statements` — completely outside the code repository.
   - External forensic telemetry log: `$XDG_STATE_HOME/caspar/telemetry.jsonl` (default `~/.local/state/caspar/telemetry.jsonl`) — outside both the code repository and `<data-dir>`.
2. **Switch `Enable Telemetry = OFF` Across All `agy` Surfaces:**
   - Antigravity App: `Settings > Account > Enable Telemetry` → **OFF**.
   - Antigravity CLI: `/config` → `Enable Telemetry` → **off**.
   - Re-verify after app upgrades, new machine setups, or Google Account re-authentication (guards against Tier B settings drift).
3. **Configure Antigravity `Deny` Permission Rules (`Deny > Ask > Allow`):**
   - **Code-dev isolation (strictest — recommended baseline):** Deny recursive access to the entire live household tree, user pointer config, and local telemetry log directory:
     - `read_file(/abs/path/to/caspar-data)`
     - `read_file(/abs/path/to/caspar-statements)`
     - `read_file(/abs/path/to/.config/caspar.yaml)`
     - `read_file(/abs/path/to/.local/state/caspar)` *(or your custom `$XDG_STATE_HOME/caspar` / `--log-file` directory)*
     When solving an AI job in `agy`, copy or paste **only** the single `1-Redacted` `ai_jobs/outbox/<job_id>.md` bundle into an isolated scratch/exchange location (or directly into a fresh `agy` chat with Telemetry OFF) and save the resulting JSON back to `ai_jobs/inbox/<job_id>.json` locally.
   - **Scoped-outbox alternative (for direct `outbox/` → `inbox/` handoff inside `agy`):** If you want `agy` (Telemetry OFF) to read `ai_jobs/outbox/` and write `ai_jobs/inbox/` directly without manual copy-paste, keep explicit `Deny` rules on every sensitive path:
     - `read_file(/abs/path/to/caspar-statements)`
     - `read_file(/abs/path/to/.config/caspar.yaml)`
     - `read_file(/abs/path/to/.local/state/caspar)`
     - `read_file(/abs/path/to/caspar-data/config)`
     - `read_file(/abs/path/to/caspar-data/ledger)`
     - `read_file(/abs/path/to/caspar-data/reports)`
     - `read_file(/abs/path/to/caspar-data/ops_log.jsonl)`
     - `read_file(/abs/path/to/caspar-data/ai_jobs/.redaction_maps)`
     - `read_file(/abs/path/to/caspar-data/ai_jobs/applied)`
     And keep Terminal Sandbox enabled (`Request Review`) so cloud `agy` cannot invoke shell commands against `<data-dir>` or `<statements_dir>`.
4. **Git & Backup Hygiene:**
   - Never copy real statements, logs, or configs into the `poulsbo/caspar` repo.
   - If backing up `<data-dir>/config/` in a separate private Git repo, strictly `.gitignore` `ai_jobs/.redaction_maps/`, `ai_jobs/outbox/`, `statements/`, `ledger/`, and `reports/`—or keep full household backups encrypted at rest (e.g., `restic`, `age`, FileVault, LUKS).

### 6.2 Core PII-Minimization Rules

- **Verify `Enable Telemetry = OFF` before solving household bundles** in `agy`.
- **Review the local-only redaction audit summary and `ai_jobs/outbox/<job_id>.md` locally before every cloud handoff** (bundles are compact—typically 1–3 pages). Every `onboard start` and `export-ai` run prints Pass 1 and Pass 2 hit counts (`NUM`, `EMAIL`, `PHONE`, `ADDR`) and exits `3` (`REDACTION_PASS2_HIT`) with an explicit warning whenever Pass 2 fires; confirm zero Category 2 data survived and register any missed account suffixes in `config/accounts.yaml` (`account_identifiers`) or personal blocklist terms in optional `config/privacy.yaml`.
- **Shrink cloud exposure structurally:** register all account/card identifiers in `config/accounts.yaml`, maintain recurring addresses, employers, contacts, sensitive terms, and extra IDs in optional `config/privacy.yaml` (Pass 1 across all 5 AI job types), use the zero-AI manual paired `caspar ingest` path when statement totals are already in hand, categorize sensitive/third-party payees locally via `override set` or `rule add` prior to `export-ai categorize`, and graduate recurring `proposed_rules[]` into `config/rules.yaml`.
- **Never debug with raw files or local telemetry logs in cloud `agy`:** use `caspar inspect-csv <csv>` and `caspar inspect-pdf <pdf>` locally to verify CSV framing, PDF allowlist PII stripping, `PDF_SPARSE_SUMMARY_YIELD`, or `PDF_UNGROUNDED_VALUE` without exposing raw statements; if `--dry-run` rejects a proposal, inspect `$XDG_STATE_HOME/caspar/telemetry.jsonl` locally and share only redacted diagnostics or a redacted `export-ai reconcile` bundle—never raw CSV rows, raw PDF text, raw `telemetry.jsonl` entries, or unredacted CLI traces.

See [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) for how these rules integrate into each operational workflow step.

### 6.3 Incident Response

- **If Category 2 data is accidentally sent while `Enable Telemetry = ON` (Tier A):** Immediately rotate or freeze any exposed credentials or compromised payment instruments (if actionable numbers + KBA were exposed); switch `Enable Telemetry = OFF`; request chat/activity deletion via Google Account settings or `antigravity-support@google.com`; register any missed identifier in `config/accounts.yaml` (or `config/privacy.yaml`) and add a synthetic regression test in [`tests/test_cli_flows.py`](tests/test_cli_flows.py).
- **If residual Category 3 or 4 text appears in `ai_jobs/outbox/`:** Before sending the bundle, add the recurring address, employer, contact, sensitive term, or extra ID to `config/privacy.yaml` (or add a local `caspar rule add` / `caspar override set` for transaction descriptions, or replace an identifying title in `assets_liabilities.yaml` / `life_events.yaml`) and re-export.
