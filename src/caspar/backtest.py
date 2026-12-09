"""Read-only ledger backtest and replay verification (`caspar backtest`)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import ValidationError as PydanticValidationError

from caspar.ai_jobs import apply_reconcile_patches
from caspar.ingest import build_paired_statement
from caspar.models import (
    MONTH_PATTERN,
    Account,
    BalanceSnapshot,
    BalanceSource,
    CasparError,
    CasparUsageError,
    CsvProfile,
    CsvProfileKind,
    ExtractStatementResult,
    HoldingSnapshot,
    ParsedStatement,
    ParsedTransaction,
    PdfSummaryAnchor,
    ReconcileStatementResult,
    ReconciliationStatus,
    SourceFormat,
    StatementRecord,
    TransactionRecord,
    WorkspaceConfig,
    utc_now,
)
from caspar.parsers import match_csv_profile, match_dual_table_profiles, parse_csv_statement
from caspar.pdf_text import extract_digital_pdf_text, verify_verbatim_grounding
from caspar.reconcile import (
    build_dedup_fingerprints,
    compute_file_sha256,
    find_transfer_pairs,
    make_holding_id,
    make_snapshot_id,
    make_txn_id,
    match_rule_for_transaction,
    normalize_merchant,
    reconcile_credit_card_payments,
    reconcile_statement,
    resolve_holding_unit_price,
)
from caspar.redaction import PairedInputRecord, RedactionMap, load_redaction_map
from caspar.workspace import resolve_statement_file

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date
    from decimal import Decimal
    from pathlib import Path

    from caspar.models import StatementPaymentLinkRecord
    from caspar.storage import LedgerStore


@dataclass(frozen=True, slots=True)
class StatementBacktestResult:
    """Replay comparison outcome for a single committed statement."""

    statement_id: str
    account_id: str
    source_file: str
    period_start: date
    period_end: date
    passed: bool
    diffs: tuple[str, ...] = ()
    rule_diffs: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class BacktestReport:
    """Aggregate read-only backtest summary across targeted statements."""

    checked: int
    passed_count: int
    failed_count: int
    results: tuple[StatementBacktestResult, ...]
    cross_statement_diffs: tuple[str, ...] = ()


def _load_applied_extract_context(
    data_dir: Path,
    job_id: str,
    stmt: StatementRecord,
    pdf_rel: str,
) -> tuple[PairedInputRecord | None, PdfSummaryAnchor | None]:
    rmap: RedactionMap | None = None
    map_path = data_dir / "ai_jobs" / ".redaction_maps" / f"{job_id}.json"
    if map_path.is_file():
        try:
            rmap = load_redaction_map(data_dir, job_id)
        except CasparError:
            rmap = None

    pair_meta: PairedInputRecord | None = None
    matched_pair_id: str | None = None
    if rmap is not None:
        for pid, prec in rmap.paired_inputs.items():
            if (
                prec.account_id == stmt.account_id
                and prec.pdf_path == pdf_rel
                and (
                    prec.csv_path == stmt.source_file
                    or prec.positions_csv_path == stmt.source_file
                    or prec.pdf_path == stmt.source_file
                )
            ):
                pair_meta = prec
                matched_pair_id = pid
                break
        if pair_meta is None:
            for pid, prec in rmap.paired_inputs.items():
                if prec.account_id == stmt.account_id and prec.pdf_path == pdf_rel:
                    pair_meta = prec
                    matched_pair_id = pid
                    break

    summary_anchor: PdfSummaryAnchor | None = None
    applied_path = data_dir / "ai_jobs" / "applied" / f"{job_id}.json"
    if applied_path.is_file() and rmap is not None:
        try:
            raw_loaded: object = json.loads(applied_path.read_text(encoding="utf-8"))
            ext_res = ExtractStatementResult.model_validate(raw_loaded)
            for item in ext_res.statements:
                acct_id = rmap.accounts.get(item.account_token)
                if acct_id == stmt.account_id and (matched_pair_id is None or item.pair_id == matched_pair_id):
                    summary_anchor = PdfSummaryAnchor(
                        period_start=item.period_start,
                        period_end=item.period_end,
                        currency=item.currency,
                        opening_balance=item.opening_balance,
                        closing_balance=item.closing_balance,
                        total_credits=item.total_credits,
                        total_debits=item.total_debits,
                    )
                    break
        except (OSError, json.JSONDecodeError, PydanticValidationError, CasparError):
            summary_anchor = None

    return pair_meta, summary_anchor


def _canonical_holding_key(
    hold: HoldingSnapshot,
) -> tuple[str, str, str, Decimal, Decimal, str, Decimal, str]:
    return (
        hold.symbol,
        hold.name,
        hold.asset_class.value,
        hold.quantity,
        hold.unit_price,
        hold.price_source.value,
        hold.market_value,
        hold.currency,
    )


def _canonical_txn_core(
    txn: TransactionRecord,
) -> tuple[date, Decimal, str, Decimal | None, str, str, str | None]:
    return (
        txn.posted_date,
        txn.amount,
        txn.currency,
        txn.settled_usd_amount,
        txn.raw_description,
        txn.normalized_merchant,
        txn.card_member_hint,
    )


def _reconstruct_base_statement(
    stmt: StatementRecord,
    base_prov: str,
    account: Account,
    data_dir: Path,
    stmt_root: Path,
    config: WorkspaceConfig,
    prof_map: dict[str, CsvProfile],
) -> tuple[ParsedStatement, tuple[ParsedTransaction, ...]]:
    """Re-parse source file(s) and verify PDF grounding for base statement reconstruction."""
    expected_sdir = account.resolved_source_dir()

    if base_prov.startswith("csv-profile:"):
        profile_id = base_prov.split(":", 1)[1]
        if profile_id not in prof_map:
            raise CasparError(f"CSV profile {profile_id!r} no longer exists in config/csv_profiles/")
        profile = prof_map[profile_id]
        if profile.source_dir is not None and profile.source_dir != expected_sdir:
            raise CasparError(
                f"CSV profile {profile_id!r} source_dir {profile.source_dir!r} conflicts with {expected_sdir!r}"
            )
        src_abs, _, _ = resolve_statement_file(
            stmt_root / stmt.source_file,
            stmt_root,
            expected_source_dir=expected_sdir,
        )
        as_of = stmt.period_end if profile.kind == CsvProfileKind.HOLDINGS else None
        parsed = parse_csv_statement(
            src_abs,
            profile,
            account,
            allow_empty=True,
            as_of_date=as_of,
            source_rel_path=stmt.source_file,
        )
        return parsed, ()

    if base_prov.startswith("paired-ai:") or base_prov.startswith("paired-manual:"):
        pdf_rel_candidates = [c.path for c in stmt.companion_files if c.path.lower().endswith(".pdf")]
        if stmt.source_file.lower().endswith(".pdf"):
            pdf_rel_candidates.append(stmt.source_file)
        if not pdf_rel_candidates:
            raise CasparError(f"Paired statement {stmt.statement_id!r} has no associated PDF path")
        pdf_rel = pdf_rel_candidates[0]
        pdf_abs, _, _ = resolve_statement_file(stmt_root / pdf_rel, stmt_root, expected_source_dir=expected_sdir)

        anchor = PdfSummaryAnchor(
            period_start=stmt.period_start,
            period_end=stmt.period_end,
            currency=stmt.currency,
            opening_balance=stmt.opening_balance,
            closing_balance=stmt.closing_balance,
            total_credits=stmt.total_credits,
            total_debits=stmt.total_debits,
        )
        pair_meta: PairedInputRecord | None = None
        if base_prov.startswith("paired-ai:"):
            extract_job_id = base_prov.split(":", 1)[1]
            pair_meta, loaded_anchor = _load_applied_extract_context(data_dir, extract_job_id, stmt, pdf_rel)
            if loaded_anchor is not None:
                anchor = loaded_anchor
            pdf_ext = extract_digital_pdf_text(pdf_abs, summary_pages=2)
            verify_verbatim_grounding(
                pdf_ext.grounding_numbers,
                pdf_ext.grounding_dates,
                amounts=[
                    ("opening_balance", anchor.opening_balance),
                    ("closing_balance", anchor.closing_balance),
                    ("total_credits", anchor.total_credits),
                    ("total_debits", anchor.total_debits),
                ],
                dates=[
                    ("period_start", anchor.period_start),
                    ("period_end", anchor.period_end),
                ],
                source_label=pdf_abs.name,
            )

        if stmt.source_format == SourceFormat.PDF_AI:
            built = build_paired_statement(
                statements_dir=stmt_root,
                account=account,
                pdf_path=pdf_abs,
                summary=anchor,
                provenance=base_prov,
            )
            return built.statement, built.excluded_boundary_txns

        non_pdf_comps = [c.path for c in stmt.companion_files if not c.path.lower().endswith(".pdf")]
        src_abs = stmt_root / stmt.source_file

        if base_prov.startswith("paired-manual:"):
            spec = base_prov.split(":", 1)[1]
            if "+" in spec:
                pos_pid, act_pid = spec.split("+", 1)
                if pos_pid not in prof_map:
                    raise CasparError(f"Positions CSV profile {pos_pid!r} no longer exists in config/csv_profiles/")
                if act_pid not in prof_map:
                    raise CasparError(f"Activity CSV profile {act_pid!r} no longer exists in config/csv_profiles/")
                act_rel = non_pdf_comps[0] if non_pdf_comps else stmt.source_file
                built = build_paired_statement(
                    statements_dir=stmt_root,
                    account=account,
                    pdf_path=pdf_abs,
                    summary=anchor,
                    provenance=base_prov,
                    positions_csv_path=src_abs,
                    positions_profile=prof_map[pos_pid],
                    activity_csv_path=stmt_root / act_rel,
                    activity_profile=prof_map[act_pid],
                )
                return built.statement, built.excluded_boundary_txns
            if spec not in prof_map:
                raise CasparError(f"CSV profile {spec!r} no longer exists in config/csv_profiles/")
            built = build_paired_statement(
                statements_dir=stmt_root,
                account=account,
                pdf_path=pdf_abs,
                summary=anchor,
                provenance=base_prov,
                csv_path=src_abs,
                csv_profile=prof_map[spec],
            )
            return built.statement, built.excluded_boundary_txns

        # paired-ai CSV resolution using archived redaction map profiles or deterministic match fallback
        if pair_meta is not None and pair_meta.positions_profile_id is not None:
            pos_pid = pair_meta.positions_profile_id
            if pos_pid not in prof_map:
                raise CasparError(f"Positions CSV profile {pos_pid!r} no longer exists in config/csv_profiles/")
            act_prof: CsvProfile | None = None
            act_path: Path | None = None
            if pair_meta.activity_profile_id is not None:
                if pair_meta.activity_profile_id not in prof_map:
                    raise CasparError(
                        f"Activity CSV profile {pair_meta.activity_profile_id!r} "
                        "no longer exists in config/csv_profiles/"
                    )
                act_prof = prof_map[pair_meta.activity_profile_id]
                act_rel = pair_meta.activity_csv_path or (non_pdf_comps[0] if non_pdf_comps else stmt.source_file)
                act_path = stmt_root / act_rel
            built = build_paired_statement(
                statements_dir=stmt_root,
                account=account,
                pdf_path=pdf_abs,
                summary=anchor,
                provenance=base_prov,
                positions_csv_path=src_abs,
                positions_profile=prof_map[pos_pid],
                activity_csv_path=act_path,
                activity_profile=act_prof,
            )
            return built.statement, built.excluded_boundary_txns

        if pair_meta is not None and pair_meta.csv_profile_id is not None:
            csv_pid = pair_meta.csv_profile_id
            if csv_pid not in prof_map:
                raise CasparError(f"CSV profile {csv_pid!r} no longer exists in config/csv_profiles/")
            built = build_paired_statement(
                statements_dir=stmt_root,
                account=account,
                pdf_path=pdf_abs,
                summary=anchor,
                provenance=base_prov,
                csv_path=src_abs,
                csv_profile=prof_map[csv_pid],
            )
            return built.statement, built.excluded_boundary_txns

        if non_pdf_comps:
            pos_prof = match_csv_profile(
                src_abs,
                config.csv_profiles,
                required_kind=CsvProfileKind.HOLDINGS,
                target_account=account,
                file_source_dir=expected_sdir,
                accounts=config.accounts.accounts,
            )
            act_path = stmt_root / non_pdf_comps[0]
            act_prof = match_csv_profile(
                act_path,
                config.csv_profiles,
                required_kind=CsvProfileKind.TRANSACTIONS,
                target_account=account,
                file_source_dir=expected_sdir,
                accounts=config.accounts.accounts,
            )
            built = build_paired_statement(
                statements_dir=stmt_root,
                account=account,
                pdf_path=pdf_abs,
                summary=anchor,
                provenance=base_prov,
                positions_csv_path=src_abs,
                positions_profile=pos_prof,
                activity_csv_path=act_path,
                activity_profile=act_prof,
            )
            return built.statement, built.excluded_boundary_txns

        dual_match = match_dual_table_profiles(
            src_abs,
            config.csv_profiles,
            target_account=account,
            file_source_dir=expected_sdir,
            accounts=config.accounts.accounts,
        )
        if dual_match is not None:
            dual_pos, dual_act = dual_match
            built = build_paired_statement(
                statements_dir=stmt_root,
                account=account,
                pdf_path=pdf_abs,
                summary=anchor,
                provenance=base_prov,
                positions_csv_path=src_abs,
                positions_profile=dual_pos,
                activity_csv_path=src_abs,
                activity_profile=dual_act,
            )
            return built.statement, built.excluded_boundary_txns

        matched_prof = match_csv_profile(
            src_abs,
            config.csv_profiles,
            target_account=account,
            file_source_dir=expected_sdir,
            accounts=config.accounts.accounts,
        )
        built = build_paired_statement(
            statements_dir=stmt_root,
            account=account,
            pdf_path=pdf_abs,
            summary=anchor,
            provenance=base_prov,
            csv_path=src_abs,
            csv_profile=matched_prof,
        )
        return built.statement, built.excluded_boundary_txns

    raise CasparError(f"Unsupported statement provenance for backtest: {base_prov!r}")


def run_backtest(
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    institution: str | None = None,
    source_dir: str | None = None,
    account_id: str | None = None,
    period: str | None = None,
    statement_id: str | None = None,
) -> BacktestReport:
    """Replay matching committed statements in a read-only sandbox and diff against ledger/caspar.db."""
    if period is not None and not MONTH_PATTERN.match(period):
        raise CasparUsageError(f"Invalid --period {period!r}; expected YYYY-MM")

    stmt_root = statements_dir.expanduser().resolve()
    acct_map = {a.account_id: a for a in config.accounts.accounts}
    prof_map = {p.profile_id: p for p in config.csv_profiles}

    all_stmts = store.get_statements()
    matched_stmts: list[StatementRecord] = []
    for stmt in all_stmts:
        acct = acct_map.get(stmt.account_id)
        if statement_id is not None and stmt.statement_id != statement_id:
            continue
        if account_id is not None and stmt.account_id != account_id:
            continue
        if period is not None and stmt.period_end.strftime("%Y-%m") != period:
            continue
        if source_dir is not None and (acct is None or acct.resolved_source_dir() != source_dir):
            continue
        if institution is not None and (acct is None or acct.institution.lower() != institution.strip().lower()):
            continue
        matched_stmts.append(stmt)

    if not matched_stmts:
        raise CasparError("No committed statements matched backtest filters.")

    all_stored_txns = store.get_transactions()
    all_stored_balances = store.get_balances()
    all_stored_holdings = store.get_holdings()
    all_stored_links = store.get_statement_payment_links()

    txns_by_stmt: dict[str, list[TransactionRecord]] = {}
    for txn in all_stored_txns:
        txns_by_stmt.setdefault(txn.statement_id, []).append(txn)

    bals_by_stmt: dict[str, list[BalanceSnapshot]] = {}
    for bal in all_stored_balances:
        if bal.statement_id is not None:
            bals_by_stmt.setdefault(bal.statement_id, []).append(bal)

    holds_by_stmt: dict[str, list[HoldingSnapshot]] = {}
    for hold in all_stored_holdings:
        if hold.statement_id is not None:
            holds_by_stmt.setdefault(hold.statement_id, []).append(hold)

    results: list[StatementBacktestResult] = []
    replayed_stmts: dict[str, StatementRecord] = {}
    replayed_txns_by_stmt: dict[str, list[TransactionRecord]] = {}

    for stmt in matched_stmts:
        diffs: list[str] = []
        rule_diffs: list[str] = []
        stored_txns = txns_by_stmt.get(stmt.statement_id, [])
        stored_holdings = holds_by_stmt.get(stmt.statement_id, [])
        stored_stmt_bals = [b for b in bals_by_stmt.get(stmt.statement_id, []) if b.source == BalanceSource.STATEMENT]

        acct = acct_map.get(stmt.account_id)
        if acct is None:
            results.append(
                StatementBacktestResult(
                    statement_id=stmt.statement_id,
                    account_id=stmt.account_id,
                    source_file=stmt.source_file,
                    period_start=stmt.period_start,
                    period_end=stmt.period_end,
                    passed=False,
                    error=f"Unknown account_id {stmt.account_id!r} in ledger/caspar.db",
                )
            )
            continue

        try:
            expected_sdir = acct.resolved_source_dir()
            src_abs, _, _ = resolve_statement_file(
                stmt_root / stmt.source_file,
                stmt_root,
                expected_source_dir=expected_sdir,
            )
            actual_src_sha = compute_file_sha256(src_abs.read_bytes())
            if actual_src_sha != stmt.file_sha256:
                raise CasparError(
                    f"Source file SHA-256 mismatch on {stmt.source_file!r}: "
                    f"expected {stmt.file_sha256[:12]}..., got {actual_src_sha[:12]}..."
                )
            for comp in stmt.companion_files:
                comp_abs, _, _ = resolve_statement_file(
                    stmt_root / comp.path,
                    stmt_root,
                    expected_source_dir=expected_sdir,
                )
                actual_comp_sha = compute_file_sha256(comp_abs.read_bytes())
                if actual_comp_sha != comp.sha256:
                    raise CasparError(
                        f"Companion file SHA-256 mismatch on {comp.path!r}: "
                        f"expected {comp.sha256[:12]}..., got {actual_comp_sha[:12]}..."
                    )

            prov_parts = stmt.provenance.split("+reconcile:")
            base_prov = prov_parts[0]
            reconcile_job_ids = prov_parts[1:]

            base_parsed, excluded_txns = _reconstruct_base_statement(
                stmt,
                base_prov,
                acct,
                data_dir,
                stmt_root,
                config,
                prof_map,
            )
            base_recon = reconcile_statement(
                base_parsed,
                excluded_boundary_txns=excluded_txns,
                account_type=acct.type,
            )
            base_status = (
                ReconciliationStatus.MANUAL
                if (
                    not reconcile_job_ids
                    and stmt.reconciliation_status == ReconciliationStatus.MANUAL
                    and base_recon.status == ReconciliationStatus.MISMATCH
                )
                else base_recon.status
            )
            cur_stmt = stmt.model_copy(
                update={
                    "period_start": base_parsed.period_start,
                    "period_end": base_parsed.period_end,
                    "currency": base_parsed.currency,
                    "opening_balance": base_parsed.opening_balance,
                    "closing_balance": base_parsed.closing_balance,
                    "total_credits": base_parsed.total_credits,
                    "total_debits": base_parsed.total_debits,
                    "reconciliation_status": base_status,
                    "reconciliation_delta": base_recon.delta,
                    "provenance": base_prov,
                }
            )
            cur_bals: list[BalanceSnapshot] = []
            if base_parsed.closing_balance is not None:
                cur_bals.append(
                    BalanceSnapshot(
                        snapshot_id=make_snapshot_id(
                            stmt.account_id,
                            stmt.statement_id,
                            base_parsed.period_end,
                            BalanceSource.STATEMENT,
                        ),
                        account_id=stmt.account_id,
                        statement_id=stmt.statement_id,
                        as_of_date=base_parsed.period_end,
                        balance=base_parsed.closing_balance,
                        currency=base_parsed.currency,
                        source=BalanceSource.STATEMENT,
                    )
                )

            cur_holdings: list[HoldingSnapshot] = []
            sym_counts: dict[str, int] = {}
            for phold in base_parsed.holdings:
                u_price, p_src = resolve_holding_unit_price(phold)
                sym_up = phold.symbol.upper()
                occ = sym_counts.get(sym_up, 0) + 1
                sym_counts[sym_up] = occ
                cur_holdings.append(
                    HoldingSnapshot(
                        holding_id=make_holding_id(
                            stmt.account_id,
                            stmt.statement_id,
                            base_parsed.period_end,
                            sym_up,
                            occ,
                        ),
                        account_id=stmt.account_id,
                        statement_id=stmt.statement_id,
                        as_of_date=base_parsed.period_end,
                        symbol=sym_up,
                        name=phold.name,
                        asset_class=phold.asset_class,
                        quantity=phold.quantity,
                        unit_price=u_price,
                        price_source=p_src,
                        market_value=phold.market_value,
                        currency=phold.currency,
                    )
                )

            other_stmt_fps = {
                t.dedup_fingerprint
                for t in all_stored_txns
                if t.account_id == stmt.account_id and t.statement_id != stmt.statement_id
            }
            seen_in_stmt: set[str] = set()
            base_fps = build_dedup_fingerprints(stmt.account_id, base_parsed.transactions)
            cur_txns: list[TransactionRecord] = []
            for ptxn, fp in zip(base_parsed.transactions, base_fps, strict=True):
                if fp in other_stmt_fps or fp in seen_in_stmt:
                    continue
                seen_in_stmt.add(fp)
                merchant = normalize_merchant(ptxn.normalized_merchant or ptxn.raw_description)
                t_rec = TransactionRecord(
                    txn_id=make_txn_id(stmt.account_id, fp),
                    account_id=stmt.account_id,
                    statement_id=stmt.statement_id,
                    posted_date=ptxn.posted_date,
                    dedup_fingerprint=fp,
                    amount=ptxn.amount,
                    currency=ptxn.currency,
                    settled_usd_amount=ptxn.settled_usd_amount,
                    raw_description=ptxn.raw_description,
                    normalized_merchant=merchant,
                    card_member_hint=ptxn.card_member_hint,
                )
                r_id, r_cat, r_mem = match_rule_for_transaction(t_rec, acct, config.rules.rules)
                if ptxn.is_profile_transfer and r_cat is None:
                    r_cat = "internal_transfer"
                cur_txns.append(
                    t_rec.model_copy(
                        update={
                            "rule_id": r_id,
                            "auto_category_id": r_cat,
                            "auto_member_ids": r_mem,
                            "is_internal_transfer": ptxn.is_profile_transfer or r_cat == "internal_transfer",
                        }
                    )
                )

            for r_job_id in reconcile_job_ids:
                rec_map_path = data_dir / "ai_jobs" / ".redaction_maps" / f"{r_job_id}.json"
                rec_app_path = data_dir / "ai_jobs" / "applied" / f"{r_job_id}.json"
                if not rec_map_path.is_file() or not rec_app_path.is_file():
                    raise CasparError(
                        f"Missing applied reconcile archive ({rec_app_path.name}) or redaction map for {r_job_id!r}"
                    )
                rec_rmap = load_redaction_map(data_dir, r_job_id)
                rec_raw: object = json.loads(rec_app_path.read_text(encoding="utf-8"))
                rec_result = ReconcileStatementResult.model_validate(rec_raw)
                outcome = apply_reconcile_patches(
                    cur_stmt,
                    cur_txns,
                    cur_holdings,
                    rec_result,
                    rec_rmap,
                    acct,
                    config,
                    accept_mismatch=(stmt.reconciliation_status == ReconciliationStatus.MANUAL),
                )
                cur_stmt = outcome.statement
                cur_bals = list(outcome.balances)
                cur_holdings = list(outcome.holdings)
                cur_txns = list(outcome.transactions)

        except CasparError as exc:
            results.append(
                StatementBacktestResult(
                    statement_id=stmt.statement_id,
                    account_id=stmt.account_id,
                    source_file=stmt.source_file,
                    period_start=stmt.period_start,
                    period_end=stmt.period_end,
                    passed=False,
                    error=str(exc),
                )
            )
            continue

        replayed_stmts[stmt.statement_id] = cur_stmt
        replayed_txns_by_stmt[stmt.statement_id] = cur_txns

        # Field-level statement comparisons
        if cur_stmt.reconciliation_status != stmt.reconciliation_status:
            diffs.append(
                f"reconciliation_status: expected {stmt.reconciliation_status.value}, "
                f"got {cur_stmt.reconciliation_status.value}"
            )
        if cur_stmt.reconciliation_delta != stmt.reconciliation_delta:
            diffs.append(
                f"reconciliation_delta: expected {stmt.reconciliation_delta}, got {cur_stmt.reconciliation_delta}"
            )
        if cur_stmt.opening_balance != stmt.opening_balance:
            diffs.append(f"opening_balance: expected {stmt.opening_balance}, got {cur_stmt.opening_balance}")
        if cur_stmt.closing_balance != stmt.closing_balance:
            diffs.append(f"closing_balance: expected {stmt.closing_balance}, got {cur_stmt.closing_balance}")

        stored_snap = [(b.as_of_date, b.balance, b.currency) for b in stored_stmt_bals]
        replayed_snap = [(b.as_of_date, b.balance, b.currency) for b in cur_bals]
        if stored_snap != replayed_snap:
            diffs.append(f"closing_snapshot: expected {stored_snap}, got {replayed_snap}")

        stored_holds_canon = sorted(_canonical_holding_key(h) for h in stored_holdings)
        replayed_holds_canon = sorted(_canonical_holding_key(h) for h in cur_holdings)
        if stored_holds_canon != replayed_holds_canon:
            diffs.append(
                f"holdings mismatch: expected {len(stored_holds_canon)} item(s), got {len(replayed_holds_canon)}"
            )

        stored_by_fp = {t.dedup_fingerprint: t for t in stored_txns}
        replayed_by_fp = {t.dedup_fingerprint: t for t in cur_txns}
        for fp in sorted(set(stored_by_fp) - set(replayed_by_fp)):
            st_t = stored_by_fp[fp]
            diffs.append(f"missing transaction [{fp}]: {st_t.posted_date} {st_t.amount} {st_t.raw_description!r}")
        for fp in sorted(set(replayed_by_fp) - set(stored_by_fp)):
            rp_t = replayed_by_fp[fp]
            diffs.append(f"extra transaction [{fp}]: {rp_t.posted_date} {rp_t.amount} {rp_t.raw_description!r}")
        for fp in sorted(set(stored_by_fp) & set(replayed_by_fp)):
            st_t = stored_by_fp[fp]
            rp_t = replayed_by_fp[fp]
            if _canonical_txn_core(st_t) != _canonical_txn_core(rp_t):
                diffs.append(
                    f"transaction [{fp}] changed: expected {_canonical_txn_core(st_t)}, got {_canonical_txn_core(rp_t)}"
                )
            st_rule = (st_t.rule_id, st_t.auto_category_id, st_t.auto_member_ids)
            rp_rule = (rp_t.rule_id, rp_t.auto_category_id, rp_t.auto_member_ids)
            if st_rule != rp_rule:
                rule_diffs.append(
                    f"[rule_drift] txn {st_t.txn_id} ({st_t.posted_date} {st_t.normalized_merchant!r}): "
                    f"expected rule={st_rule}, got rule={rp_rule}"
                )

        passed = not diffs and not rule_diffs
        results.append(
            StatementBacktestResult(
                statement_id=stmt.statement_id,
                account_id=stmt.account_id,
                source_file=stmt.source_file,
                period_start=stmt.period_start,
                period_end=stmt.period_end,
                passed=passed,
                diffs=tuple(diffs),
                rule_diffs=tuple(rule_diffs),
            )
        )

    # Cross-statement sandboxed transfer pairing & CC payment link verification
    cross_diffs: list[str] = []
    if replayed_stmts:
        stored_by_txn_id = {t.txn_id: t for t in all_stored_txns}
        replayed_txn_lookup: dict[tuple[str, str], TransactionRecord] = {}
        for sid, tlist in replayed_txns_by_stmt.items():
            for t in tlist:
                replayed_txn_lookup[(sid, t.dedup_fingerprint)] = t

        sandbox_stmts = [replayed_stmts.get(s.statement_id, s) for s in all_stmts]
        sandbox_txns: list[TransactionRecord] = []
        used_replayed_keys: set[tuple[str, str]] = set()
        for t in all_stored_txns:
            if t.statement_id in replayed_txns_by_stmt:
                key = (t.statement_id, t.dedup_fingerprint)
                rp_t_opt = replayed_txn_lookup.get(key)
                if rp_t_opt is not None:
                    used_replayed_keys.add(key)
                    sandbox_txns.append(
                        rp_t_opt.model_copy(
                            update={
                                "life_event_id": t.life_event_id,
                                "ai_category_id": t.ai_category_id,
                                "ai_member_ids": t.ai_member_ids,
                                "ai_confidence": t.ai_confidence,
                                "ai_job_id": t.ai_job_id,
                                "transfer_pair_id": None,
                            }
                        )
                    )
                continue
            sandbox_txns.append(t.model_copy(update={"transfer_pair_id": None}))

        for key, rp_t in replayed_txn_lookup.items():
            if key not in used_replayed_keys:
                sandbox_txns.append(rp_t.model_copy(update={"transfer_pair_id": None}))

        transfer_pairs = find_transfer_pairs(sandbox_txns, config)
        pair_lookup: dict[str, str] = {}
        for txn_a, txn_b in transfer_pairs:
            pair_lookup[txn_a] = txn_b
            pair_lookup[txn_b] = txn_a
        sandbox_txns_paired = [
            t.model_copy(update={"is_internal_transfer": True, "transfer_pair_id": pair_lookup[t.txn_id]})
            if t.txn_id in pair_lookup
            else t
            for t in sandbox_txns
        ]
        cc_links, cc_transfer_txns = reconcile_credit_card_payments(
            sandbox_stmts, sandbox_txns_paired, config, utc_now()
        )
        sandbox_txns_final = [
            t.model_copy(update={"is_internal_transfer": True}) if t.txn_id in cc_transfer_txns else t
            for t in sandbox_txns_paired
        ]

        backtested_stmt_ids = set(replayed_stmts.keys())
        backtested_txn_ids: set[str] = set()
        for t in sandbox_txns_final:
            if t.statement_id not in backtested_stmt_ids:
                continue
            backtested_txn_ids.add(t.txn_id)
            st_t_opt = stored_by_txn_id.get(t.txn_id)
            if st_t_opt is None:
                continue
            if t.transfer_pair_id != st_t_opt.transfer_pair_id:
                cross_diffs.append(
                    f"transfer_pair_id for {t.txn_id}: expected {st_t_opt.transfer_pair_id!r}, "
                    f"got {t.transfer_pair_id!r}"
                )
            if t.is_internal_transfer != st_t_opt.is_internal_transfer:
                cross_diffs.append(
                    f"is_internal_transfer for {t.txn_id}: expected {st_t_opt.is_internal_transfer}, "
                    f"got {t.is_internal_transfer}"
                )

        def _group_links(
            links: Sequence[StatementPaymentLinkRecord],
        ) -> dict[str, tuple[tuple[str, ...], str]]:
            grouped: dict[str, list[StatementPaymentLinkRecord]] = {}
            for lnk in links:
                grouped.setdefault(lnk.statement_id, []).append(lnk)
            return {
                sid: (tuple(sorted(item.txn_id for item in items)), items[0].source.value)
                for sid, items in grouped.items()
            }

        stored_links_g = _group_links(all_stored_links)
        replayed_links_g = _group_links(cc_links)
        relevant_cc_stmts = sorted(
            {
                sid
                for sid, (tids, _) in [*stored_links_g.items(), *replayed_links_g.items()]
                if sid in backtested_stmt_ids or any(tid in backtested_txn_ids for tid in tids)
            }
            | {sid for sid in backtested_stmt_ids if acct_map.get(replayed_stmts[sid].account_id) is not None}
        )
        for sid in relevant_cc_stmts:
            if stored_links_g.get(sid) != replayed_links_g.get(sid):
                cross_diffs.append(
                    f"payment_links for {sid}: expected {stored_links_g.get(sid)}, got {replayed_links_g.get(sid)}"
                )

    passed_count = sum(1 for r in results if r.passed)
    failed_count = len(results) - passed_count
    return BacktestReport(
        checked=len(results),
        passed_count=passed_count,
        failed_count=failed_count,
        results=tuple(results),
        cross_statement_diffs=tuple(cross_diffs),
    )


def format_backtest_report(report: BacktestReport) -> str:
    """Format BacktestReport as concise pass/fail summary plus exact diffs."""
    status = "PASSED" if report.failed_count == 0 and not report.cross_statement_diffs else "FAILED"
    lines: list[str] = [
        f"Caspar Backtest {status}: {report.passed_count}/{report.checked} statement(s) matched identically"
    ]
    for res in report.results:
        if res.passed:
            lines.append(
                f"  PASS {res.statement_id} ({res.account_id}, {res.period_start}..{res.period_end}, {res.source_file})"
            )
            continue
        lines.append(
            f"  FAIL {res.statement_id} ({res.account_id}, {res.period_start}..{res.period_end}, {res.source_file})"
        )
        if res.error is not None:
            lines.append(f"    error: {res.error}")
        for diff in res.diffs:
            lines.append(f"    diff: {diff}")
        for rdiff in res.rule_diffs:
            lines.append(f"    diff: {rdiff}")

    if report.cross_statement_diffs:
        lines.append("Cross-statement diffs:")
        for cdiff in report.cross_statement_diffs:
            lines.append(f"  - {cdiff}")

    return "\n".join(lines)
