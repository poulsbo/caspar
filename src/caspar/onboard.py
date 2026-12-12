"""Two-step orthogonal account & CSV profile onboarding (config-only writes)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, assert_type

from pydantic import ValidationError as PydanticValidationError

from caspar.ingest import build_paired_statement
from caspar.models import (
    Account,
    AccountsConfig,
    AiJobType,
    CasparError,
    CsvProfile,
    CsvProfileKind,
    LoggedInputFile,
    OnboardAccountResult,
    OnboardCsvProfileProposal,
    ReconciliationStatus,
    WorkspaceConfig,
)
from caspar.ops_log import save_applied_ai_result
from caspar.parsers import match_csv_profile, split_csv_sections_with_lines
from caspar.pdf_text import extract_digital_pdf_text, verify_verbatim_grounding
from caspar.reconcile import compute_file_sha256, reconcile_statement
from caspar.redaction import (
    SCHEMA_VERSION,
    ExportedJobInfo,
    JobRedactor,
    detokenize_markdown,
    extract_result_json,
    load_redaction_map,
    mark_redaction_map_applied,
    new_job_id,
    save_redaction_map,
    write_ai_bundle,
)
from caspar.workspace import resolve_statement_file, write_yaml_atomic

if TYPE_CHECKING:
    from pathlib import Path

    from caspar.redaction import RedactionMap

CSV_SAMPLE_HEAD_LINES: Final[int] = 25
CSV_SAMPLE_TAIL_LINES: Final[int] = 15
CSV_SECTION_HEAD_LINES: Final[int] = 10
CSV_SECTION_TAIL_LINES: Final[int] = 4


@dataclass(frozen=True, slots=True)
class OnboardFinishSummary:
    """Summary returned by strictly orthogonal `caspar onboard finish` (config-only writes)."""

    job_id: str
    account_id: str
    created_account: bool
    saved_profiles: tuple[Path, ...]
    reconciliation_summary: str
    warnings: tuple[str, ...] = ()
    applied_result_file: str | None = None
    logged_inputs: tuple[LoggedInputFile, ...] = ()


def _sample_csv_text(csv_path: Path) -> str:
    """Extract a compact raw sample of a CSV file (or every blank-line-separated section) for onboarding."""
    lines = csv_path.read_bytes().decode("utf-8-sig").splitlines()
    sections = split_csv_sections_with_lines(lines)
    if len(sections) > 1:
        parts: list[str] = []
        for sec_idx, sec_lines in enumerate(sections, start=1):
            parts.append(f"--- Table Section {sec_idx} ({len(sec_lines)} line(s)) ---")
            if len(sec_lines) <= CSV_SECTION_HEAD_LINES + CSV_SECTION_TAIL_LINES:
                parts.extend(f"{line_no}: {text}" for line_no, text in sec_lines)
            else:
                parts.extend(f"{line_no}: {text}" for line_no, text in sec_lines[:CSV_SECTION_HEAD_LINES])
                omitted_sec = len(sec_lines) - CSV_SECTION_HEAD_LINES - CSV_SECTION_TAIL_LINES
                parts.append(f"... ({omitted_sec} middle line(s) omitted in section {sec_idx}) ...")
                parts.extend(f"{line_no}: {text}" for line_no, text in sec_lines[-CSV_SECTION_TAIL_LINES:])
        return "\n".join(parts)

    if len(lines) <= CSV_SAMPLE_HEAD_LINES + CSV_SAMPLE_TAIL_LINES:
        return "\n".join(f"{idx}: {line}" for idx, line in enumerate(lines, start=1))
    head = [f"{idx}: {line}" for idx, line in enumerate(lines[:CSV_SAMPLE_HEAD_LINES], start=1)]
    tail_start = len(lines) - CSV_SAMPLE_TAIL_LINES + 1
    tail = [f"{idx}: {line}" for idx, line in enumerate(lines[tail_start - 1 :], start=tail_start)]
    omitted = len(lines) - CSV_SAMPLE_HEAD_LINES - CSV_SAMPLE_TAIL_LINES
    return "\n".join([*head, f"... ({omitted} middle line(s) omitted) ...", *tail])


def export_onboard_job(
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    *,
    pdf_path: Path,
    existing_account_id: str | None = None,
    new_account: Account | None = None,
    csv_path: Path | None = None,
    positions_csv_path: Path | None = None,
    activity_csv_path: Path | None = None,
    bundle_format: Literal["zip", "md"] = "md",
    summary_pages: int = 2,
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Step 1 (`caspar onboard start`): redact CSV sample(s) + PDF summary text into an offline AI job."""
    if (existing_account_id is None) == (new_account is None):
        raise CasparError("Provide either --account <existing_account_id> OR new-account flags, not both.")
    if positions_csv_path is None and csv_path is None:
        raise CasparError("onboard start requires --csv <path> or --positions-csv <path> alongside --pdf <path>.")

    acct_map = {a.account_id: a for a in config.accounts.accounts}
    member_ids = {m.member_id for m in config.household.members}
    target_account: Account

    resolved_pdf, pdf_rel, file_source_dir = resolve_statement_file(pdf_path, statements_dir)

    if existing_account_id is not None:
        if existing_account_id not in acct_map:
            raise CasparError(f"Account {existing_account_id!r} not found in config/accounts.yaml.")
        target_account = acct_map[existing_account_id]
        expected_sdir = target_account.resolved_source_dir()
        if expected_sdir != file_source_dir:
            raise CasparError(
                f"Account {target_account.account_id!r} uses source_dir {expected_sdir!r}, "
                f"which does not match {pdf_rel!r} inside {file_source_dir!r}."
            )
    else:
        assert new_account is not None
        if new_account.account_id in acct_map:
            raise CasparError(
                f"Account {new_account.account_id!r} already exists in config/accounts.yaml; "
                "pass --account instead of new-account flags."
            )
        for mid in new_account.ownership:
            if mid not in member_ids:
                raise CasparError(f"Unknown member_id {mid!r} in --ownership")
        if (
            new_account.default_member_attribution != "shared"
            and new_account.default_member_attribution not in member_ids
        ):
            raise CasparError(f"Invalid --default-member {new_account.default_member_attribution!r}")
        if new_account.source_dir is None:
            new_account = new_account.model_copy(update={"source_dir": file_source_dir})
        elif new_account.source_dir != file_source_dir:
            raise CasparError(
                f"New account source_dir {new_account.source_dir!r} does not match "
                f"{pdf_rel!r} inside {file_source_dir!r}."
            )
        target_account = new_account

    csv_inputs: list[tuple[str, str, Path]] = []  # (alias, role, resolved_path)
    if positions_csv_path is not None:
        pos_p, _, _ = resolve_statement_file(
            positions_csv_path,
            statements_dir,
            expected_source_dir=file_source_dir,
        )
        csv_inputs.append(("positions_csv", "positions", pos_p))
        if activity_csv_path is not None:
            act_p, _, _ = resolve_statement_file(
                activity_csv_path,
                statements_dir,
                expected_source_dir=file_source_dir,
            )
            csv_inputs.append(("activity_csv", "activity", act_p))
    else:
        assert csv_path is not None
        c_p, _, _ = resolve_statement_file(
            csv_path,
            statements_dir,
            expected_source_dir=file_source_dir,
        )
        csv_inputs.append(("transactions_csv", "transactions", c_p))

    pdf_extract = extract_digital_pdf_text(resolved_pdf, summary_pages=summary_pages)

    job_id = new_job_id("onboard")
    extra_accts = [new_account] if new_account is not None else []
    redactor = JobRedactor(job_id, AiJobType.ONBOARD_ACCOUNT.value, config, extra_accounts=extra_accts)
    if new_account is not None:
        redactor.set_pending_new_account(new_account)

    acct_token = redactor.account_token(target_account.account_id)
    pdf_sha = compute_file_sha256(resolved_pdf.read_bytes())
    redactor.register_file_hash("pdf", pdf_sha)
    redactor.register_pdf_grounding("pdf", pdf_extract.grounding_numbers, pdf_extract.grounding_dates)

    csv_samples_payload: list[dict[str, object]] = []
    for alias, role, c_path in csv_inputs:
        c_sha = compute_file_sha256(c_path.read_bytes())
        redactor.register_file_hash(alias, c_sha)
        redacted_sample = redactor.redact_text(_sample_csv_text(c_path))
        csv_samples_payload.append(
            {
                "csv_alias": alias,
                "role": role,
                "redacted_filename_hint": redactor.redact_text(c_path.name),
                "sample_lines": redacted_sample,
            }
        )

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.ONBOARD_ACCOUNT.value,
        "schema_version": SCHEMA_VERSION,
        "account": {
            "account_token": acct_token,
            "type": target_account.type.value,
            "currency": target_account.currency,
        },
        "csv_samples": csv_samples_payload,
        "pdf_summary_pages": {
            "pages_included": pdf_extract.summary_pages_used,
            "total_pages": pdf_extract.page_count,
            "redacted_text": redactor.redact_text(pdf_extract.summary_text),
        },
    }
    schema: dict[str, object] = dict(OnboardAccountResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Account & CSV Profile Onboarding (Step 1 of 2)\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Inspect the redacted CSV sample(s) and redacted PDF summary page(s) to propose:\n"
        "  1. Exact declarative `csv_profiles[]` matching Caspar's CSV schema (one profile per CSV alias; "
        "or two profiles with `table_section: 1` and `table_section: 2` if a single brokerage CSV stacks "
        "holdings and transactions).\n"
        "  2. Authoritative `pdf_summary` (`period_start`, `period_end`, `currency`, `opening_balance`, "
        "`closing_balance`, optional `total_credits` / `total_debits`) so Caspar can mathematically prove "
        "your proposed CSV profile reconciles before saving any config.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json` (no extra properties).\n"
        f"  2. Use exact `account_token` (`{acct_token}`) and exact `csv_alias` values from `payload.json`.\n"
        "  3. Prefer Posted/Settlement Date over Transaction Date for `date_column`. If the CSV is a "
        "statement-scoped download whose single date column is Transaction Date (so early rows may predate "
        "`period_start` by 1-3 days), set `slice_to_period: false`.\n"
        "  4. Sign convention: Caspar requires outflows negative (`-`), inflows positive (`+`), "
        "asset balances positive (`>= 0`), liability/credit-card balances negative (`<= 0`). "
        "Use `amount_column` + `negate_amount: true|false`, OR paired unsigned `debit_column` + `credit_column`.\n"
        "  5. If the CSV includes an account column covering multiple accounts, set `account_column` "
        "(so one profile works across all accounts in that institution's exports). For non-ticker retirement "
        "holdings without a symbol column, omit `symbol_column` and set `name_column`. For checking/CMA accounts "
        "backed by a core money-market fund (e.g., SPAXX/FDRXX), add `ignore_row_patterns` for core-fund "
        "reinvestment sweeps so they do not offset cash dividends. For brokerage Activity CSVs, populate "
        "`transfer_row_patterns` to auto-tag internal trades, reinvestments, and money-market sweeps.\n"
        "  6. Copy every number and date in `pdf_summary` verbatim from `pdf_summary_pages.redacted_text` "
        "(when a statement prints a prior-period closing date such as `Value on 09/30/2026` through "
        "`Value on 10/31/2026`, set `period_start` to the next day, e.g. `2026-10-01`, so prior-period "
        "closing-day transactions are excluded).\n"
        "  7. **Privacy:** All PII and PDF text were redacted locally; no raw PDF is attached.\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = write_ai_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.ONBOARD_ACCOUNT,
        output_path=written,
        item_count=len(csv_inputs),
        redaction_stats=redactor.audit_stats(),
    )


