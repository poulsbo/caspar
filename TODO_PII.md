# Caspar AI Flow, Privacy Hardening & Rebuild — Implementation Backlog (`TODO_PII`)

> **Status:** Policy & architecture decisions are now settled in [`PRIVACY.md`](PRIVACY.md) (Hardened Redacted-Outbox Boundary + Local-First CLI + Tier C Commercial Cloud API, with optional Stage 2 local Tier 1 drop-in).  
> **Scope of This File:** Tracks concrete **implementation backlog items** and **deferred future architecture options** cleanly orthogonal to [`PRIVACY.md`](PRIVACY.md). Per [`AGENTS.md`](AGENTS.md), all behavioral changes start in [`SPEC.md`](SPEC.md) first.

---

## 1. Stage 1 Privacy Hardening Backlog (Next PR — Unblocks Live Onboarding)

Implements Stage 1 of [`PRIVACY.md`](PRIVACY.md) §7 without ripping out Caspar's deterministic `SPEC.md` §5.1 redaction core:

1. **Optional `config/privacy.yaml` Blocklist (`SPEC.md` §3.2 & §5.1):**
   - Schema: `addresses[]`, `employers[]`, `contacts[]`, `sensitive_terms[]`, `extra_identifiers[]`.
   - Folded deterministically into Pass 1 tokenization (`ADDR_XX`, `EMPLOYER_XX`, `PERSON_XX`, `SENSITIVE_XX`, `ID_XX`) in [`src/caspar/redaction.py`](src/caspar/redaction.py) (longest-first, case-insensitive, flexible separator matching for 6+ char identifiers).
   - Validated by `caspar validate`; strictly excluded from all exported bundles; never echoed in `outbox/`.
2. **Tightened Pass 2 Regexes (`src/caspar/redaction.py`):**
   - Contextual 4-digit account/card suffixes (e.g., `ending in 8492`, `card #8492`, `acct 8492`) without corrupting monetary amounts or years.
   - EIN (`\d{2}-\d{7}`) alongside SSN (`\d{3}-\d{2}-\d{4}`).
   - Conservative street-address & `STATE ZIP` heuristics for CSV banners and transaction descriptions.
3. **Pre-Send Local Redaction Audit Summary (`onboard start` & `export-ai`):**
   - Print local-only counts of Pass 1 and Pass 2 token replacements on export.
   - Emit an explicit warning whenever Pass 2 fires (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, `ADDR_XX`) so the operator can register missing `account_identifiers` or `config/privacy.yaml` entries before sending the bundle.
4. **Update [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md):**
   - Remove blanket permission for cloud agents to read raw statements, configs, or `.redaction_maps/`.
   - Define strict separation between **Local-Only Operator** (local shell / verified local model) and **Stateless Redacted-Outbox Solver** (reads `ai_jobs/outbox/<job_id>.md` only; writes `ai_jobs/inbox/<job_id>.json`).
5. **Optional Stateless Outbox Runner (Eliminates Copy-Paste Friction):**
   - Opt-in local helper (preserving `SPEC.md` §1.4's zero-required-API-keys core) that reads *only* `ai_jobs/outbox/<job_id>.zip|.md`, calls either a Tier C Paid Gemini API endpoint or a Tier D local OpenAI-compatible server with `schema.json` constrained output, and writes `ai_jobs/inbox/<job_id>.json`.

---

## 2. Orthogonal Ergonomics & Ledger Durability Backlog (Non-Blocking)

These improvements pay off independently of the privacy model and can follow once live statements are flowing:

1. **Durable De-Tokenized Local Fact Cache & `caspar rebuild`:**
   - Today, `ai_jobs/applied/<job_id>.json` stores tokenized output (`MEMBER_01`, `ACCT_*`, `PAIR_01`) requiring `ai_jobs/.redaction_maps/<job_id>.json` to replay if `ledger/caspar.db` is ever deleted.
   - Design a plain-text, local-only verified anchor cache (for `extract_statement` anchors, `reconcile` patches, un-promoted `categorize` classifications, and `monthly_review` digests) + `caspar rebuild` so `ledger/caspar.db` is 100% deterministically reconstructible from `config/`, `statements_dir/`, and local verified facts without depending on `.redaction_maps/`.
2. **Interactive `proposed_rules[]` Promotion:**
   - Streamline graduating approved `proposed_rules[]` from `categorize_batch` imports into `config/rules.yaml` via `caspar rule add` to steadily shrink future AI categorization batches (reducing both cost and Category 3/4 exposure).
3. **Verbatim PDF Grounding on Manual Paired `caspar ingest`:**
   - Extend [`verify_verbatim_grounding`](src/caspar/pdf_text.py) to the zero-AI manual paired `caspar ingest --csv ... --pdf ... --period ... --opening ... --closing ...` path (not only `import-ai`).
4. **Local PDF Inspection Helper (`caspar inspect-pdf <pdf>`):**
   - Expose the exact locally extracted upright, allowlist-filtered text layer and SHA-256 checked by [`extract_digital_pdf_text`](src/caspar/pdf_text.py) for local troubleshooting.
5. **Machine-Readable `--json` CLI Output:**
   - Tracked in [`TODO_TELEMETRY.md`](TODO_TELEMETRY.md) (also improves local automation ergonomics).

---

## 3. Deferred Option: Two-Zone Sanitized Mirror (`caspar-prep`)

Previously explored as *Approach 1* (physically splitting a Private Raw Vault `~/finance-raw/` from a pseudonymous Clean Caspar Workspace `~/caspar-data/` via a local `caspar-prep` sanitizer converting PDFs → `.pdf.txt` and stripping PII from `config/` and filenames, plus an optional `caspar-unmask` report post-processor).

- **Why Deferred (per [`PRIVACY.md`](PRIVACY.md) §5.5):** Adds a multi-week subsystem (new sanitizer, manifest provenance, `.pdf.txt` migration, `caspar-unmask`, and retroactive `txn_id` migration on re-sanitization) solely to enable interactive cloud `agy` inside the live workspace—which is not needed to onboard statements or receive full reports and qualitative reviews.
- **Revisit Trigger:** Only reopen if, after running several real monthly closes under [`PRIVACY.md`](PRIVACY.md)'s workflow, local CLI operation + stateless outbox solving proves too high-friction *and* local agents remain inadequate for driving `caspar-ops` locally.
