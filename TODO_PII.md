# Caspar AI Flow & PII Architecture — Design Tracker (`TODO_PII`)

> **Status:** Active design & decision tracker (no changes yet to [`SPEC.md`](SPEC.md), `src/`, or `tests/`).  
> **Context:** Sparked by reviewing commit `0065d9d` under the operational assumption that **most Caspar operations will be run via `agy`** (rather than manual CLI copy-paste), while `agy` currently has **training and development data sharing enabled**.

---

## 1. Current State & Core Tension (`0065d9d`)

Caspar's core strength is the hard deterministic boundary separating AI inference from ledger state:

```text
[AI Inference (non-deterministic)]  ──JSON──▶  [Caspar Engine (deterministic)]
  Reads redacted text/samples                   Validates schema & de-tokenizes
  Proposes profile / balances /                 Checks verbatim PDF text grounding
  patches / categories                          Re-parses CSVs + exact Decimal math
                                                Reconciles + updates SQLite / YAML
                                                Archives JSON -> ai_jobs/applied/
```

Commit `0065d9d` added in-place immutable statement placement (`<statements_dir>/<source_dir>/<YYYY>/`), deterministic SHA-256 IDs (`statement_id`, `txn_id`, `snapshot_id`, `holding_id`), `ops_log.jsonl`, `caspar scan`, `caspar backtest`, and the [`caspar-ops`](.agents/skills/caspar-ops/SKILL.md) skill.

### The Core Mismatch with `agy`-First Operations

1. **Redaction theater vs. real exposure:**
   - Roughly **3,000 lines (~22% of `src/caspar/`)**—[`ai_jobs.py`](src/caspar/ai_jobs.py) (1,884 lines), [`redaction.py`](src/caspar/redaction.py) (542 lines), and [`onboard.py`](src/caspar/onboard.py) (576 lines)—implement two-pass PII redaction and single-use `ai_jobs/.redaction_maps/` built for **human copy-paste into untrusted external web chats**.
   - Meanwhile, [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) explicitly permits `agy` to read raw CSVs, PDF text layers, and `config/*.yaml`, and operational CLI commands (`validate`, `scan`, `ingest --dry-run`, `backtest`, `report`) print unredacted account names, filenames, merchants, and balances directly to stdout.
   - **Result today:** When `agy` runs with training/development data sharing ON, we already accept the privacy risk of unredacted `agy` logs while still paying the UX ceremony and maintenance cost of per-job token round-tripping (`export-ai` → translate to opaque tokens → `import-ai`).

2. **The intersecting durability & rebuild gap:**
   Because `ai_jobs/applied/<job_id>.json` stores tokenized output (`MEMBER_01`, `ACCT_CHECKING_01`, `PAIR_01`), those records cannot be cleanly read, Git-diffed, or replayed without `.redaction_maps/<job_id>.json`—leaving a gap if `ledger/caspar.db` is ever deleted and rebuilt:

   | AI Operation | Delta-only on subsequent runs? | Where output lives today | Survives deleting `ledger/caspar.db`? |
   | :--- | :--- | :--- | :--- |
   | **`onboard`** | Yes | `config/accounts.yaml` & `config/csv_profiles/*.yaml` | **Yes** (100% in config) |
   | **`extract_statement`** | Yes (`(account_id, pdf_sha256)`) | SQLite `statements` + tokenized `ai_jobs/applied/` + `.redaction_maps/` | **Partially** (requires `.redaction_maps/`, no plain-text anchor cache or `rebuild`) |
   | **`reconcile_statement`** | Yes | SQLite + tokenized `ai_jobs/applied/` + `.redaction_maps/` | **Partially** (same as above) |
   | **`categorize_batch`** | Yes | SQLite `transactions.ai_category_id` + `ai_jobs/applied/`; `proposed_rules[]` only printed | **Partially** (`rules.yaml` & `overrides.yaml` survive; un-promoted AI classifications do not) |
   | **`monthly_review`** | Yes | SQLite `monthly_reviews` + `ai_jobs/applied/` | **Partially** (requires `.redaction_maps/`) |

   - **Rule promotion gap:** Adding an interactive confirmation flow right after categorization to turn approved `proposed_rules[]` into `config/rules.yaml` entries via `caspar rule add` shrinks future AI deltas over time.
   - **`agy`-first ergonomics worth having regardless of privacy model:**
     - Machine-readable `--json` output on `scan`, `validate`, `backtest`, `ingest --dry-run`, and uncategorized-transaction queries.
     - `caspar inspect-pdf <pdf>` exposing the exact locally extracted upright text layer and SHA-256 that [`verify_verbatim_grounding`](src/caspar/pdf_text.py) checks.
     - Verbatim PDF text-layer grounding enforced on the manual paired `caspar ingest` fast path (not only `import-ai`).
     - Single-turn batch confirmation in `caspar-ops` (approve multiple statements + categorizations + proposed rules together).