def _proposal_to_csv_profile(
    prop: OnboardCsvProfileProposal,
    account_id: str,
    rmap: RedactionMap,
    *,
    source_dir: str,
) -> CsvProfile:
    """Convert an AI onboarding proposal into a strictly validated CsvProfile."""
    if prop.source_dir is not None and prop.source_dir != source_dir:
        raise CasparError(
            f"Proposed CSV profile {prop.profile_id!r} specifies source_dir={prop.source_dir!r}, "
            f"which conflicts with account source_dir {source_dir!r}."
        )
    patterns = [detokenize_markdown(p, rmap) for p in prop.filename_patterns]
    return CsvProfile(
        profile_id=prop.profile_id,
        kind=prop.kind,
        source_dir=source_dir,
        account_id=None if prop.account_column is not None else account_id,
        account_column=prop.account_column,
        filename_patterns=patterns,
        delimiter=prop.delimiter,
        skip_rows=prop.skip_rows,
        has_header=prop.has_header,
        header_row_pattern=prop.header_row_pattern,
        stop_at_blank_row=prop.stop_at_blank_row,
        stop_row_pattern=prop.stop_row_pattern,
        table_section=prop.table_section,
        ignore_row_patterns=list(prop.ignore_row_patterns),
        date_column=prop.date_column,
        date_format=prop.date_format,
        date_extract_regex=prop.date_extract_regex,
        slice_to_period=prop.slice_to_period,
        description_column=prop.description_column,
        amount_column=prop.amount_column,
        negate_amount=prop.negate_amount,
        debit_column=prop.debit_column,
        credit_column=prop.credit_column,
        category_hint_column=prop.category_hint_column,
        card_member_column=prop.card_member_column,
        running_balance_column=prop.running_balance_column,
        currency_column=prop.currency_column,
        opening_balance_column=prop.opening_balance_column,
        closing_balance_column=prop.closing_balance_column,
        transfer_row_patterns=list(prop.transfer_row_patterns),
        symbol_column=prop.symbol_column,
        name_column=prop.name_column,
        quantity_column=prop.quantity_column,
        unit_price_column=prop.unit_price_column,
        market_value_column=prop.market_value_column,
        asset_class_column=prop.asset_class_column,
        cash_row_patterns=list(prop.cash_row_patterns),
    )


