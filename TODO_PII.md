# Caspar — Immediate Privacy-Hardening Implementation Plan (`TODO_PII`)

> **Scope:** Tracks concrete, tightly scoped PII-hardening improvements vetted for **immediate implementation** (`SPEC.md` first, then `src/`, `tests/`, and companion doc updates per [`AGENTS.md`](AGENTS.md)).  
> **Context:** Caspar's privacy policy lives in [`PRIVACY.md`](PRIVACY.md); optional on-device Ollama evaluation lives in [`LOCAL_AGENT.md`](LOCAL_AGENT.md); deferred non-immediate future ideas live in [`TODO.md`](TODO.md).  
> **Pending Spec Note:** [`SPEC.md`](SPEC.md) §4.1, §4.2, and §8 (`caspar doctor`, global exit codes `0`/`2`/`3`/`10`–`16`, and external `telemetry.jsonl`) are already specified in `SPEC.md` and pending implementation in `src/` and `tests/`. Item 3 below extends and integrates directly with `SPEC.md` §8.2/§8.5 (`REDACTION_PASS2_HIT` and redaction hit metrics).

---

## Immediate Implementation Items

1. **Optional `config/privacy.yaml` Personal Blocklist (`SPEC.md` §3.2, §3.3, §4.2, §5.1):**
   - Schema: optional workspace config file `config/privacy.yaml` with `addresses[]`, `employers[]`, `contacts[]`, `sensitive_terms[]`, and `extra_identifiers[]` (all optional lists, defaulting to empty; workspace remains valid when absent).
   - Folded deterministically into Pass 1 tokenization in [`src/caspar/redaction.py`](src/caspar/redaction.py) (`ADDR_XX`, `EMPLOYER_XX`, `PERSON_XX`, `SENSITIVE_XX`, `ID_XX`), longest-first, case-insensitive, with flexible separator matching for 6+ char `extra_identifiers[]` (matching `account_identifiers` behavior).
   - Validated by `caspar doctor` (and `validate_workspace` while present); strictly excluded from all exported `outbox/` bundles and never echoed raw in `outbox/`.
   - Directly closes residual Category 3/4 exposure (employer payroll strings, street addresses in CSV banners, third-party/medical/legal payees) across all five AI job types under Tier B (`agy` with `Enable Telemetry = OFF`).
   - Update [`SPEC.md`](SPEC.md), [`PRIVACY.md`](PRIVACY.md) §4.2/§6, and [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) accordingly.

2. **Tightened Pass 2 Regexes (`SPEC.md` §5.1, [`src/caspar/redaction.py`](src/caspar/redaction.py)):**
   - **Contextual 4-digit account/card suffixes:** Redact phrases such as `ending in 8492`, `card #8492`, `acct 8492`, and `account ending 8492` → `NUM_XX` without corrupting monetary amounts or calendar years.
   - **EIN alongside SSN:** Redact `\b\d{2}-\d{7}\b` alongside existing `\b\d{3}-\d{2}-\d{4}\b` → `NUM_XX`.
   - **Conservative street-address & `STATE ZIP` heuristics:** Redact obvious US street-address lines and `STATE ZIP` (`\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b`) → `ADDR_XX` in CSV banners, PDF summary lines, and transaction descriptions while preserving normal merchant names, dates, and monetary figures.
   - Add synthetic leakage and false-positive regression tests in [`tests/test_cli_flows.py`](tests/test_cli_flows.py).

3. **Pre-Send Local Redaction Audit Summary (`onboard start` & `export-ai`) (`SPEC.md` §4.2, §8.2, §8.5):**
   - Print a concise local-only terminal summary of Pass 1 and Pass 2 replacement counts on every `onboard start` and `export-ai` run.
   - Emit an explicit terminal warning (and exit `3` with `REDACTION_PASS2_HIT` per `SPEC.md` §8.5) whenever Pass 2 fires (`NUM_XX`, `EMAIL_XX`, `PHONE_XX`, `ADDR_XX`), advising the operator to register missing `account_identifiers` or `config/privacy.yaml` entries before handing the bundle to `agy`.
   - Extend `SPEC.md` §8.2/§8.5 telemetry metrics and `REDACTION_PASS2_HIT` trigger to include `redaction_pass2_addr_hits` (`ADDR_XX`).

4. **Local PDF Inspection Helper (`caspar inspect-pdf <pdf> [--summary-pages <N>]`) (`SPEC.md` §3.3, §4.2):**
   - Read-only local CLI helper mirroring `caspar inspect-csv <path>` (zero workspace resolution required, zero writes to `<data-dir>`).
   - Displays the file SHA-256, page count, allowlist line-retention stats (`pdf_lines_kept / pdf_lines_total`), exact locally extracted upright allowlist-filtered summary text, and indexed grounding dates/numbers from [`extract_digital_pdf_text`](src/caspar/pdf_text.py).
   - Enables operators to verify PDF allowlist PII stripping and troubleshoot `PDF_SPARSE_SUMMARY_YIELD` or `PDF_UNGROUNDED_VALUE` locally without exposing raw PDFs to cloud `agy`.