---

## 2. Proposals

### 2.1 Direct AI-Flow Spectrum (No Upfront Sanitizer)

Assuming `agy` currently allows conversations to be used by Google for training and development:

- **Option A — Dual-Mode (De-Tokenized Canonical Engine + Optional Redacted Adapter)**
  - Make durable plain-text AI facts (e.g., `statement_anchors`, reconcile patches, AI classifications) + direct `agy` commands + `caspar rebuild` the primary engine path, keeping `export-ai`/`import-ai` redaction only as a thin adapter for manual web-chat fallback.
  - *Privacy risk (High on `agy` runs):* Real names, account numbers, mailing addresses, balances, net worth, and personal merchants enter training-eligible logs whenever `agy` operates on live data. Keeping an unused redacted adapter offers no protection during `agy` runs.
  - *Maintenance risk (Medium-High):* Two parallel AI pipelines (~3,000 lines of redaction/job code plus the new de-tokenized path) create ongoing drift risk.
  - *Operational UX (High):* Smooth `agy` loop, plain-text Git-diffable cache, deterministic `rebuild`.

- **Option B — Full `agy`-First Simplification (Retire Redacted Batch Protocol)**
  - Drop two-pass per-job tokenization, `.redaction_maps/`, and `outbox`/`inbox` ceremony (~2,000+ lines removed). `agy` works directly against Caspar's deterministic validation, verbatim PDF grounding, reconciliation gates, durable plain-text AI facts, and `caspar rebuild`.
  - *Privacy risk (High, and sticky):* Same immediate training-log exposure as Option A during `agy` runs, *plus* removes built-in fallback redaction if an untrusted web chat is used later.
  - *Maintenance risk (Low):* Smallest, cleanest codebase with one canonical de-tokenized path.
  - *Operational UX (Highest):* Lowest friction and fewest failure modes.

- **Option C — Strict-Privacy `agy` (Keep Per-Job Redaction, Forbid Raw File Access)**
  - Keep `export-ai`/`import-ai` and tighten `caspar-ops` rules to forbid `agy` from reading raw CSVs, PDFs, or `config/*.yaml`.
  - *Privacy risk (Medium — High False-Security Risk):* Skill instructions are not an OS sandbox (accidental `view_file`/`rg` leaks), and CLI stdout from `validate`, `scan`, `ingest --dry-run`, `backtest`, and `report` still prints unredacted PII/account/merchant data into conversation logs unless every CLI command also adds a redacted stdout mode and `agy` is OS-sandboxed from raw files.
  - *Operational UX (Low):* Onboarding new institutions and debugging reconciliation failures become clunky when `agy` cannot inspect source files.
  - *Maintenance risk (Medium-High):* Retains full token-mapping ceremony while still needing a durable de-tokenized layer for clean `rebuild`.

---

### 2.2 Upfront Boundary Sanitization (Evolving `foo.bar → foo-REDACTED.bar`)

**Starting Idea:** Run a separate pre-processing pass on input PDFs and CSVs that reads PII rules from config without printing PII to stdout, emitting parallel `*-REDACTED.*` files so all downstream Caspar operations and `agy` sessions work solely on redacted inputs without per-job redaction.

#### Six Logical Flaws / Missing Aspects in the Naive Version

