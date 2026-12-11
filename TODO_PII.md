# Caspar AI Flow, Privacy Hardening & Rebuild — Implementation Backlog (`TODO_PII`)

> **Status:** Policy & boundary architecture live in [`PRIVACY.md`](PRIVACY.md) (Local-First CLI + Mandatory Redacted-Outbox Boundary + `agy` with `Enable Telemetry = OFF`, requiring no Paid Gemini API key or Cloud Billing, with optional local Ollama helpers evaluated in [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md) and [`TODO_LOCAL_AGENT_TEST.md`](TODO_LOCAL_AGENT_TEST.md)).  
> **Scope of This File:** Tracks concrete **future privacy-hardening backlog items**, **orthogonal durability improvements**, and **deferred architecture options** cleanly separate from [`PRIVACY.md`](PRIVACY.md). Per [`AGENTS.md`](AGENTS.md), all behavioral changes start in [`SPEC.md`](SPEC.md) first.

---

## 1. Privacy Hardening Backlog (Optional Future PRs)

Targeted improvements on top of Caspar's existing deterministic `SPEC.md` §5.1 redaction core and PII-minimizing [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) runbook:

1. **Optional `config/privacy.yaml` Blocklist (`SPEC.md` §3.2 & §5.1):**
   - Schema: `addresses[]`, `employers[]`, `contacts[]`, `sensitive_terms[]`, `extra_identifiers[]`.
   - Folded deterministically into Pass 1 tokenization (`ADDR_XX`, `EMPLOYER_XX`, `PERSON_XX`, `SENSITIVE_XX`, `ID_XX`) in [`src/caspar/redaction.py`](src/caspar/redaction.py) (longest-first, case-insensitive, flexible separator matching for 6+ char identifiers).
   - Validated by `caspar validate`; strictly excluded from all exported bundles; never echoed in `outbox/`.
   - Directly reduces Category 3/4 exposure inside `ai_jobs/outbox/` under Tier B (`agy` with `Enable Telemetry = OFF`).
2. **Tightened Pass 2 Regexes (`src/caspar/redaction.py`):**
   - Contextual 4-digit account/card suffixes (e.g., `ending in 8492`, `card #8492`, `acct 8492`) without corrupting monetary amounts or calendar years.
   - EIN (`\d{2}-\d{7}`) alongside SSN (`\d{3}-\d{2}-\d{4}`).
   - Conservative street-address & `STATE ZIP` heuristics for CSV banners and transaction descriptions.
3. **Pre-Send Local Redaction Audit Summary (`onboard start` & `export-ai`):**
   - Print local-only counts of Pass 1 and Pass 2 token replacements on export.
   - Emit an explicit warning whenever Pass 2 fires (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, `ADDR_XX`) so the operator catches missing `account_identifiers` or `config/privacy.yaml` entries before handing the bundle to `agy`.
4. **Optional Local Ollama Pre-Send PII-Leak Audit Gate & Tier 1 Worker (per [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md)):**
   - Opt-in local script (outside Caspar's zero-API-key offline core) calling raw local Ollama `/api/chat` (`think: false`) on `ai_jobs/outbox/<job_id>.md` to flag residual Category 3/4 PII (unconfigured names, addresses, employers, payees) that deterministic regexes missed before passing the bundle to `agy`.
   - If the Dell 7050 synthetic benchmark ([`TODO_LOCAL_AGENT_TEST.md`](TODO_LOCAL_AGENT_TEST.md)) clears accuracy and latency bars, optionally extend the same raw-Ollama script to solve Tier 1 jobs (`categorize_batch`, `extract_statement`) locally using `format: <schema.json>` and write `ai_jobs/inbox/<job_id>.json`.

---

## 2. Orthogonal Ergonomics & Ledger Durability Backlog (Non-Blocking)

These improvements pay off independently of the privacy model:

1. **Durable De-Tokenized Local Fact Cache & `caspar rebuild`:**
   - Today, `ai_jobs/applied/<job_id>.json` stores tokenized output (`MEMBER_01`, `ACCT_*`, `PAIR_01`) requiring `ai_jobs/.redaction_maps/<job_id>.json` to replay if `ledger/caspar.db` is ever deleted.
   - Design a plain-text, local-only verified anchor cache (for `extract_statement` anchors, `reconcile` patches, un-promoted `categorize` classifications, and `monthly_review` digests) + `caspar rebuild` so `ledger/caspar.db` is 100% deterministically reconstructible from `config/`, `statements_dir/`, and local verified facts without depending on `.redaction_maps/`.
2. **Interactive `proposed_rules[]` Promotion:**
   - Streamline graduating approved `proposed_rules[]` from `categorize_batch` imports into `config/rules.yaml` via `caspar rule add` to steadily shrink future AI categorization batches (reducing Category 3/4 exposure).
3. **Verbatim PDF Grounding on Manual Paired `caspar ingest`:**
   - Extend [`verify_verbatim_grounding`](src/caspar/pdf_text.py) to the zero-AI manual paired `caspar ingest --csv ... --pdf ... --period ... --opening ... --closing ...` path (not only `import-ai`).
4. **Local PDF Inspection Helper (`caspar inspect-pdf <pdf>`):**
   - Expose the exact locally extracted upright, allowlist-filtered text layer and SHA-256 checked by [`extract_digital_pdf_text`](src/caspar/pdf_text.py) for local troubleshooting.
5. **Machine-Readable `--json` CLI Output:**
   - Tracked in [`TODO_TELEMETRY.md`](TODO_TELEMETRY.md) (also improves local automation ergonomics).

---

## 3. Deferred Option: Two-Zone Sanitized Mirror (`caspar-prep`)

Previously explored as *Approach 1* (physically splitting a Private Raw Vault `~/finance-raw/` from a pseudonymous Clean Caspar Workspace `~/caspar-data/` via a local `caspar-prep` sanitizer converting PDFs → `.pdf.txt` and stripping PII from `config/` and filenames, plus an optional `caspar-unmask` report post-processor).

- **Why Deferred (per [`PRIVACY.md`](PRIVACY.md) §5.2):** Adds a multi-week subsystem (new sanitizer, manifest provenance, `.pdf.txt` migration, `caspar-unmask`, and retroactive `txn_id` migration on re-sanitization) solely to enable interactive cloud `agy` inside the live workspace—unnecessary when local CLI execution + redacted `outbox/` solving in `agy` (`Enable Telemetry = OFF`) already supports onboarding, monthly closes, and full reporting.
- **Revisit Trigger:** Only reopen if, after running several real monthly closes under [`PRIVACY.md`](PRIVACY.md) and [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md), local CLI operation + redacted-outbox solving proves too high-friction in practice (noting full local agents on the CPU-only Dell 7050 already proved impractical in [`TODO_LOCAL_AGENT_PERF.md`](TODO_LOCAL_AGENT_PERF.md)).
