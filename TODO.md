# Caspar — Future Ideas Backlog (`TODO`)

> **Scope:** A small, vetted list of legitimate, useful future enhancements that are **out of scope for immediate implementation** in [`SPEC.md`](SPEC.md) and `src/`, but worth keeping for future milestones.  
> **Related Docs:** Caspar's privacy policy lives in [`PRIVACY.md`](PRIVACY.md); optional on-device Ollama experiments (pre-send PII-leak audit gate and Tier 1 batch worker) live in [`LOCAL_AGENT.md`](LOCAL_AGENT.md). Per [`AGENTS.md`](AGENTS.md), any item promoted from this list starts in [`SPEC.md`](SPEC.md) first.

---

## Ledger Durability & Workflow Ergonomics

1. **Durable De-Tokenized Local Fact Cache & `caspar rebuild`:**
   - Today, `ai_jobs/applied/<job_id>.json` stores tokenized AI outputs (`MEMBER_01`, `ACCT_*`, `PAIR_01`), so rebuilding `ledger/caspar.db` from scratch still depends on `ai_jobs/.redaction_maps/<job_id>.json` (which [`PRIVACY.md`](PRIVACY.md) recommends `.gitignore`-ing).
   - Add a plain-text, local-only verified anchor cache (for `extract_statement` anchors, `reconcile` patches, un-promoted `categorize` classifications, and `monthly_review` digests) plus `caspar rebuild` so `ledger/caspar.db` is 100% deterministically reconstructible from `config/`, `statements_dir/`, and verified local facts without `.redaction_maps/`.

2. **Interactive `proposed_rules[]` Promotion:**
   - Streamline graduating approved `proposed_rules[]` from `categorize_batch` imports into `config/rules.yaml` (currently printed as suggestions for manual `caspar rule add`) to steadily shrink future AI categorization batches and Category 3/4 exposure.

3. **Verbatim PDF Grounding on Manual Paired `caspar ingest`:**
   - Extend digital PDF verbatim grounding to the zero-AI manual paired `caspar ingest --csv ... --pdf ... --period ... --opening ... --closing ...` path (with clean handling for scanned PDFs) so operator typos in CLI summary flags are caught automatically.

## Ingestion & Analytics Enhancements

4. **Deterministic Transaction-Level Anomaly Flagging:**
   - Add lightweight statistical/rule-based transaction checks (e.g., potential duplicate charges within a short window, single-transaction merchant/category outliers, or sudden recurring subscription jumps) surfaced directly in `caspar report` without requiring an AI review run.

5. **OFX / QFX Statement Adapter:**
   - Optional standards-compliant OFX/QFX ingestion (including investment activity and multi-account files) if a recurring institution does not provide usable CSV exports.

6. **PDF-Only Full Statement Extraction & Long-PDF Page Chunking:**
   - Full transaction-table and holdings-table extraction from redacted digital PDF text layers (with indexed page chunking for >8–10 page statements to avoid LLM output truncation, still gated by verbatim text-layer grounding and exact reconciliation) for PDF-only institutions or history older than bank CSV download windows.

## Correctness & Consistency Quirks

7. **Resolve Validation, Export, and CLI Edge-Case Quirks:**
   - **Complete FX coverage checks in `caspar validate`:** Today, workspace validation stops after reporting the first missing non-USD FX currency and only inspects `balances`, `assets`, and `liabilities` (omitting non-USD `holdings` and `transactions` lacking `settled_usd_amount`). Report all missing FX currencies across every config and ledger table.
   - **Lossless `statements.csv` in `caspar export-csv`:** Today, `statements.csv` omits `total_credits`, `total_debits`, and `companion_files_json`. Include all persisted statement columns so plain-text CSV backups are lossless.
   - **Uniform `--summary-pages` CLI validation:** Today, `caspar inspect-pdf` rejects `--summary-pages < 1` as a usage error (exit `2`), whereas `caspar onboard start` and `caspar export-ai extract` defer the check to PDF extraction (exit `1`). Validate `--summary-pages >= 1` uniformly at the CLI boundary with exit `2`.
   - **Align `scan` vs. `ingest` holdings coverage semantics:** Today, `caspar scan` treats any committed statement sharing a holdings CSV SHA-256 as covered, whereas `caspar ingest` only skips it for `CSV_PDF_PAIR` statements when `--as-of` is omitted; confirm intended contract in [`SPEC.md`](SPEC.md) and align both paths.