1. **PII does not live only in statement files:** Real names, `account_identifiers` (account/card numbers), life-event descriptions, and institution names also live in `config/household.yaml`, `config/accounts.yaml`, `config/life_events.yaml`, **statement filenames** (e.g., `Chase8492_202610.csv`), and CLI stdout. Redacting only statement file contents leaves `config/` and filenames leaking PII into `agy` logs.
2. **Co-locating `foo.bar` and `foo-REDACTED.bar` is not a security boundary:** If raw files and the PII config reside inside the same workspace `agy` can read (or if `agy` invokes the sanitizer), a single `ls`, `rg`, or debugging read leaks raw PII into training logs. Prompt rules ("only touch `*-REDACTED.*`") are honor-system, not isolation.
3. **Binary PDF → redacted PDF is brittle and unnecessary:** Scrubbing binary PDFs reliably without leaks in compressed streams, XMP metadata, embedded images, or 90°-rotated margin barcodes is fragile. Downstream Caspar does not consume binary PDFs—[`pdf_text.py`](src/caspar/pdf_text.py) only uses the locally extracted, upright, financial-summary allowlist-filtered text layer.
4. **Destructive scrubbing breaks routing; re-sanitizing breaks deterministic IDs:**
   - Blank `[REDACTED]` replacement breaks multi-account `account_column` routing and consolidated multi-account PDFs; known identifiers need **consistent, injective pseudonymization** (`Z12-345678 → acct_brokerage_1`).
   - Because Caspar derives `file_sha256`, `statement_id`, and `txn_id` (via `dedup_fingerprint`) from ingested file contents, adding a new PII entry later and silently re-sanitizing historical files shifts historical hashes and `txn_id`s—breaking `validate`, `backtest`, and `config/overrides.yaml` references.
5. **Onboarding & unknown-PII gap:** A config-derived blocklist misses a brand-new bank's account/card suffix *before* onboarding, plus PII never configured in Caspar at all (mailing addresses, employers, doctors/clinics, landlords, Zelle/Venmo person names, schools).
6. **Threat-model ceiling (De-identification vs. financial secrecy):** Even perfect identity scrubbing must preserve **exact monetary amounts and merchant names** so Caspar can reconcile and categorize. This protects *identity linkability*, not secrecy of net worth, income, or spending profile.

#### Concrete Approaches That Address These Flaws

- **Approach 1 — Two-Zone "Sanitized Mirror" + Pure Option B Downstream**
  Physically split a **Private Raw Vault** (never exposed to `agy`) from a **Clean Caspar Workspace** (where `agy` operates):

  ```text
  [Private Raw Vault (never exposed to agy)]        [Clean Caspar Workspace (agy operates here)]
    ~/finance-raw/                                    ~/caspar-data/
    ├── pii_vault.yaml  (real names, addresses,       ├── config/         (pseudonymous IDs/labels only)
    │    account #s, emails, phones -> aliases)       ├── statements/     (sanitized .csv + .pdf.txt)
    ├── raw_statements/<source_dir>/<YYYY>/           ├── ledger/caspar.db
    └── sanitize_manifest.json (raw <-> clean SHA)    └── state/          (durable AI facts, plain text)
             │
             └──── local `caspar-prep` (run by USER in local shell, not agy) ────▶
  ```

  Key mechanics:
  - **Zero PII in `config/` or filenames:** `config/household.yaml` and `config/accounts.yaml` contain only pseudonymous IDs/labels (`member_1` / `Person A`, `acct_checking_1` / `Main Checking`). `caspar-prep` renames mirrored files to clean deterministic names (e.g., `2026-10_a1b2c3.csv`, `2026-10_d4e5f6.pdf.txt`).
  - **PDF → `.pdf.txt` instead of redacted PDF:** `caspar-prep` runs [`extract_digital_pdf_text`](src/caspar/pdf_text.py) (dropping rotated margin text and applying the financial-summary allowlist that drops mailing addresses/salutations) plus Pass 1 + Pass 2 pseudonymization, emitting plain UTF-8 `.pdf.txt`. CSVs are rewritten cell-by-cell using Python's `csv` parser.
  - **Freeze-on-emit hash stability:** `caspar-prep` is append-only; once a raw file's SHA-256 is recorded in `sanitize_manifest.json` and mirrored, it is not silently overwritten when `pii_vault.yaml` grows (retroactive re-sanitizing requires an explicit rebuild/migration).
  - **Local terminal audit gate (no PII to `agy`):** User runs `caspar-prep` directly in a local shell before starting `agy`. It prints local warnings for Pass 2 hits (`NUM_01`, `EMAIL_01`, `PHONE_01`) or suspected new account suffixes so `pii_vault.yaml` can be updated *before* mirroring.
  - **Pure Option B downstream + optional local `caspar-unmask`:** Inside the clean workspace, Caspar drops all per-job redaction/tokenization (`export-ai`/`import-ai` `.redaction_maps/`), uses durable plain-text AI facts + `caspar rebuild`, and lets `agy` read anything safely. An optional local `caspar-unmask` helper restores real display names in final reports outside `agy`.