def apply_onboard_job(
    result_path: Path,
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    *,
    pdf_path: Path,
    csv_path: Path | None = None,
    positions_csv_path: Path | None = None,
    activity_csv_path: Path | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> OnboardFinishSummary:
    """Step 2 (`caspar onboard finish`): prove CSV profile reconciles with PDF and write config ONLY."""
    raw_obj = extract_result_json(result_path)
    try:
        result = OnboardAccountResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid onboard_account JSON:\n{exc}") from exc
    assert_type(result, OnboardAccountResult)

    rmap = load_redaction_map(data_dir, result.job_id)
    if rmap.job_type != AiJobType.ONBOARD_ACCOUNT.value:
        raise CasparError(f"Redaction map job_type ({rmap.job_type!r}) does not match onboard_account.")
    if rmap.applied:
        raise CasparError(f"Onboarding job {result.job_id!r} has already been applied; refusing reuse.")

    if result.account_token not in rmap.accounts:
        raise CasparError(f"Unrecognized account_token {result.account_token!r} for job {result.job_id!r}")
    account_id = rmap.accounts[result.account_token]

    acct_map = {a.account_id: a for a in config.accounts.accounts}
    creating_account = rmap.pending_new_account is not None and rmap.pending_new_account.account_id == account_id
    if creating_account:
        assert rmap.pending_new_account is not None
        target_account = rmap.pending_new_account
        if account_id in acct_map and not force:
            raise CasparError(f"Account {account_id!r} already exists in config/accounts.yaml.")
    else:
        if account_id not in acct_map:
            raise CasparError(f"Account {account_id!r} not found in config/accounts.yaml.")
        target_account = acct_map[account_id]

    expected_sdir = target_account.resolved_source_dir()

    # Verify supplied files reside under <statements_dir>/<source_dir>/ and match Step 1 SHA-256 hashes
    supplied_files: dict[str, Path] = {}
    supplied_rels: dict[str, str] = {}
    resolved_pdf, pdf_rel, _ = resolve_statement_file(
        pdf_path,
        statements_dir,
        expected_source_dir=expected_sdir,
    )
    supplied_files["pdf"] = resolved_pdf
    supplied_rels["pdf"] = pdf_rel

    if positions_csv_path is not None:
        pos_p, pos_rel, _ = resolve_statement_file(
            positions_csv_path,
            statements_dir,
            expected_source_dir=expected_sdir,
        )
        supplied_files["positions_csv"] = pos_p
        supplied_rels["positions_csv"] = pos_rel
        if activity_csv_path is not None:
            act_p, act_rel, _ = resolve_statement_file(
                activity_csv_path,
                statements_dir,
                expected_source_dir=expected_sdir,
            )
            supplied_files["activity_csv"] = act_p
            supplied_rels["activity_csv"] = act_rel
    elif csv_path is not None:
        c_p, c_rel, _ = resolve_statement_file(
            csv_path,
            statements_dir,
            expected_source_dir=expected_sdir,
        )
        supplied_files["transactions_csv"] = c_p
        supplied_rels["transactions_csv"] = c_rel
    else:
        raise CasparError("onboard finish requires --csv <path> or --positions-csv <path> alongside --pdf <path>.")

    if set(supplied_files.keys()) != set(rmap.file_hashes.keys()):
        raise CasparError(
            f"File inputs for onboard finish ({sorted(supplied_files.keys())}) do not match "
            f"files sampled in onboard start ({sorted(rmap.file_hashes.keys())})."
        )
    supplied_shas: dict[str, str] = {}
    for alias, path_val in supplied_files.items():
        actual_sha = compute_file_sha256(path_val.read_bytes())
        expected_sha = rmap.file_hashes[alias]
        if actual_sha != expected_sha:
            raise CasparError(
                f"File mismatch for {alias!r} ({path_val.name}): SHA-256 does not match the file sampled "
                f"in `caspar onboard start` ({result.job_id}). Pass the exact same file pair."
            )
        supplied_shas[alias] = actual_sha

    # Gate 1: Verbatim PDF text-layer grounding
    verify_verbatim_grounding(
        rmap.pdf_grounding_numbers.get("pdf", ()),
        rmap.pdf_grounding_dates.get("pdf", ()),
        amounts=[
            ("opening_balance", result.pdf_summary.opening_balance),
            ("closing_balance", result.pdf_summary.closing_balance),
            ("total_credits", result.pdf_summary.total_credits),
            ("total_debits", result.pdf_summary.total_debits),
        ],
        dates=[
            ("period_start", result.pdf_summary.period_start),
            ("period_end", result.pdf_summary.period_end),
        ],
        source_label=resolved_pdf.name,
    )

    # Gate 2: Materialize & validate proposed CSV profiles + collision checks
    existing_profile_ids = {p.profile_id for p in config.csv_profiles}
    proposed_profiles: list[tuple[str, CsvProfile]] = []
    seen_new_ids: set[str] = set()
    for prop in result.csv_profiles:
        if prop.csv_alias not in supplied_files or prop.csv_alias == "pdf":
            raise CasparError(f"Proposed CSV profile references unknown csv_alias {prop.csv_alias!r}")
        if prop.profile_id in seen_new_ids:
            raise CasparError(f"Duplicate profile_id {prop.profile_id!r} in onboard result")
        if prop.profile_id in existing_profile_ids and not force:
            raise CasparError(
                f"CSV profile {prop.profile_id!r} already exists in config/csv_profiles/ (pass --force to overwrite)."
            )
        seen_new_ids.add(prop.profile_id)
        try:
            prof = _proposal_to_csv_profile(prop, account_id, rmap, source_dir=expected_sdir)
        except PydanticValidationError as exc:
            raise CasparError(f"Invalid proposed CSV profile {prop.profile_id!r}:\n{exc}") from exc
        proposed_profiles.append((prop.csv_alias, prof))

    # Ensure each supplied CSV uniquely matches its proposed profile without colliding with existing profiles
    combined_profiles = [
        *[p for p in config.csv_profiles if p.profile_id not in seen_new_ids],
        *[p for _, p in proposed_profiles],
    ]
    accounts_with_target = [*[a for a in config.accounts.accounts if a.account_id != account_id], target_account]
    for alias, prof in proposed_profiles:
        csv_file = supplied_files[alias]
        matched = match_csv_profile(
            csv_file,
            combined_profiles,
            required_kind=prof.kind,
            target_account=target_account,
            file_source_dir=expected_sdir,
            accounts=accounts_with_target,
        )
        if matched.profile_id != prof.profile_id:
            raise CasparError(
                f"Supplied CSV {csv_file.name!r} matched {matched.profile_id!r} instead of proposed "
                f"{prof.profile_id!r}; refine filename_patterns."
            )

    # Gate 3: Full local CSV parse + Cross-Source Arithmetic Reconciliation against PDF summary
    holdings_pair = next(((a, p) for a, p in proposed_profiles if p.kind == CsvProfileKind.HOLDINGS), None)
    txns_pair = next(((a, p) for a, p in proposed_profiles if p.kind == CsvProfileKind.TRANSACTIONS), None)

    if holdings_pair is not None:
        pos_alias, pos_prof = holdings_pair
        act_path = supplied_files[txns_pair[0]] if txns_pair is not None else None
        act_prof = txns_pair[1] if txns_pair is not None else None
        bundle = build_paired_statement(
            statements_dir=statements_dir,
            account=target_account,
            pdf_path=resolved_pdf,
            summary=result.pdf_summary,
            provenance=f"onboard-verify:{result.job_id}",
            positions_csv_path=supplied_files[pos_alias],
            positions_profile=pos_prof,
            activity_csv_path=act_path,
            activity_profile=act_prof,
        )
    else:
        assert txns_pair is not None
        txn_alias, txn_prof = txns_pair
        bundle = build_paired_statement(
            statements_dir=statements_dir,
            account=target_account,
            pdf_path=resolved_pdf,
            summary=result.pdf_summary,
            provenance=f"onboard-verify:{result.job_id}",
            csv_path=supplied_files[txn_alias],
            csv_profile=txn_prof,
        )

    recon = reconcile_statement(
        bundle.statement,
        excluded_boundary_txns=bundle.excluded_boundary_txns,
        account_type=target_account.type,
    )
    if recon.status != ReconciliationStatus.VERIFIED:
        if recon.status == ReconciliationStatus.UNVERIFIED_NO_BALANCE:
            raise CasparError(
                "Onboarding verification requires authoritative PDF balances to prove the CSV profile reconciles "
                "(missing opening_balance/closing_balance in pdf_summary)."
            )
        diag = "\n".join(f"  - {d}" for d in recon.diagnostics)
        raise CasparError(
            f"Onboarding reconciliation proof failed for {account_id!r} (delta={recon.delta} "
            f"{result.pdf_summary.currency}):\n{diag}\n"
            "No config files were written. Feed this diagnostic back to your AI chat "
            "and re-run `caspar onboard finish`."
        )

    logged_inputs: list[LoggedInputFile] = [
        LoggedInputFile(
            role="pdf" if alias == "pdf" else "csv",
            path=supplied_rels[alias],
            sha256=supplied_shas[alias],
        )
        for alias in sorted(supplied_files.keys())
    ]

    saved_paths: list[Path] = []
    applied_rel: str | None = None
    if not dry_run:
        if creating_account:
            updated_accounts = [
                *[a for a in config.accounts.accounts if a.account_id != target_account.account_id],
                target_account,
            ]
            updated_accounts.sort(key=lambda a: a.account_id)
            write_yaml_atomic(data_dir / "config" / "accounts.yaml", AccountsConfig(accounts=updated_accounts))

        profiles_dir = data_dir / "config" / "csv_profiles"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        for _, prof in proposed_profiles:
            dest_prof = profiles_dir / f"{prof.profile_id}.yaml"
            write_yaml_atomic(dest_prof, prof)
            saved_paths.append(dest_prof)

        mark_redaction_map_applied(data_dir, result.job_id)
        applied_rel, applied_sha = save_applied_ai_result(data_dir, result.job_id, raw_obj)
        logged_inputs.append(LoggedInputFile(role="ai_result", path=applied_rel, sha256=applied_sha))

    profile_transfers = sum(1 for t in bundle.statement.transactions if t.is_profile_transfer)
    recon_note = (
        f"VERIFIED (delta={recon.delta} {bundle.statement.currency}): "
        f"{len(bundle.statement.transactions)} txns ({profile_transfers} auto-tagged internal transfer), "
        f"{len(bundle.statement.holdings)} holdings"
    )
    return OnboardFinishSummary(
        job_id=result.job_id,
        account_id=account_id,
        created_account=creating_account,
        saved_profiles=tuple(saved_paths),
        reconciliation_summary=recon_note,
        warnings=bundle.warnings,
        applied_result_file=applied_rel,
        logged_inputs=tuple(logged_inputs),
    )
