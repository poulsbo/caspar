"""Offline Batch AI Job exporter & importer (extract, categorize, reconcile, review)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, assert_never, assert_type

from pydantic import ValidationError as PydanticValidationError

from caspar.analytics import (
    compute_cash_flow,
    compute_holdings_rollup,
    compute_net_worth,
    resolve_latest_month,
)
from caspar.ingest import build_paired_statement, commit_parsed_statement, validate_statement_for_commit
from caspar.models import (
    HIGH_CONFIDENCE_THRESHOLD,
    LOW_CONFIDENCE_THRESHOLD,
    Account,
    AccountType,
    AiJobType,
    AssetClass,
    BalanceSnapshot,
    BalanceSource,
    CasparError,
    CategorizeBatchResult,
    ClassificationOrigin,
    CsvProfileKind,
    ExtractStatementResult,
    HoldingSnapshot,
    LoggedInputFile,
    MonthlyReviewResult,
    ParsedHolding,
    ParsedStatement,
    ParsedTransaction,
    PdfSummaryAnchor,
    ReconcilePatchOp,
    ReconcileStatementResult,
    ReconciliationStatus,
    ReviewAnomalyItem,
    StoredMonthlyReview,
    TransactionRecord,
    WorkspaceConfig,
    utc_now,
)
from caspar.ops_log import save_applied_ai_result
from caspar.parsers import (
    discover_statement_files,
    match_csv_profile,
    match_dual_table_profiles,
    parse_csv_statement,
    parse_csv_statements,
)
from caspar.pdf_text import extract_digital_pdf_text, verify_verbatim_grounding
from caspar.reconcile import (
    build_dedup_fingerprints,
    build_life_event_txn_index,
    compute_file_sha256,
    find_transfer_pairs,
    make_holding_id,
    make_snapshot_id,
    make_txn_id,
    match_rule_for_transaction,
    normalize_merchant,
    reconcile_credit_card_payments,
    reconcile_statement,
    resolve_effective_classification,
    resolve_holding_unit_price,
)
from caspar.redaction import (
    SCHEMA_VERSION,
    ExportedJobInfo,
    JobRedactor,
    PairedInputRecord,
    RedactionMap,
    detokenize_markdown,
    extract_result_json,
    load_redaction_map,
    new_job_id,
    resolve_member_tokens,
    save_redaction_map,
    write_ai_bundle,
)
from caspar.workspace import resolve_statement_file

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from caspar.ingest import BuiltPairedStatement
    from caspar.models import StatementRecord
    from caspar.reconcile import ReconciliationResult
    from caspar.storage import LedgerStore

DEFAULT_FEW_SHOT_LIMIT: Final[int] = 50


@dataclass(frozen=True, slots=True)
class ImportedJobSummary:
    job_id: str
    job_type: AiJobType
    details: tuple[str, ...]
    proposed_rules_text: tuple[str, ...] = ()
    statement_ids: tuple[str, ...] = ()
    logged_inputs: tuple[LoggedInputFile, ...] = ()
    applied_result_file: str | None = None


@dataclass(frozen=True, slots=True)
class ReconcilePatchOutcome:
    """Deterministic outcome of staging reconcile_statement patches."""

    statement: StatementRecord
    balances: tuple[BalanceSnapshot, ...]
    holdings: tuple[HoldingSnapshot, ...]
    transactions: tuple[TransactionRecord, ...]
    reconciliation: ReconciliationResult


@dataclass(frozen=True, slots=True)
class ExplicitExtractPair:
    """Explicitly paired CSV(s) + PDF (or consolidated multi-account PDF) input."""

    pdf_path: Path
    csv_path: Path | None = None
    positions_csv_path: Path | None = None
    activity_csv_path: Path | None = None
    csv_profile_id: str | None = None
    positions_profile_id: str | None = None
    activity_profile_id: str | None = None
    account_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _FewShotCandidate:
    tier: int
    posted_date: date
    category_id: str
    dedup_key: str
    example: dict[str, object]


@dataclass(frozen=True, slots=True)
class _ExpandedExtractTarget:
    account_id: str
    pair_kind: str
    csv_rel: str | None = None
    positions_csv_rel: str | None = None
    activity_csv_rel: str | None = None
    csv_profile_id: str | None = None
    positions_profile_id: str | None = None
    activity_profile_id: str | None = None


def _build_few_shot_examples(
    config: WorkspaceConfig,
    transactions: Sequence[TransactionRecord],
    redactor: JobRedactor,
    limit: int = DEFAULT_FEW_SHOT_LIMIT,
) -> list[dict[str, object]]:
    """Select curated, post-override, PII-redacted few-shot examples balanced across categories."""
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)

    # Priority tiers: 0 = override, 1 = rule, 2 = high-confidence AI
    candidates: list[_FewShotCandidate] = []
    for txn in transactions:
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        if eff.is_internal_transfer or eff.category_id == "uncategorized":
            continue
        if eff.origin == ClassificationOrigin.OVERRIDE:
            tier = 0
            origin_str = "override"
        elif eff.origin == ClassificationOrigin.RULE:
            tier = 1
            origin_str = "rule"
        elif (
            eff.origin == ClassificationOrigin.AI
            and txn.ai_confidence is not None
            and txn.ai_confidence >= HIGH_CONFIDENCE_THRESHOLD
        ):
            tier = 2
            origin_str = "ai_confirmed"
        else:
            continue

        member_tokens: str | list[str]
        if eff.member_ids == "shared":
            member_tokens = "shared"
        else:
            member_tokens = [redactor.member_token(mid) for mid in eff.member_ids]

        norm_merchant = redactor.redact_text(txn.normalized_merchant)
        dedup_key = f"{norm_merchant.lower()}|{eff.category_id}|{member_tokens}"
        example: dict[str, object] = {
            "normalized_merchant": norm_merchant,
            "raw_description": redactor.redact_text(txn.raw_description),
            "account_token": redactor.account_token(txn.account_id),
            "amount": format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0",
            "currency": txn.currency,
            "effective_category_id": eff.category_id,
            "effective_member_tokens": member_tokens,
            "origin": origin_str,
        }
        candidates.append(
            _FewShotCandidate(
                tier=tier,
                posted_date=txn.posted_date,
                category_id=eff.category_id,
                dedup_key=dedup_key,
                example=example,
            )
        )

    # Sort by priority tier ascending, then most recent date descending
    candidates.sort(key=lambda item: (item.tier, -item.posted_date.toordinal()))

    # Deduplicate and round-robin across categories for balanced representation
    seen_keys: set[str] = set()
    by_category: dict[str, list[dict[str, object]]] = {}
    for cand in candidates:
        if cand.dedup_key in seen_keys:
            continue
        seen_keys.add(cand.dedup_key)
        by_category.setdefault(cand.category_id, []).append(cand.example)

    selected: list[dict[str, object]] = []
    cat_keys = sorted(by_category.keys())
    idx = 0
    while len(selected) < limit and cat_keys:
        next_keys: list[str] = []
        for cat_id in cat_keys:
            bucket = by_category[cat_id]
            if idx < len(bucket) and len(selected) < limit:
                selected.append(bucket[idx])
                if idx + 1 < len(bucket):
                    next_keys.append(cat_id)
        cat_keys = next_keys
        idx += 1

    return selected


def _expand_single_bound_with_accounts(
    bound_entry: _ExpandedExtractTarget,
    requested_accounts: tuple[str, ...],
    profile_id: str,
) -> list[_ExpandedExtractTarget]:
    """Honor --account alongside a single-account CSV profile (allowing extra coarse PDF-only accounts)."""
    bound_id = bound_entry.account_id
    if not requested_accounts:
        return [bound_entry]
    if bound_id not in requested_accounts:
        raise CasparError(
            f"--account {', '.join(requested_accounts)!r} conflicts with CSV profile {profile_id!r} "
            f"(bound to {bound_id!r})"
        )
    return [
        bound_entry if aid == bound_id else _ExpandedExtractTarget(account_id=aid, pair_kind="pdf_balance_summary")
        for aid in requested_accounts
    ]


def _expand_extract_pair_targets(
    pair: ExplicitExtractPair,
    statements_dir: Path,
    file_source_dir: str,
    config: WorkspaceConfig,
    acct_map: dict[str, Account],
) -> list[_ExpandedExtractTarget]:
    """Expand an ExplicitExtractPair into one or more per-account paired or PDF-only extraction entries."""
    seen_requested: set[str] = set()
    for aid in pair.account_ids:
        if aid not in acct_map:
            raise CasparError(f"Unknown --account {aid!r} (not in config/accounts.yaml)")
        if acct_map[aid].resolved_source_dir() != file_source_dir:
            raise CasparError(
                f"Account {aid!r} uses source_dir {acct_map[aid].resolved_source_dir()!r}, "
                f"which does not match {pair.pdf_path.name!r} inside {file_source_dir!r}."
            )
        if aid in seen_requested:
            raise CasparError(f"Duplicate --account {aid!r} supplied for {pair.pdf_path.name!r}")
        seen_requested.add(aid)

    single_target = acct_map[pair.account_ids[0]] if len(pair.account_ids) == 1 else None

    # Case 1: Brokerage Positions CSV (+ optional Activity CSV) + PDF
    if pair.positions_csv_path is not None:
        pos_p, pos_rel, _ = resolve_statement_file(
            pair.positions_csv_path,
            statements_dir,
            expected_source_dir=file_source_dir,
        )
        pos_prof = match_csv_profile(
            pos_p,
            config.csv_profiles,
            pair.positions_profile_id,
            required_kind=CsvProfileKind.HOLDINGS,
            target_account=single_target,
            file_source_dir=file_source_dir,
            accounts=config.accounts.accounts,
        )
        act_p: Path | None = None
        act_rel: str | None = None
        if pair.activity_csv_path is not None:
            act_p, act_rel, _ = resolve_statement_file(
                pair.activity_csv_path,
                statements_dir,
                expected_source_dir=file_source_dir,
            )
        act_prof = (
            match_csv_profile(
                act_p,
                config.csv_profiles,
                pair.activity_profile_id,
                required_kind=CsvProfileKind.TRANSACTIONS,
                target_account=single_target,
                file_source_dir=file_source_dir,
                accounts=config.accounts.accounts,
            )
            if act_p is not None
            else None
        )
        if pos_prof.account_id is not None:
            if pos_prof.account_id not in acct_map:
                raise CasparError(f"Holdings profile {pos_prof.profile_id!r} must reference a configured account_id")
            if acct_map[pos_prof.account_id].resolved_source_dir() != file_source_dir:
                raise CasparError(
                    f"Account {pos_prof.account_id!r} uses source_dir "
                    f"{acct_map[pos_prof.account_id].resolved_source_dir()!r}, which does not match {pos_rel!r}."
                )
            if act_prof is not None and act_prof.account_id is not None and act_prof.account_id != pos_prof.account_id:
                raise CasparError(
                    f"Activity CSV profile {act_prof.profile_id!r} is bound to {act_prof.account_id!r}, "
                    f"which conflicts with holdings profile {pos_prof.profile_id!r} ({pos_prof.account_id!r})"
                )
            pair_kind = "brokerage_positions_and_activity" if act_p is not None else "brokerage_positions"
            return _expand_single_bound_with_accounts(
                _ExpandedExtractTarget(
                    account_id=pos_prof.account_id,
                    pair_kind=pair_kind,
                    positions_csv_rel=pos_rel,
                    activity_csv_rel=act_rel,
                    positions_profile_id=pos_prof.profile_id,
                    activity_profile_id=act_prof.profile_id if act_prof is not None else None,
                ),
                pair.account_ids,
                pos_prof.profile_id,
            )
        # Multi-account Positions CSV: slice per requested --account so unconfigured rows do not block export
        if pair.account_ids:
            target_ids = list(pair.account_ids)
        else:
            parsed_pos = parse_csv_statements(pos_p, pos_prof, config)
            target_ids = sorted({s.account_id for s in parsed_pos})

        entries: list[_ExpandedExtractTarget] = []
        for aid in target_ids:
            if acct_map[aid].resolved_source_dir() != file_source_dir:
                raise CasparError(
                    f"Account {aid!r} uses source_dir {acct_map[aid].resolved_source_dir()!r}, "
                    f"which does not match {pos_rel!r}."
                )
            try:
                parsed_slice = parse_csv_statement(pos_p, pos_prof, acct_map[aid])
                has_rows = bool(parsed_slice.holdings)
            except CasparError:
                has_rows = False
            if has_rows:
                use_act = act_p is not None and (
                    act_prof is None or act_prof.account_id is None or act_prof.account_id == aid
                )
                pair_kind = "brokerage_positions_and_activity" if use_act else "brokerage_positions"
                entries.append(
                    _ExpandedExtractTarget(
                        account_id=aid,
                        pair_kind=pair_kind,
                        positions_csv_rel=pos_rel,
                        activity_csv_rel=act_rel if use_act else None,
                        positions_profile_id=pos_prof.profile_id,
                        activity_profile_id=act_prof.profile_id if (use_act and act_prof is not None) else None,
                    )
                )
            else:
                entries.append(_ExpandedExtractTarget(account_id=aid, pair_kind="pdf_balance_summary"))
        return entries

    # Case 2: Transactions CSV (or single Holdings / dual-table CSV) + PDF
    if pair.csv_path is not None:
        resolved_csv, csv_rel, _ = resolve_statement_file(
            pair.csv_path,
            statements_dir,
            expected_source_dir=file_source_dir,
        )
        if pair.csv_profile_id is None:
            dual_match = match_dual_table_profiles(
                resolved_csv,
                config.csv_profiles,
                positions_profile_id=pair.positions_profile_id,
                activity_profile_id=pair.activity_profile_id,
                target_account=single_target,
                file_source_dir=file_source_dir,
                accounts=config.accounts.accounts,
            )
            if dual_match is not None:
                dual_pos, dual_act = dual_match
                if dual_pos.account_id is not None:
                    if dual_pos.account_id not in acct_map:
                        raise CasparError(
                            f"Holdings profile {dual_pos.profile_id!r} must reference a configured account_id"
                        )
                    if acct_map[dual_pos.account_id].resolved_source_dir() != file_source_dir:
                        raise CasparError(
                            f"Account {dual_pos.account_id!r} uses source_dir "
                            f"{acct_map[dual_pos.account_id].resolved_source_dir()!r}, "
                            f"which does not match {csv_rel!r}."
                        )
                    return _expand_single_bound_with_accounts(
                        _ExpandedExtractTarget(
                            account_id=dual_pos.account_id,
                            pair_kind="brokerage_dual_table_csv",
                            positions_csv_rel=csv_rel,
                            activity_csv_rel=csv_rel,
                            positions_profile_id=dual_pos.profile_id,
                            activity_profile_id=dual_act.profile_id,
                        ),
                        pair.account_ids,
                        dual_pos.profile_id,
                    )
                # Multi-account (`account_column`) dual-table CSV
                if pair.account_ids:
                    dual_target_ids = list(pair.account_ids)
                else:
                    parsed_dual = parse_csv_statements(resolved_csv, dual_pos, config)
                    dual_target_ids = sorted({s.account_id for s in parsed_dual})
                dual_entries: list[_ExpandedExtractTarget] = []
                for aid in dual_target_ids:
                    if acct_map[aid].resolved_source_dir() != file_source_dir:
                        raise CasparError(
                            f"Account {aid!r} uses source_dir {acct_map[aid].resolved_source_dir()!r}, "
                            f"which does not match {csv_rel!r}."
                        )
                    try:
                        parsed_slice = parse_csv_statement(resolved_csv, dual_pos, acct_map[aid])
                        has_rows = bool(parsed_slice.holdings)
                    except CasparError:
                        has_rows = False
                    if has_rows:
                        dual_entries.append(
                            _ExpandedExtractTarget(
                                account_id=aid,
                                pair_kind="brokerage_dual_table_csv",
                                positions_csv_rel=csv_rel,
                                activity_csv_rel=csv_rel,
                                positions_profile_id=dual_pos.profile_id,
                                activity_profile_id=dual_act.profile_id,
                            )
                        )
                    else:
                        dual_entries.append(_ExpandedExtractTarget(account_id=aid, pair_kind="pdf_balance_summary"))
                return dual_entries

        c_prof = match_csv_profile(
            resolved_csv,
            config.csv_profiles,
            pair.csv_profile_id,
            target_account=single_target,
            file_source_dir=file_source_dir,
            accounts=config.accounts.accounts,
        )
        if c_prof.account_id is not None:
            if c_prof.account_id not in acct_map:
                raise CasparError(f"CSV profile {c_prof.profile_id!r} must reference a configured account_id")
            if acct_map[c_prof.account_id].resolved_source_dir() != file_source_dir:
                raise CasparError(
                    f"Account {c_prof.account_id!r} uses source_dir "
                    f"{acct_map[c_prof.account_id].resolved_source_dir()!r}, which does not match {csv_rel!r}."
                )
            pair_kind = "brokerage_positions" if c_prof.kind == CsvProfileKind.HOLDINGS else "transactions"
            return _expand_single_bound_with_accounts(
                _ExpandedExtractTarget(
                    account_id=c_prof.account_id,
                    pair_kind=pair_kind,
                    csv_rel=csv_rel,
                    csv_profile_id=c_prof.profile_id,
                ),
                pair.account_ids,
                c_prof.profile_id,
            )

        # Multi-account CSV (`account_column` set)
        if pair.account_ids:
            target_ids = list(pair.account_ids)
        else:
            parsed_csvs = parse_csv_statements(resolved_csv, c_prof, config)
            target_ids = sorted({s.account_id for s in parsed_csvs})

        entries = []
        for aid in target_ids:
            acct = acct_map[aid]
            if acct.resolved_source_dir() != file_source_dir:
                raise CasparError(
                    f"Account {aid!r} uses source_dir {acct.resolved_source_dir()!r}, which does not match {csv_rel!r}."
                )
            if c_prof.kind == CsvProfileKind.HOLDINGS:
                try:
                    parsed_slice = parse_csv_statement(resolved_csv, c_prof, acct)
                    has_rows = bool(parsed_slice.holdings)
                except CasparError:
                    has_rows = False
                if has_rows:
                    entries.append(
                        _ExpandedExtractTarget(
                            account_id=aid,
                            pair_kind="brokerage_positions",
                            csv_rel=csv_rel,
                            csv_profile_id=c_prof.profile_id,
                        )
                    )
                else:
                    entries.append(_ExpandedExtractTarget(account_id=aid, pair_kind="pdf_balance_summary"))
            else:
                parsed_slice = parse_csv_statement(resolved_csv, c_prof, acct, allow_empty=True)
                has_rows = bool(parsed_slice.transactions)
                if has_rows or acct.type not in (AccountType.BROKERAGE, AccountType.RETIREMENT):
                    entries.append(
                        _ExpandedExtractTarget(
                            account_id=aid,
                            pair_kind="transactions",
                            csv_rel=csv_rel,
                            csv_profile_id=c_prof.profile_id,
                        )
                    )
                else:
                    entries.append(_ExpandedExtractTarget(account_id=aid, pair_kind="pdf_balance_summary"))
        return entries

    # Case 3: Coarse PDF-only balance extraction (--pdf + --account ...)
    if pair.account_ids:
        return [_ExpandedExtractTarget(account_id=aid, pair_kind="pdf_balance_summary") for aid in pair.account_ids]

    raise CasparError(
        f"Extract pair for {pair.pdf_path.name!r} requires --csv, --positions-csv, or at least one --account."
    )


def export_extract_job(
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    source_dir: str | None = None,
    explicit_pairs: Sequence[ExplicitExtractPair] | None = None,
    bundle_format: Literal["zip", "md"] = "md",
    summary_pages: int = 2,
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a paired CSV + PDF (or consolidated multi-account PDF) summary extraction AI job."""
    stmt_root = statements_dir.expanduser().resolve()
    pairs_to_export: list[ExplicitExtractPair] = []
    if explicit_pairs:
        pairs_to_export.extend(explicit_pairs)
    else:
        if source_dir is not None:
            scan_root = (stmt_root / source_dir).resolve()
            if not scan_root.is_relative_to(stmt_root) or scan_root.parent != stmt_root or source_dir.startswith("."):
                raise CasparError(
                    f"Invalid --source-dir {source_dir!r}: must be a top-level subdirectory inside {stmt_root}"
                )
            if not scan_root.is_dir():
                raise CasparError(f"Source directory does not exist: {scan_root}")
        else:
            scan_root = stmt_root

        if scan_root.is_dir():
            disc = discover_statement_files(scan_root, stmt_root)
            if disc.misplaced_root_files:
                names = ", ".join(p.name for p in disc.misplaced_root_files)
                raise CasparError(
                    f"Misplaced statement file(s) at root of statements_dir ({stmt_root}): {names}. "
                    "Move them into <statements_dir>/<source_dir>/<YYYY>/ before exporting extract jobs."
                )
            accts_by_dir: dict[str, list[Account]] = {}
            for acct in config.accounts.accounts:
                accts_by_dir.setdefault(acct.resolved_source_dir(), []).append(acct)

            for item in disc.pairs:
                if item.source_dir not in accts_by_dir:
                    continue
                item_pdf_sha = compute_file_sha256(item.pdf_path.read_bytes())
                already_committed = any(
                    store.has_statement_sha256(item_pdf_sha, account_id=a.account_id, period_end=None)
                    for a in accts_by_dir[item.source_dir]
                )
                if already_committed:
                    continue
                pairs_to_export.append(
                    ExplicitExtractPair(
                        pdf_path=item.pdf_path,
                        csv_path=item.csv_path,
                        positions_csv_path=item.positions_csv_path,
                        activity_csv_path=item.activity_csv_path,
                    )
                )

    if not pairs_to_export:
        raise CasparError(
            "No unprocessed CSV + PDF pairs found in statements_dir (or supplied via --csv/--positions-csv/--account "
            "+ --pdf). Place matching stems in <statements_dir>/<source_dir>/<YYYY>/ "
            "(e.g. chase_2026-11.csv + chase_2026-11.pdf) or pass explicit pair flags."
        )

    job_id = new_job_id("extract")
    redactor = JobRedactor(job_id, AiJobType.EXTRACT_STATEMENT.value, config)
    acct_map = {a.account_id: a for a in config.accounts.accounts}

    pairs_payload: list[dict[str, object]] = []
    pdf_first_pair: dict[Path, str] = {}
    pair_counter = 0

    for pair in pairs_to_export:
        pdf_p, pdf_rel, file_source_dir = resolve_statement_file(pair.pdf_path, stmt_root)
        pdf_extract = extract_digital_pdf_text(pdf_p, summary_pages=summary_pages)
        pdf_sha = compute_file_sha256(pdf_p.read_bytes())
        redacted_pdf_text = redactor.redact_text(pdf_extract.summary_text)
        expanded = _expand_extract_pair_targets(pair, stmt_root, file_source_dir, config, acct_map)

        for target in expanded:
            pair_counter += 1
            pair_id = f"PAIR_{pair_counter:02d}"
            acct = acct_map[target.account_id]
            acct_tok = redactor.account_token(target.account_id)
            redactor.register_file_hash(f"{pair_id}:pdf", pdf_sha)
            redactor.register_pdf_grounding(pair_id, pdf_extract.grounding_numbers, pdf_extract.grounding_dates)
            redactor.register_paired_input(
                pair_id,
                PairedInputRecord(
                    account_id=target.account_id,
                    pdf_path=pdf_rel,
                    csv_path=target.csv_rel,
                    positions_csv_path=target.positions_csv_rel,
                    activity_csv_path=target.activity_csv_rel,
                    csv_profile_id=target.csv_profile_id,
                    positions_profile_id=target.positions_profile_id,
                    activity_profile_id=target.activity_profile_id,
                ),
            )
            entry_payload: dict[str, object] = {
                "pair_id": pair_id,
                "account_token": acct_tok,
                "account_type": acct.type.value,
                "currency": acct.currency,
                "pair_kind": target.pair_kind,
                "pages_included": pdf_extract.summary_pages_used,
                "total_pages": pdf_extract.page_count,
            }
            if pdf_p not in pdf_first_pair:
                pdf_first_pair[pdf_p] = pair_id
                entry_payload["redacted_pdf_summary_text"] = redacted_pdf_text
            else:
                entry_payload["shared_pdf_pair_id"] = pdf_first_pair[pdf_p]
            pairs_payload.append(entry_payload)

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.EXTRACT_STATEMENT.value,
        "schema_version": SCHEMA_VERSION,
        "pairs": pairs_payload,
    }
    schema: dict[str, object] = dict(ExtractStatementResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Paired PDF Summary Extraction\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Extract ONLY the authoritative statement summary anchors (`period_start`, `period_end`, "
        "`currency`, `opening_balance`, `closing_balance`, and optional `total_credits` / `total_debits`) "
        "for each entry in `payload.json.pairs` from the redacted PDF summary text (when an entry specifies "
        "`shared_pdf_pair_id`, read that account's row from the referenced consolidated PDF text).\n"
        "- **Do NOT extract individual transaction rows or holdings:** Caspar parses those deterministically "
        "from your paired CSV(s) and cross-reconciles them against the balances you extract here.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json` (no extra properties).\n"
        "  2. Use exact `pair_id` and `account_token` values from `payload.json`.\n"
        "  3. Preserve Caspar signs: asset balances positive (`>= 0`), "
        "liability/credit-card balances negative (`<= 0`).\n"
        "  4. Copy every balance, total, and date verbatim from `redacted_pdf_summary_text` (Caspar verifies "
        "every digit and date against the PDF's local text layer; when a statement prints a prior-period "
        "closing date such as `Value on 09/30/2026` through `Value on 10/31/2026`, set `period_start` to "
        "the next day, e.g. `2026-10-01`, so prior-period closing-day transactions are excluded).\n"
        "  5. **Privacy:** All PDF summary text was extracted and PII-redacted locally; zero raw PDFs are attached.\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = write_ai_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.EXTRACT_STATEMENT,
        output_path=written,
        item_count=len(pairs_payload),
        redaction_stats=redactor.audit_stats(),
    )


def export_categorize_job(
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    month: str | None = None,
    bundle_format: Literal["zip", "md"] = "zip",
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a categorize_batch AI job with redacted unmatched txns and post-override few-shot examples."""
    all_txns = store.get_transactions()
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)

    unmatched: list[TransactionRecord] = []
    for txn in all_txns:
        if month is not None and txn.posted_date.strftime("%Y-%m") != month:
            continue
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        if eff.is_internal_transfer:
            continue
        if eff.origin in (ClassificationOrigin.OVERRIDE, ClassificationOrigin.RULE):
            continue
        if eff.category_id != "uncategorized":
            continue
        unmatched.append(txn)

    job_id = new_job_id("categorize", month)
    if not unmatched:
        return ExportedJobInfo(
            job_id=job_id,
            job_type=AiJobType.CATEGORIZE_BATCH,
            output_path=None,
            item_count=0,
        )

    redactor = JobRedactor(job_id, AiJobType.CATEGORIZE_BATCH.value, config)

    txns_payload: list[dict[str, object]] = []
    for txn in unmatched:
        txns_payload.append(
            {
                "txn_token": redactor.register_transaction(txn.txn_id),
                "account_token": redactor.account_token(txn.account_id),
                "posted_date": txn.posted_date.isoformat(),
                "amount": format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0",
                "currency": txn.currency,
                "raw_description": redactor.redact_text(txn.raw_description),
                "normalized_merchant": redactor.redact_text(txn.normalized_merchant),
                "card_member_hint": (
                    redactor.redact_text(txn.card_member_hint) if txn.card_member_hint is not None else None
                ),
            }
        )

    active_rules_payload: list[dict[str, object]] = []
    for rule in config.rules.rules:
        if not rule.active:
            continue
        m_tokens: str | list[str] | None
        if rule.member_ids is None:
            m_tokens = None
        elif rule.member_ids == "shared":
            m_tokens = "shared"
        else:
            m_tokens = [redactor.member_token(mid) for mid in rule.member_ids]
        active_rules_payload.append(
            {
                "rule_token": redactor.rule_token(rule.rule_id),
                "rule_type": rule.rule_type.value,
                "pattern": redactor.redact_text(rule.pattern),
                "category_id": rule.category_id,
                "member_tokens": m_tokens,
            }
        )

    members_payload = [
        {"member_token": redactor.member_token(m.member_id), "role": m.role.value}
        for m in sorted(config.household.members, key=lambda m: m.member_id)
    ]
    categories_payload = [
        {"category_id": c.category_id, "name": c.name, "kind": c.kind.value} for c in config.categories.categories
    ]
    few_shot = _build_few_shot_examples(config, all_txns, redactor)

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.CATEGORIZE_BATCH.value,
        "schema_version": SCHEMA_VERSION,
        "members": members_payload,
        "categories": categories_payload,
        "active_rules": active_rules_payload,
        "few_shot_examples": few_shot,
        "transactions": txns_payload,
    }
    schema: dict[str, object] = dict(CategorizeBatchResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Categorize Unmatched Transactions\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Classify every transaction in `payload.json.transactions` into a valid `category_id` "
        'and `member_tokens` (`"shared"` or list of `MEMBER_XX` tokens), using `active_rules` and '
        "`few_shot_examples` (which reflect authoritative human overrides) as guidance.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json`.\n"
        "  2. Reference ONLY exact `txn_token` and `MEMBER_XX` tokens from `payload.json`.\n"
        "  3. Negative outflows MUST NOT be assigned an `income` category.\n"
        "  4. Provide honest `confidence` in `[0, 1]` (`< 0.75` will be flagged for human review).\n"
        "  5. Optionally include `proposed_rules[]` for recurring merchants (never auto-activated).\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = write_ai_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.CATEGORIZE_BATCH,
        output_path=written,
        item_count=len(unmatched),
        redaction_stats=redactor.audit_stats(),
    )


def export_reconcile_job(
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    statement_id: str,
    bundle_format: Literal["zip", "md"] = "zip",
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a reconcile_statement AI job for a committed statement with mismatch/manual status."""
    stmt = store.get_statement(statement_id)
    if stmt is None:
        raise CasparError(f"Statement not found in ledger: {statement_id!r}")

    stmt_txns = store.get_transactions_for_statement(statement_id)
    stmt_holdings = store.get_holdings_for_statement(statement_id)
    parsed = ParsedStatement(
        account_id=stmt.account_id,
        source_file=stmt.source_file,
        source_format=stmt.source_format,
        file_sha256=stmt.file_sha256,
        period_start=stmt.period_start,
        period_end=stmt.period_end,
        currency=stmt.currency,
        opening_balance=stmt.opening_balance,
        closing_balance=stmt.closing_balance,
        transactions=[
            ParsedTransaction(
                posted_date=t.posted_date,
                amount=t.amount,
                currency=t.currency,
                raw_description=t.raw_description,
                normalized_merchant=t.normalized_merchant,
                settled_usd_amount=t.settled_usd_amount,
                card_member_hint=t.card_member_hint,
            )
            for t in stmt_txns
        ],
        holdings=[
            ParsedHolding(
                symbol=h.symbol,
                name=h.name,
                asset_class=h.asset_class,
                quantity=h.quantity,
                unit_price=h.unit_price,
                market_value=h.market_value,
                currency=h.currency,
            )
            for h in stmt_holdings
        ],
        provenance=stmt.provenance,
    )
    acct_for_stmt = next((a for a in config.accounts.accounts if a.account_id == stmt.account_id), None)
    recon = reconcile_statement(parsed, account_type=acct_for_stmt.type if acct_for_stmt is not None else None)

    job_id = new_job_id("reconcile", stmt.period_end.strftime("%Y-%m"))
    redactor = JobRedactor(job_id, AiJobType.RECONCILE_STATEMENT.value, config)
    stmt_tok = redactor.register_statement(stmt.statement_id)

    txns_payload: list[dict[str, object]] = []
    for idx, txn in enumerate(stmt_txns, start=1):
        line_tok = f"LINE_{idx:04d}"
        redactor.register_reconcile_item(line_tok, txn.txn_id)
        txns_payload.append(
            {
                "item_token": line_tok,
                "posted_date": txn.posted_date.isoformat(),
                "amount": format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0",
                "currency": txn.currency,
                "raw_description": redactor.redact_text(txn.raw_description),
                "normalized_merchant": redactor.redact_text(txn.normalized_merchant),
            }
        )

    holdings_payload: list[dict[str, object]] = []
    for idx, hold in enumerate(stmt_holdings, start=1):
        hold_tok = f"HOLD_{idx:04d}"
        redactor.register_reconcile_item(hold_tok, hold.holding_id)
        holdings_payload.append(
            {
                "item_token": hold_tok,
                "symbol": redactor.redact_text(hold.symbol),
                "name": redactor.redact_text(hold.name),
                "asset_class": hold.asset_class.value,
                "quantity": format(hold.quantity.normalize(), "f"),
                "unit_price": format(hold.unit_price.normalize(), "f"),
                "market_value": format(hold.market_value.normalize(), "f"),
                "currency": hold.currency,
            }
        )

    # If the statement is backed by a digital PDF (either companion PDF or source PDF), include redacted text excerpt
    pdf_excerpt_redacted: str | None = None
    stmt_root = statements_dir.expanduser().resolve()
    pdf_candidates: list[Path] = [
        stmt_root / comp.path for comp in stmt.companion_files if comp.path.lower().endswith(".pdf")
    ]
    if stmt.source_file.lower().endswith(".pdf"):
        pdf_candidates.append(stmt_root / stmt.source_file)
    for pdf_candidate in pdf_candidates:
        if pdf_candidate.exists():
            try:
                pdf_ext = extract_digital_pdf_text(pdf_candidate, summary_pages=2)
                pdf_excerpt_redacted = redactor.redact_text(pdf_ext.summary_text)
                redactor.register_pdf_grounding(stmt_tok, pdf_ext.grounding_numbers, pdf_ext.grounding_dates)
            except CasparError:
                pdf_excerpt_redacted = None
            break

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.RECONCILE_STATEMENT.value,
        "schema_version": SCHEMA_VERSION,
        "statement_token": stmt_tok,
        "account_token": redactor.account_token(stmt.account_id),
        "period_start": stmt.period_start.isoformat(),
        "period_end": stmt.period_end.isoformat(),
        "currency": stmt.currency,
        "opening_balance": (
            format(stmt.opening_balance.normalize(), "f") if stmt.opening_balance is not None else None
        ),
        "closing_balance": (
            format(stmt.closing_balance.normalize(), "f") if stmt.closing_balance is not None else None
        ),
        "reconciliation_delta": format(recon.delta.normalize(), "f"),
        "deterministic_diagnostics": [redactor.redact_text(d) for d in recon.diagnostics],
        "transactions": txns_payload,
        "holdings": holdings_payload,
        "redacted_pdf_summary_text": pdf_excerpt_redacted,
    }
    schema: dict[str, object] = dict(ReconcileStatementResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Reconcile Statement Mismatch\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Diagnose why this statement fails mathematical reconciliation and propose exact atomic "
        "`patches[]` (`add_transaction`, `remove_transaction`, `update_transaction`, `add_holding`, "
        "`update_holding`, `remove_holding`, `update_statement_balances`) so deterministic reconciliation passes.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json`.\n"
        "  2. Reference existing rows ONLY by their exact `item_token` (`LINE_XXXX` / `HOLD_XXXX`).\n"
        "  3. Caspar will apply your patches in memory and re-verify exact math (and verbatim PDF grounding "
        "for any updated statement balances) before committing.\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = write_ai_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.RECONCILE_STATEMENT,
        output_path=written,
        item_count=len(stmt_txns) + len(stmt_holdings),
        redaction_stats=redactor.audit_stats(),
    )


def export_review_job(
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    month: str | None = None,
    bundle_format: Literal["zip", "md"] = "zip",
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a monthly_review AI job with pre-computed deterministic metrics and PII redaction."""
    balances = store.get_balances()
    statements = store.get_statements()
    holdings = store.get_holdings()
    transactions = store.get_transactions()
    target_month = month if month is not None else resolve_latest_month(config, balances, transactions)

    nw = compute_net_worth(target_month, "everyone", config, balances, statements)
    h_rollup = compute_holdings_rollup(target_month, "everyone", config, holdings, nw)
    cf = compute_cash_flow(target_month, "everyone", False, config, transactions)

    job_id = new_job_id("review", target_month)
    redactor = JobRedactor(job_id, AiJobType.MONTHLY_REVIEW.value, config)

    flagged_cats: list[dict[str, object]] = []
    for cat in cf.categories:
        ev_items: list[dict[str, object]] = []
        if cat.status.value == "above_band" or cat.category_id == "uncategorized":
            for ev in cat.evidence:
                ev_items.append(
                    {
                        "txn_token": redactor.register_transaction(ev.txn_id),
                        "posted_date": ev.posted_date.isoformat(),
                        "merchant": redactor.redact_text(ev.merchant),
                        "usd_amount": f"{ev.usd_amount:.2f}",
                    }
                )
        flagged_cats.append(
            {
                "category_id": cat.category_id,
                "category_name": cat.category_name,
                "current_spend_usd": f"{cat.current_spend:.2f}",
                "band_low_usd": f"{cat.band_low:.2f}" if cat.band_low is not None else None,
                "band_high_usd": f"{cat.band_high:.2f}" if cat.band_high is not None else None,
                "status": cat.status.value,
                "evidence": ev_items,
            }
        )

    events_payload = [
        {
            "event_token": redactor.event_token(ev.event_id),
            "event_type": ev.event_type.value,
            "event_date": ev.event_date.isoformat(),
            "title": redactor.redact_text(ev.title),
        }
        for ev in config.life_events.life_events
    ]

    virtual_payload: list[dict[str, object]] = []
    for vr in nw.virtual_entries:
        tok = (
            redactor.asset_token(vr.entry_id)
            if vr.virtual_account == "Assets"
            else redactor.liability_token(vr.entry_id)
        )
        virtual_payload.append(
            {
                "virtual_account": vr.virtual_account,
                "entry_token": tok,
                "category": vr.category,
                "usd_value": f"{vr.usd_value:.2f}",
                "is_stale": vr.is_stale,
            }
        )

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.MONTHLY_REVIEW.value,
        "schema_version": SCHEMA_VERSION,
        "month": target_month,
        "net_worth_usd": f"{nw.net_worth:.2f}",
        "mom_delta_usd": f"{nw.mom_delta:.2f}" if nw.mom_delta is not None else None,
        "liquid_cash_usd": f"{nw.liquid_cash:.2f}",
        "invested_usd": f"{(nw.taxable_investments + nw.retirement):.2f}",
        "real_manual_assets_usd": f"{nw.real_manual_assets:.2f}",
        "liabilities_usd": f"{nw.liabilities:.2f}",
        "virtual_entries": virtual_payload,
        "top_holdings": [
            {
                "symbol": redactor.redact_text(h.symbol),
                "usd_value": f"{h.usd_value:.2f}",
                "portfolio_pct": f"{h.portfolio_pct:.1f}",
            }
            for h in h_rollup.rows[:15]
        ],
        "cash_flow": {
            "inflows_usd": f"{cf.current.inflows:.2f}",
            "outflows_usd": f"{cf.current.outflows:.2f}",
            "net_cash_flow_usd": f"{cf.current.net_cash_flow:.2f}",
            "savings_rate_pct": (f"{cf.current.savings_rate:.1f}" if cf.current.savings_rate is not None else None),
            "excluded_one_offs_usd": f"{cf.current.excluded_one_offs:.2f}",
        },
        "category_behavior": flagged_cats,
        "life_events": events_payload,
    }
    schema: dict[str, object] = dict(MonthlyReviewResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Monthly Financial Review\n\n"
        f"- **Job ID:** `{job_id}`\n"
        f"- **Month:** `{target_month}`\n"
        "- **Task:** Write a calm, concise Markdown digest summarizing the household's financial state "
        "and flag any genuine semantic anomalies based ONLY on the pre-computed deterministic figures.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json`.\n"
        "  2. Do NOT invent or recalculate numbers; cite figures from `payload.json`.\n"
        "  3. Reference entities ONLY using their opaque tokens (`TXN_*`, `ACCT_*`, `ASSET_*`, `EVENT_*`).\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = write_ai_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.MONTHLY_REVIEW,
        output_path=written,
        item_count=len(flagged_cats),
        redaction_stats=redactor.audit_stats(),
    )


def import_ai_job(
    result_path: Path,
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool = False,
    dry_run: bool = False,
) -> ImportedJobSummary:
    """Strictly validate, de-tokenize, reconcile, and atomically import an offline AI job result."""
    raw_obj = extract_result_json(result_path)
    raw_job_id = raw_obj.get("job_id")
    raw_job_type = raw_obj.get("job_type")
    if not isinstance(raw_job_id, str) or not raw_job_id.strip():
        raise CasparError("AI result JSON missing string `job_id`.")
    if not isinstance(raw_job_type, str):
        raise CasparError("AI result JSON missing string `job_type`.")

    try:
        job_type = AiJobType(raw_job_type)
    except ValueError as exc:
        raise CasparError(f"Unsupported AI job_type: {raw_job_type!r}") from exc

    if store.is_ai_job_committed(raw_job_id):
        raise CasparError(f"AI job {raw_job_id!r} has already been committed; refusing duplicate import.")

    rmap = load_redaction_map(data_dir, raw_job_id)
    if rmap.job_type != job_type.value:
        raise CasparError(
            f"Redaction map job_type ({rmap.job_type!r}) does not match result job_type ({job_type.value!r})."
        )

    match job_type:
        case AiJobType.ONBOARD_ACCOUNT:
            raise CasparError(
                "Use `caspar onboard finish <result-path> --csv <csv> --pdf <pdf>` "
                "(or `--positions-csv` / `--activity-csv`) to apply onboard_account jobs."
            )
        case AiJobType.EXTRACT_STATEMENT:
            return _import_extract(
                raw_obj,
                rmap,
                data_dir,
                statements_dir,
                config,
                store,
                accept_mismatch=accept_mismatch,
                dry_run=dry_run,
            )
        case AiJobType.CATEGORIZE_BATCH:
            return _import_categorize(raw_obj, rmap, data_dir, config, store, dry_run=dry_run)
        case AiJobType.RECONCILE_STATEMENT:
            return _import_reconcile(
                raw_obj,
                rmap,
                data_dir,
                config,
                store,
                accept_mismatch=accept_mismatch,
                dry_run=dry_run,
            )
        case AiJobType.MONTHLY_REVIEW:
            return _import_review(raw_obj, rmap, data_dir, config, store, dry_run=dry_run)
        case _ as unreachable:
            assert_never(unreachable)


def _import_extract(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = ExtractStatementResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid extract_statement JSON:\n{exc}") from exc
    assert_type(result, ExtractStatementResult)

    acct_map = {a.account_id: a for a in config.accounts.accounts}
    prof_map = {p.profile_id: p for p in config.csv_profiles}

    staged: list[BuiltPairedStatement] = []

    seen_pair_ids: set[str] = set()
    for item in result.statements:
        if item.account_token not in rmap.accounts:
            raise CasparError(f"Unrecognized account_token {item.account_token!r} in extract result")
        account_id = rmap.accounts[item.account_token]
        if account_id not in acct_map:
            raise CasparError(f"Account {account_id!r} not found in config/accounts.yaml")
        account = acct_map[account_id]
        expected_sdir = account.resolved_source_dir()

        if item.pair_id not in rmap.paired_inputs:
            raise CasparError(f"Unrecognized pair_id {item.pair_id!r} in extract result")
        if item.pair_id in seen_pair_ids:
            raise CasparError(f"Duplicate pair_id {item.pair_id!r} in extract result")
        seen_pair_ids.add(item.pair_id)
        pair_meta = rmap.paired_inputs[item.pair_id]
        if pair_meta.account_id != account_id:
            raise CasparError(
                f"Account token mismatch for {item.pair_id}: expected {pair_meta.account_id!r}, got {account_id!r}"
            )
        pdf_path, _, _ = resolve_statement_file(
            Path(pair_meta.pdf_path),
            statements_dir,
            expected_source_dir=expected_sdir,
        )
        expected_pdf_sha = rmap.file_hashes.get(f"{item.pair_id}:pdf")
        actual_pdf_sha = compute_file_sha256(pdf_path.read_bytes())
        if expected_pdf_sha is not None and actual_pdf_sha != expected_pdf_sha:
            raise CasparError(
                f"Paired PDF {pdf_path.name!r} changed since `caspar export-ai extract` (SHA-256 mismatch)."
            )

        # Mandatory verbatim PDF text-layer grounding — NEVER bypassed by --accept-mismatch
        verify_verbatim_grounding(
            rmap.pdf_grounding_numbers.get(item.pair_id, ()),
            rmap.pdf_grounding_dates.get(item.pair_id, ()),
            amounts=[
                ("opening_balance", item.opening_balance),
                ("closing_balance", item.closing_balance),
                ("total_credits", item.total_credits),
                ("total_debits", item.total_debits),
            ],
            dates=[
                ("period_start", item.period_start),
                ("period_end", item.period_end),
            ],
            source_label=pdf_path.name,
        )

        summary_anchor = PdfSummaryAnchor(
            period_start=item.period_start,
            period_end=item.period_end,
            currency=item.currency,
            opening_balance=item.opening_balance,
            closing_balance=item.closing_balance,
            total_credits=item.total_credits,
            total_debits=item.total_debits,
        )

        csv_p = (
            resolve_statement_file(
                Path(pair_meta.csv_path),
                statements_dir,
                expected_source_dir=expected_sdir,
            )[0]
            if pair_meta.csv_path is not None
            else None
        )
        pos_p = (
            resolve_statement_file(
                Path(pair_meta.positions_csv_path),
                statements_dir,
                expected_source_dir=expected_sdir,
            )[0]
            if pair_meta.positions_csv_path is not None
            else None
        )
        act_p = (
            resolve_statement_file(
                Path(pair_meta.activity_csv_path),
                statements_dir,
                expected_source_dir=expected_sdir,
            )[0]
            if pair_meta.activity_csv_path is not None
            else None
        )

        csv_prof = prof_map.get(pair_meta.csv_profile_id) if pair_meta.csv_profile_id else None
        pos_prof = prof_map.get(pair_meta.positions_profile_id) if pair_meta.positions_profile_id else None
        act_prof = prof_map.get(pair_meta.activity_profile_id) if pair_meta.activity_profile_id else None

        if pair_meta.csv_profile_id and csv_prof is None:
            raise CasparError(f"CSV profile {pair_meta.csv_profile_id!r} no longer exists in config/csv_profiles/")
        if pair_meta.positions_profile_id and pos_prof is None:
            raise CasparError(
                f"Positions CSV profile {pair_meta.positions_profile_id!r} no longer exists in config/csv_profiles/"
            )
        if pair_meta.activity_profile_id and act_prof is None:
            raise CasparError(
                f"Activity CSV profile {pair_meta.activity_profile_id!r} no longer exists in config/csv_profiles/"
            )

        staged.append(
            build_paired_statement(
                statements_dir=statements_dir,
                account=account,
                pdf_path=pdf_path,
                summary=summary_anchor,
                provenance=f"paired-ai:{result.job_id}",
                csv_path=csv_p,
                csv_profile=csv_prof,
                positions_csv_path=pos_p,
                positions_profile=pos_prof,
                activity_csv_path=act_p,
                activity_profile=act_prof,
            )
        )

    # Pre-check every statement's dedup (DB + in-batch) and reconciliation before writing anything
    seen_acct_shas: set[tuple[str, str, date | None]] = set()
    for bundle in staged:
        validate_statement_for_commit(
            bundle.statement,
            config,
            store,
            excluded_boundary_txns=bundle.excluded_boundary_txns,
            accept_mismatch=accept_mismatch,
            seen_acct_shas=seen_acct_shas,
        )

    details: list[str] = []
    statement_ids: list[str] = []
    logged_map: dict[tuple[str, str, str], LoggedInputFile] = {}
    for idx, bundle in enumerate(staged):
        is_last = idx == len(staged) - 1
        summary = commit_parsed_statement(
            bundle.statement,
            config,
            store,
            excluded_boundary_txns=bundle.excluded_boundary_txns,
            extra_warnings=bundle.warnings,
            accept_mismatch=accept_mismatch,
            dry_run=dry_run,
            ai_job_id_to_commit=result.job_id if is_last else None,
            ai_job_type=AiJobType.EXTRACT_STATEMENT.value if is_last else None,
        )
        statement_ids.append(summary.statement_id)
        for inp in summary.logged_inputs:
            logged_map[(inp.role, inp.path, inp.sha256)] = inp
        details.append(
            f"Committed {summary.account_id} ({summary.source_file}, {summary.statement_id}, "
            f"{summary.reconciliation_status.value}): "
            f"+{summary.transactions_added} txns, +{summary.holdings_added} holdings"
        )
        for warn in summary.warnings:
            details.append(f"  Warning: {warn}")

    applied_rel: str | None = None
    if not dry_run:
        applied_rel, applied_sha = save_applied_ai_result(data_dir, result.job_id, raw_obj)
        ai_item = LoggedInputFile(role="ai_result", path=applied_rel, sha256=applied_sha)
        logged_map[(ai_item.role, ai_item.path, ai_item.sha256)] = ai_item

    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.EXTRACT_STATEMENT,
        details=tuple(details),
        statement_ids=tuple(statement_ids),
        logged_inputs=tuple(logged_map.values()),
        applied_result_file=applied_rel,
    )


def _import_categorize(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = CategorizeBatchResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid categorize_batch JSON:\n{exc}") from exc
    assert_type(result, CategorizeBatchResult)

    category_map = {c.category_id: c for c in config.categories.categories}
    txns_by_id = {t.txn_id: t for t in store.get_transactions()}

    updates: list[tuple[str, str, Literal["shared"] | list[str], Decimal]] = []
    for item in result.classifications:
        if item.txn_token not in rmap.transactions:
            raise CasparError(f"Unrecognized txn_token {item.txn_token!r} (not part of job {result.job_id!r})")
        txn_id = rmap.transactions[item.txn_token]
        txn = txns_by_id.get(txn_id)
        if txn is None:
            raise CasparError(f"Transaction {txn_id!r} no longer exists in ledger/caspar.db")
        cat = category_map.get(item.category_id)
        if cat is None:
            raise CasparError(f"Unknown category_id {item.category_id!r} in classification")
        if txn.amount < Decimal("0") and cat.kind.value == "income":
            raise CasparError(
                f"Invalid classification for {item.txn_token}: negative outflow cannot be "
                f"assigned income category {item.category_id!r}"
            )
        resolved_members = resolve_member_tokens(item.member_tokens, rmap)
        updates.append((txn_id, item.category_id, resolved_members, item.confidence))

    proposed_lines: list[str] = []
    for prop in result.proposed_rules:
        if prop.category_id not in category_map:
            raise CasparError(f"Unknown category_id {prop.category_id!r} in proposed_rules")
        resolved_m = resolve_member_tokens(prop.member_tokens, rmap)
        member_flag = "shared" if resolved_m == "shared" else ",".join(resolved_m)
        clean_pattern = detokenize_markdown(prop.pattern, rmap)
        proposed_lines.append(
            f'caspar rule add --type merchant_map --pattern "{clean_pattern}" '
            f"--category {prop.category_id} --member {member_flag}  # {prop.rationale}"
        )

    applied_rel: str | None = None
    logged_inputs: tuple[LoggedInputFile, ...] = ()
    if not dry_run:
        now = utc_now()
        with store.transaction() as conn:
            for txn_id, cat_id, mems, conf in updates:
                store.update_transaction_ai(conn, txn_id, cat_id, mems, conf, result.job_id)
            store.record_committed_ai_job(conn, result.job_id, AiJobType.CATEGORIZE_BATCH.value, now)
        applied_rel, applied_sha = save_applied_ai_result(data_dir, result.job_id, raw_obj)
        logged_inputs = (LoggedInputFile(role="ai_result", path=applied_rel, sha256=applied_sha),)

    low_conf_count = sum(1 for _, _, _, conf in updates if conf < LOW_CONFIDENCE_THRESHOLD)
    details = (
        f"Applied AI classifications to {len(updates)} transaction(s) ({low_conf_count} flagged < 0.75 confidence).",
        "Human overrides in config/overrides.yaml were untouched.",
    )
    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.CATEGORIZE_BATCH,
        details=details,
        proposed_rules_text=tuple(proposed_lines),
        logged_inputs=logged_inputs,
        applied_result_file=applied_rel,
    )


def apply_reconcile_patches(
    stmt: StatementRecord,
    base_txns: Sequence[TransactionRecord],
    base_holdings: Sequence[HoldingSnapshot],
    result: ReconcileStatementResult,
    rmap: RedactionMap,
    account: Account,
    config: WorkspaceConfig,
    *,
    accept_mismatch: bool,
) -> ReconcilePatchOutcome:
    """Deterministically apply reconcile_statement patches and re-verify arithmetic reconciliation."""
    staged_txns = list(base_txns)
    is_new_txn = [False] * len(staged_txns)
    staged_holdings = list(base_holdings)
    is_new_hold = [False] * len(staged_holdings)
    opening_bal = stmt.opening_balance
    closing_bal = stmt.closing_balance

    for patch in result.patches:
        match patch.op:
            case ReconcilePatchOp.ADD_TRANSACTION:
                if patch.posted_date is None or patch.amount is None or patch.raw_description is None:
                    raise CasparError("add_transaction patch requires posted_date, amount, and raw_description")
                cur = patch.currency or stmt.currency
                desc = detokenize_markdown(patch.raw_description, rmap)
                merchant = normalize_merchant(
                    detokenize_markdown(patch.normalized_merchant, rmap) if patch.normalized_merchant else desc
                )
                placeholder = f"pending-reconcile-{len(staged_txns) + 1}"
                staged_txns.append(
                    TransactionRecord(
                        txn_id=placeholder,
                        account_id=stmt.account_id,
                        statement_id=stmt.statement_id,
                        posted_date=patch.posted_date,
                        dedup_fingerprint=placeholder,
                        amount=patch.amount,
                        currency=cur,
                        raw_description=desc,
                        normalized_merchant=merchant,
                    )
                )
                is_new_txn.append(True)
            case ReconcilePatchOp.REMOVE_TRANSACTION:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for remove_transaction: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                kept_t = [(t, n) for t, n in zip(staged_txns, is_new_txn, strict=True) if t.txn_id != target_id]
                staged_txns = [t for t, _ in kept_t]
                is_new_txn = [n for _, n in kept_t]
            case ReconcilePatchOp.UPDATE_TRANSACTION:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for update_transaction: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                updated_txns: list[TransactionRecord] = []
                for t in staged_txns:
                    if t.txn_id == target_id:
                        updates_dict: dict[str, object] = {}
                        if patch.posted_date is not None:
                            updates_dict["posted_date"] = patch.posted_date
                        if patch.amount is not None:
                            updates_dict["amount"] = patch.amount
                        if patch.raw_description is not None:
                            new_desc = detokenize_markdown(patch.raw_description, rmap)
                            updates_dict["raw_description"] = new_desc
                            updates_dict["normalized_merchant"] = normalize_merchant(new_desc)
                        updated_txns.append(t.model_copy(update=updates_dict))
                    else:
                        updated_txns.append(t)
                staged_txns = updated_txns
            case ReconcilePatchOp.ADD_HOLDING:
                if patch.symbol is None or patch.quantity is None or patch.market_value is None:
                    raise CasparError("add_holding patch requires symbol, quantity, and market_value")
                cur = patch.currency or stmt.currency
                ph = ParsedHolding(
                    symbol=patch.symbol.upper(),
                    name=patch.name or patch.symbol.upper(),
                    asset_class=patch.asset_class or AssetClass.OTHER,
                    quantity=patch.quantity,
                    unit_price=patch.unit_price,
                    market_value=patch.market_value,
                    currency=cur,
                )
                u_price, p_src = resolve_holding_unit_price(ph)
                staged_holdings.append(
                    HoldingSnapshot(
                        holding_id=f"pending-hold-{len(staged_holdings) + 1}",
                        account_id=stmt.account_id,
                        statement_id=stmt.statement_id,
                        as_of_date=stmt.period_end,
                        symbol=ph.symbol,
                        name=ph.name,
                        asset_class=ph.asset_class,
                        quantity=ph.quantity,
                        unit_price=u_price,
                        price_source=p_src,
                        market_value=ph.market_value,
                        currency=ph.currency,
                    )
                )
                is_new_hold.append(True)
            case ReconcilePatchOp.REMOVE_HOLDING:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for remove_holding: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                kept_h = [
                    (h, n) for h, n in zip(staged_holdings, is_new_hold, strict=True) if h.holding_id != target_id
                ]
                staged_holdings = [h for h, _ in kept_h]
                is_new_hold = [n for _, n in kept_h]
            case ReconcilePatchOp.UPDATE_HOLDING:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for update_holding: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                updated_holds: list[HoldingSnapshot] = []
                for h in staged_holdings:
                    if h.holding_id == target_id:
                        h_updates: dict[str, object] = {}
                        if patch.quantity is not None:
                            h_updates["quantity"] = patch.quantity
                        if patch.unit_price is not None:
                            h_updates["unit_price"] = patch.unit_price
                        if patch.market_value is not None:
                            h_updates["market_value"] = patch.market_value
                        updated_holds.append(h.model_copy(update=h_updates))
                    else:
                        updated_holds.append(h)
                staged_holdings = updated_holds
            case ReconcilePatchOp.UPDATE_STATEMENT_BALANCES:
                if result.statement_token in rmap.pdf_grounding_numbers:
                    verify_verbatim_grounding(
                        rmap.pdf_grounding_numbers[result.statement_token],
                        rmap.pdf_grounding_dates.get(result.statement_token, ()),
                        amounts=[
                            ("opening_balance", patch.opening_balance),
                            ("closing_balance", patch.closing_balance),
                        ],
                        dates=[],
                        source_label=Path(stmt.source_file).name,
                    )
                if patch.opening_balance is not None:
                    opening_bal = patch.opening_balance
                if patch.closing_balance is not None:
                    closing_bal = patch.closing_balance
            case _ as unreachable:
                assert_never(unreachable)

    staged_parsed = ParsedStatement(
        account_id=stmt.account_id,
        source_file=stmt.source_file,
        source_format=stmt.source_format,
        file_sha256=stmt.file_sha256,
        period_start=stmt.period_start,
        period_end=stmt.period_end,
        currency=stmt.currency,
        opening_balance=opening_bal,
        closing_balance=closing_bal,
        total_credits=stmt.total_credits,
        total_debits=stmt.total_debits,
        transactions=[
            ParsedTransaction(
                posted_date=t.posted_date,
                amount=t.amount,
                currency=t.currency,
                raw_description=t.raw_description,
                normalized_merchant=t.normalized_merchant,
                settled_usd_amount=t.settled_usd_amount,
                card_member_hint=t.card_member_hint,
            )
            for t in staged_txns
        ],
        holdings=[
            ParsedHolding(
                symbol=h.symbol,
                name=h.name,
                asset_class=h.asset_class,
                quantity=h.quantity,
                unit_price=h.unit_price,
                market_value=h.market_value,
                currency=h.currency,
            )
            for h in staged_holdings
        ],
        provenance=f"{stmt.provenance}+reconcile:{result.job_id}",
    )
    recon = reconcile_statement(staged_parsed, account_type=account.type)
    final_status = recon.status
    if recon.status == ReconciliationStatus.MISMATCH:
        if not accept_mismatch:
            diag = "\n".join(f"  - {d}" for d in recon.diagnostics)
            raise CasparError(
                f"Patched statement {stmt.statement_id!r} still fails reconciliation "
                f"(remaining delta={recon.delta} {stmt.currency}):\n{diag}"
            )
        final_status = ReconciliationStatus.MANUAL

    # Assign deterministic IDs for newly added items while preserving existing IDs on existing rows
    fps = build_dedup_fingerprints(stmt.account_id, staged_parsed.transactions)
    used_txn_ids = {t.txn_id for t, is_new in zip(staged_txns, is_new_txn, strict=True) if not is_new}
    final_txns: list[TransactionRecord] = []
    for txn, is_new, fp in zip(staged_txns, is_new_txn, fps, strict=True):
        if not is_new:
            txn_id = txn.txn_id
        else:
            txn_id = make_txn_id(stmt.account_id, fp)
            salt_occ = 1
            while txn_id in used_txn_ids:
                salt_occ += 1
                txn_id = make_txn_id(stmt.account_id, f"{fp}|patch:{salt_occ}")
            used_txn_ids.add(txn_id)
        txn_with_ids = txn.model_copy(update={"txn_id": txn_id, "dedup_fingerprint": fp})
        r_id, r_cat, r_mem = match_rule_for_transaction(txn_with_ids, account, config.rules.rules)
        final_txns.append(
            txn_with_ids.model_copy(
                update={
                    "rule_id": r_id,
                    "auto_category_id": r_cat,
                    "auto_member_ids": r_mem,
                    "is_internal_transfer": txn.is_internal_transfer or r_cat == "internal_transfer",
                }
            )
        )

    used_hold_ids = {h.holding_id for h, is_new in zip(staged_holdings, is_new_hold, strict=True) if not is_new}
    sym_counts: dict[str, int] = {}
    final_holdings: list[HoldingSnapshot] = []
    for hold, is_new in zip(staged_holdings, is_new_hold, strict=True):
        sym_up = hold.symbol.upper()
        occ = sym_counts.get(sym_up, 0) + 1
        if not is_new:
            sym_counts[sym_up] = occ
            final_holdings.append(hold)
            continue
        hold_id = make_holding_id(stmt.account_id, stmt.statement_id, stmt.period_end, sym_up, occ)
        while hold_id in used_hold_ids:
            occ += 1
            hold_id = make_holding_id(stmt.account_id, stmt.statement_id, stmt.period_end, sym_up, occ)
        sym_counts[sym_up] = occ
        used_hold_ids.add(hold_id)
        final_holdings.append(hold.model_copy(update={"holding_id": hold_id}))

    final_stmt = stmt.model_copy(
        update={
            "opening_balance": opening_bal,
            "closing_balance": closing_bal,
            "reconciliation_status": final_status,
            "reconciliation_delta": recon.delta,
            "provenance": f"{stmt.provenance}+reconcile:{result.job_id}",
        }
    )
    final_balances: list[BalanceSnapshot] = []
    if closing_bal is not None:
        final_balances.append(
            BalanceSnapshot(
                snapshot_id=make_snapshot_id(
                    stmt.account_id,
                    stmt.statement_id,
                    stmt.period_end,
                    BalanceSource.STATEMENT,
                ),
                account_id=stmt.account_id,
                statement_id=stmt.statement_id,
                as_of_date=stmt.period_end,
                balance=closing_bal,
                currency=stmt.currency,
                source=BalanceSource.STATEMENT,
            )
        )

    return ReconcilePatchOutcome(
        statement=final_stmt,
        balances=tuple(final_balances),
        holdings=tuple(final_holdings),
        transactions=tuple(final_txns),
        reconciliation=recon,
    )


def _import_reconcile(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = ReconcileStatementResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid reconcile_statement JSON:\n{exc}") from exc
    assert_type(result, ReconcileStatementResult)

    if result.statement_token not in rmap.statements:
        raise CasparError(f"Unrecognized statement_token {result.statement_token!r}")
    statement_id = rmap.statements[result.statement_token]
    stmt = store.get_statement(statement_id)
    if stmt is None:
        raise CasparError(f"Statement {statement_id!r} not found in ledger/caspar.db")

    account_map = {a.account_id: a for a in config.accounts.accounts}
    account = account_map[stmt.account_id]

    outcome = apply_reconcile_patches(
        stmt,
        store.get_transactions_for_statement(statement_id),
        store.get_holdings_for_statement(statement_id),
        result,
        rmap,
        account,
        config,
        accept_mismatch=accept_mismatch,
    )

    applied_rel: str | None = None
    logged_inputs: tuple[LoggedInputFile, ...] = ()
    if not dry_run:
        now = utc_now()
        other_txns = [t for t in store.get_transactions() if t.statement_id != statement_id]
        combined_txns = [*other_txns, *outcome.transactions]
        pairs = find_transfer_pairs(combined_txns, config)
        pair_lookup: dict[str, str] = {}
        for txn_a, txn_b in pairs:
            pair_lookup[txn_a] = txn_b
            pair_lookup[txn_b] = txn_a
        txns_post = [
            t.model_copy(update={"is_internal_transfer": True, "transfer_pair_id": pair_lookup[t.txn_id]})
            if t.txn_id in pair_lookup
            else t
            for t in combined_txns
        ]
        other_stmts = [s for s in store.get_statements() if s.statement_id != statement_id]
        cc_links, cc_transfer_txns = reconcile_credit_card_payments(
            [*other_stmts, outcome.statement], txns_post, config, now
        )
        with store.transaction() as conn:
            store.replace_statement_bundle(
                conn,
                outcome.statement,
                outcome.balances,
                outcome.holdings,
                outcome.transactions,
            )
            for txn_a, txn_b in pairs:
                store.update_transaction_transfer(conn, txn_a, txn_b)
                store.update_transaction_transfer(conn, txn_b, txn_a)
            for tid in cc_transfer_txns:
                store.mark_transaction_internal_transfer(conn, tid)
            store.replace_statement_payment_links(conn, cc_links)
            store.record_committed_ai_job(conn, result.job_id, AiJobType.RECONCILE_STATEMENT.value, now)
        applied_rel, applied_sha = save_applied_ai_result(data_dir, result.job_id, raw_obj)
        logged_inputs = (LoggedInputFile(role="ai_result", path=applied_rel, sha256=applied_sha),)

    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.RECONCILE_STATEMENT,
        details=(
            f"Reconciled statement {statement_id}: status={outcome.statement.reconciliation_status.value}, "
            f"delta={outcome.reconciliation.delta}.",
            f"Applied {len(result.patches)} patch(es): {detokenize_markdown(result.diagnosis_summary, rmap)}",
        ),
        statement_ids=(statement_id,),
        logged_inputs=logged_inputs,
        applied_result_file=applied_rel,
    )


def _import_review(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = MonthlyReviewResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid monthly_review JSON:\n{exc}") from exc
    assert_type(result, MonthlyReviewResult)

    valid_cats = {c.category_id for c in config.categories.categories}
    clean_anomalies: list[ReviewAnomalyItem] = []
    for anomaly in result.anomalies:
        resolved_txn_id: str | None = None
        if anomaly.txn_token is not None:
            if anomaly.txn_token not in rmap.transactions:
                raise CasparError(f"Unrecognized txn_token {anomaly.txn_token!r} in monthly_review anomalies")
            resolved_txn_id = rmap.transactions[anomaly.txn_token]
        if anomaly.category_id is not None and anomaly.category_id not in valid_cats:
            raise CasparError(f"Unknown category_id {anomaly.category_id!r} in monthly_review anomalies")
        clean_anomalies.append(
            ReviewAnomalyItem(
                txn_token=resolved_txn_id,
                category_id=anomaly.category_id,
                severity=anomaly.severity,
                title=detokenize_markdown(anomaly.title, rmap),
                explanation=detokenize_markdown(anomaly.explanation, rmap),
            )
        )

    clean_digest = detokenize_markdown(result.digest_markdown, rmap)
    now = utc_now()
    stored = StoredMonthlyReview(
        month=result.month,
        job_id=result.job_id,
        digest_markdown=clean_digest,
        anomalies=clean_anomalies,
        imported_at=now,
    )

    applied_rel: str | None = None
    logged_inputs: tuple[LoggedInputFile, ...] = ()
    if not dry_run:
        with store.transaction() as conn:
            store.upsert_monthly_review(conn, stored)
            store.record_committed_ai_job(conn, result.job_id, AiJobType.MONTHLY_REVIEW.value, now)
        applied_rel, applied_sha = save_applied_ai_result(data_dir, result.job_id, raw_obj)
        logged_inputs = (LoggedInputFile(role="ai_result", path=applied_rel, sha256=applied_sha),)

    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.MONTHLY_REVIEW,
        details=(f"Imported monthly review digest for {result.month} ({len(clean_anomalies)} anomaly flag(s)).",),
        logged_inputs=logged_inputs,
        applied_result_file=applied_rel,
    )