- **Approach 2 — Same-Machine Pre-Sanitization with Separate Directories + Scoped Access**
  - Same `caspar-prep` + `.pdf.txt` + audit-gate pipeline as Approach 1, keeping the raw vault outside `agy`'s workspace (e.g., `~/.local/share/caspar-raw/` → `~/caspar-data/`).
  - **Boundary caveat:** Strong only if `agy` runs in a VM/project sandbox that strictly mounts `~/caspar-data/` and cannot read `$HOME`; weak if `agy` has unrestricted local shell access to the machine.

- **Approach 3 — Skip File Sanitization; Fix Data Policy Upstream + Pure Option B**
  - If even exact balances, net worth, or personal/medical merchants must not enter training logs, upfront file sanitization cannot solve it. Instead: keep `agy` training-enabled runs strictly on **synthetic repo fixtures**, run live household ops with **training/data-sharing disabled** (or via a zero-retention/local model), and take **pure Option B** with no file-sanitization layer.

### 2.3 Comparison Matrix

| Option / Approach | Protects Identity PII in `agy`? | Protects Net Worth / Merchants in `agy`? | False-Security Risk | Code & Ops Complexity | `agy` UX |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Current (`0065d9d`)** | No (raw access + stdout) | No | **High** | High | Medium |
| **Option A (Dual-mode)** | No | No | Low | **Highest** | High |
| **Option B (Drop redaction)** | No | No | Low | **Lowest** | **Highest** |
| **Option C (Strict-privacy `agy`)** | Partial (leaky stdout/OS access) | Partial | **High** | High+ | Low |
| **Approach 1 (Two-Zone Mirror + Option B)** | **Yes** (subject to audit gate) | No | Low (physical split) | Medium (prep boundary, simple core) | **High** |
| **Approach 2 (Same-machine separate dirs)** | **Only if OS/VM-sandboxed** | No | Medium | Medium | High |
| **Approach 3 (Policy/model fix + Option B)** | **Yes** (upstream) | **Yes** (upstream) | Low | **Lowest** | **Highest** |

---

## 3. Decisions to Make

1. **Threat-model boundary:** Is **identity de-identification** (hiding real names, addresses, account/card numbers, emails, phones, personal payees while exposing exact balances and generic merchants) sufficient, or must **exact amounts and sensitive merchants** also stay out of training logs?
2. **`agy` data-sharing & session split:** Can training/development data sharing be turned off (or a zero-retention/local model used) for live household finance runs while keeping code development in `agy` strictly on synthetic fixtures?
3. **Fate of per-job redaction (`export-ai` / `import-ai` / `.redaction_maps/`):** Retire completely once replaced by `agy`-first / Two-Zone (`Option B` / `Approach 1`), or retain a minimal redacted adapter for manual web-chat use (`Option A`)?
4. **Workspace topology:** Single workspace (`Option B`/`A`) vs. physically separated Private Raw Vault + Sanitized Mirror (`Approach 1`), and which pieces are Git-tracked?
5. **Human-readable report output:** Are pseudonyms acceptable in `reports/*.md` under `Approach 1`, or should a local `caspar-unmask` post-processor swap real names back in locally?
6. **Prioritization of durable de-tokenized AI facts:** Should we build the durable plain-text cache (`statement_anchors`, reconcile patches, AI classifications, `proposed_rules[]` promotion, `caspar rebuild`) first, since it pays off identically under Option B, Option A, and Approach 1?

---

## 4. Open Questions

- **`pii_vault.yaml` schema & token collision rules:** How should short identifiers (e.g., 4-digit card suffixes `8492`) be matched in `caspar-prep` without corrupting monetary amounts, dates, or check numbers (e.g., restricting short-suffix matching to masked contexts like `****8492`, `ending in 8492`, or `account_column` cells)? Should institution names also be pseudonymized (`bank_1` vs. keeping `Chase`/`Fidelity`)—noting that CSV column layouts and PDF text phrasing often reveal the institution anyway?
- **Sensitive merchants / personal payees in CSVs:** Employer payroll names, medical clinics, therapists, landlords, schools, and Zelle/Venmo recipient names appear inside `raw_description`. How should `pii_vault.yaml` or Pass 2 scrub them (e.g., `PAYROLL_EMPLOYER_1`, `ZELLE_CONTACT_01`, `MEDICAL_PROVIDER_01`) while preserving enough signal for accurate categorization?
- **Multi-page `.pdf.txt` scope (`extract` vs. `reconcile`):** Summary pages 1–2 suffice for `extract` anchors, whereas `reconcile` diagnostics sometimes need transaction lines on pages 3+. Should `.pdf.txt` extract allowlist-filtered summary pages only, or all pages filtered by financial-summary allowlist + Pass 1/Pass 2 pseudonymization?
- **Verbatim PDF grounding (`pdf_text.py`) & manual paired `ingest`:** Under `Approach 1`, Caspar only sees `.pdf.txt` in the clean workspace. Should `verify_verbatim_grounding` operate directly on `.pdf.txt`, and should the zero-AI manual paired `caspar ingest --pdf ... --period ... --opening ... --closing ...` path enforce the same verbatim grounding gate?
- **Hash provenance & retroactive re-sanitization:** Under `Approach 1`, Caspar's `file_sha256` hashes the sanitized file in `statements/`, while `sanitize_manifest.json` maps `raw_sha256 ↔ clean_sha256`. If a user discovers leaked PII in an older sanitized CSV/text file, updates `pii_vault.yaml`, and forces a re-sanitize + `caspar rebuild`, how do `txn_id` references in `config/overrides.yaml` and `config/life_events.yaml` migrate cleanly when `raw_description` (and thus `dedup_fingerprint`) changes?
- **Sanitized filenames vs. CSV profile `filename_patterns`:** If `caspar-prep` strips PII from filenames (e.g., `Chase8492_Activity_202610.csv`), how should clean filenames preserve non-PII profile matching hints (such as `activity` / `positions`) without leaking institution/account PII?
- **New-account onboarding flow under Two-Zone:** When a brand-new bank account statement arrives, does the user manually register its account number/name aliases in `pii_vault.yaml` before running `caspar-prep`, or should `caspar-prep` detect unknown `NUM_XX` / account patterns locally and interactively prompt to name an alias before emitting to the clean workspace?

---

## 5. Lines of Investigation

1. **Local PII surface-area audit (outside training-enabled `agy`):** Run a quick local read-only audit over real household CSVs and PDFs to measure what real-world identifiers appear (names, addresses, employers, medical/Zelle descriptions, filenames, rotated text, pages 3+) and where `pdf_text.py`'s allowlist or Pass 1/Pass 2 regexes miss or over-redact.
2. **Verify `agy` privacy & sandbox boundaries:** Confirm exact data-retention / training toggles available on the user's `agy` / Gemini setup, and verify whether workspace/VM isolation can physically deny `agy` access to a local raw directory (`Approach 1` vs. `Approach 2`).
3. **Prototype `caspar-prep` on synthetic fixtures:** Build and test a minimal cell-by-cell CSV pseudonymizer + `.pdf.txt` allowlist extractor + terminal Pass-2 audit gate against synthetic multi-account and dual-table brokerage fixtures to verify `account_column` routing, `filename_patterns` preservation, and verbatim PDF grounding.
4. **Design re-sanitization & `txn_id` migration semantics:** Compare strict freeze-on-emit vs. explicit `caspar-prep --resanitize` outputting an old-`txn_id` → new-`txn_id` migration map for `config/overrides.yaml` and `config/life_events.yaml`.
5. **Design durable plain-text AI facts + `caspar rebuild` + `agy` ergonomics:** Regardless of whether upfront sanitization (`Approach 1`) or policy-level isolation (`Option B`) is chosen, specify the plain-text storage schema for verified `statement_anchors`, `reconcile` patches, `ai_classifications`, `proposed_rules[]` → `caspar rule add` promotion, `--json` CLI output, and `caspar inspect-pdf` in [`SPEC.md`](SPEC.md).
6. **Refactor/deletion impact audit:** Map out exact code and test surface (`ai_jobs.py`, `redaction.py`, `onboard.py`, `ingest.py`, `backtest.py`, `tests/test_cli_flows.py`) impacted if per-job tokenization is retired (`Option B` / `Approach 1`) vs. kept as an adapter (`Option A`).
