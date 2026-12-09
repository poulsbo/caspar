"""Statement ingestion pipeline (paired CSV+PDF and standalone CSV) with ACID commits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from caspar.models import (
    Account,
    BalanceSnapshot,
    BalanceSource,
    CasparError,
    CompanionFile,
    CsvProfile,
    CsvProfileKind,
    HoldingSnapshot,
    LoggedInputFile,
    ParsedStatement,
    ParsedTransaction,
    PdfSummaryAnchor,
    ReconciliationStatus,
    SourceFormat,
    StatementRecord,
    TransactionRecord,
    WorkspaceConfig,
    utc_now,
)
from caspar.parsers import (
    DiscoveredStatementPair,
    discover_statement_files,
    match_csv_profile,
    match_dual_table_profiles,
    parse_csv_statement,
    parse_csv_statements,
)
from caspar.reconcile import (
    ReconciliationResult,
    build_dedup_fingerprints,
    check_continuity_warnings,
    compute_file_sha256,
    find_transfer_pairs,
    make_holding_id,
    make_snapshot_id,
    make_statement_id,
    make_txn_id,
    match_rule_for_transaction,
    normalize_merchant,
    reconcile_credit_card_payments,
    reconcile_statement,
    resolve_holding_unit_price,
)
from caspar.workspace import resolve_statement_file, resolve_statement_target

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date
    from decimal import Decimal
    from pathlib import Path

    from caspar.storage import LedgerStore


@dataclass(frozen=True, slots=True)
class StatementCommitSummary:
    statement_id: str
    account_id: str
    source_file: str
    reconciliation_status: ReconciliationStatus
    reconciliation_delta: Decimal
    transactions_added: int
    transactions_deduped: int
    holdings_added: int
    transfers_paired: int
    rule_classified: int
    uncategorized: int
    warnings: tuple[str, ...] = ()
    logged_inputs: tuple[LoggedInputFile, ...] = ()


@dataclass(frozen=True, slots=True)
class IngestRunSummary:
    committed: tuple[StatementCommitSummary, ...]
    pending_pairs: tuple[DiscoveredStatementPair, ...]
    pending_pdfs: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class BuiltPairedStatement:
    """Result of combining deterministic CSV parse(s) with an authoritative PDF summary anchor."""

    statement: ParsedStatement
    excluded_boundary_txns: tuple[ParsedTransaction, ...]
    warnings: tuple[str, ...]


def build_paired_statement(
    *,
    statements_dir: Path,
    account: Account,
    pdf_path: Path,
    summary: PdfSummaryAnchor,
    provenance: str,
    csv_path: Path | None = None,
    csv_profile: CsvProfile | None = None,
    positions_csv_path: Path | None = None,
    positions_profile: CsvProfile | None = None,
    activity_csv_path: Path | None = None,
    activity_profile: CsvProfile | None = None,
) -> BuiltPairedStatement:
    """Combine deterministic CSV parse(s) with a PDF summary anchor for cross-reconciliation."""
    expected_sdir = account.resolved_source_dir()
    resolved_pdf, pdf_rel, _ = resolve_statement_file(pdf_path, statements_dir, expected_source_dir=expected_sdir)
    pdf_sha = compute_file_sha256(resolved_pdf.read_bytes())

    warnings: list[str] = []
    excluded_txns: list[ParsedTransaction] = []
    companion_files: list[CompanionFile] = []

    # Case A: Brokerage Positions CSV (+ optional Activity CSV) + PDF
    if positions_csv_path is not None:
        if positions_profile is None:
            raise CasparError("Positions CSV profile is required when positions_csv_path is supplied")
        resolved_pos, pos_rel, _ = resolve_statement_file(
            positions_csv_path, statements_dir, expected_source_dir=expected_sdir
        )
        pos_parsed = parse_csv_statement(
            resolved_pos,
            positions_profile,
            account,
            as_of_date=summary.period_end,
            source_rel_path=pos_rel,
        )
        primary_sha = pos_parsed.file_sha256
        holdings = list(pos_parsed.holdings)
        txns: list[ParsedTransaction] = []

        if activity_csv_path is not None:
            if activity_profile is None:
                raise CasparError("Activity CSV profile is required when activity_csv_path is supplied")
            resolved_act, act_rel, _ = resolve_statement_file(
                activity_csv_path, statements_dir, expected_source_dir=expected_sdir
            )
            act_parsed = parse_csv_statement(
                resolved_act,
                activity_profile,
                account,
                allow_empty=True,
                source_rel_path=act_rel,
            )
            if activity_profile.slice_to_period:
                for txn in act_parsed.transactions:
                    if summary.period_start <= txn.posted_date <= summary.period_end:
                        txns.append(txn)
                    else:
                        excluded_txns.append(txn)
                if excluded_txns:
                    warnings.append(
                        f"Period slicing ({resolved_act.name}): excluded {len(excluded_txns)} transaction(s) "
                        f"outside [{summary.period_start}..{summary.period_end}]."
                    )
            else:
                txns.extend(act_parsed.transactions)
            if resolved_act != resolved_pos:
                companion_files.append(
                    CompanionFile(
                        path=act_rel,
                        sha256=act_parsed.file_sha256,
                    )
                )

        companion_files.append(CompanionFile(path=pdf_rel, sha256=pdf_sha))

        stmt = ParsedStatement(
            account_id=account.account_id,
            source_file=pos_rel,
            source_format=SourceFormat.CSV_PDF_PAIR,
            file_sha256=primary_sha,
            companion_files=companion_files,
            period_start=summary.period_start,
            period_end=summary.period_end,
            currency=summary.currency,
            opening_balance=summary.opening_balance,
            closing_balance=summary.closing_balance,
            total_credits=summary.total_credits,
            total_debits=summary.total_debits,
            transactions=txns,
            holdings=holdings,
            provenance=provenance,
        )
        return BuiltPairedStatement(
            statement=stmt,
            excluded_boundary_txns=tuple(excluded_txns),
            warnings=tuple(warnings),
        )

    # Case B: Banking / Credit Card Transactions CSV (or single Holdings CSV) + PDF
    if csv_path is not None:
        if csv_profile is None:
            raise CasparError("CSV profile is required when csv_path is supplied")
        resolved_csv, csv_rel, _ = resolve_statement_file(csv_path, statements_dir, expected_source_dir=expected_sdir)

        if csv_profile.kind == CsvProfileKind.HOLDINGS:
            parsed_csv = parse_csv_statement(
                resolved_csv,
                csv_profile,
                account,
                as_of_date=summary.period_end,
                source_rel_path=csv_rel,
            )
            txns_in_period: list[ParsedTransaction] = []
            holdings_list = list(parsed_csv.holdings)
        else:
            parsed_csv = parse_csv_statement(
                resolved_csv,
                csv_profile,
                account,
                allow_empty=True,
                source_rel_path=csv_rel,
            )
            txns_in_period = []
            if csv_profile.slice_to_period:
                for txn in parsed_csv.transactions:
                    if summary.period_start <= txn.posted_date <= summary.period_end:
                        txns_in_period.append(txn)
                    else:
                        excluded_txns.append(txn)
                if excluded_txns:
                    warnings.append(
                        f"Period slicing ({resolved_csv.name}): excluded {len(excluded_txns)} transaction(s) "
                        f"outside [{summary.period_start}..{summary.period_end}]."
                    )
            else:
                txns_in_period.extend(parsed_csv.transactions)
            holdings_list = []

        companion_files.append(CompanionFile(path=pdf_rel, sha256=pdf_sha))

        stmt = ParsedStatement(
            account_id=account.account_id,
            source_file=csv_rel,
            source_format=SourceFormat.CSV_PDF_PAIR,
            file_sha256=parsed_csv.file_sha256,
            companion_files=companion_files,
            period_start=summary.period_start,
            period_end=summary.period_end,
            currency=summary.currency,
            opening_balance=summary.opening_balance,
            closing_balance=summary.closing_balance,
            total_credits=summary.total_credits,
            total_debits=summary.total_debits,
            transactions=txns_in_period,
            holdings=holdings_list,
            provenance=provenance,
        )
        return BuiltPairedStatement(
            statement=stmt,
            excluded_boundary_txns=tuple(excluded_txns),
            warnings=tuple(warnings),
        )

    # Case C: Coarse PDF-only balance summary (e.g., spousal IRA or dormant account with no CSV)
    stmt = ParsedStatement(
        account_id=account.account_id,
        source_file=pdf_rel,
        source_format=SourceFormat.PDF_AI,
        file_sha256=pdf_sha,
        companion_files=[],
        period_start=summary.period_start,
        period_end=summary.period_end,
        currency=summary.currency,
        opening_balance=summary.opening_balance,
        closing_balance=summary.closing_balance,
        total_credits=summary.total_credits,
        total_debits=summary.total_debits,
        transactions=[],
        holdings=[],
        provenance=provenance,
    )
    return BuiltPairedStatement(
        statement=stmt,
        excluded_boundary_txns=(),
        warnings=tuple(warnings),
    )


def validate_statement_for_commit(
    parsed: ParsedStatement,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    excluded_boundary_txns: Sequence[ParsedTransaction] = (),
    accept_mismatch: bool = False,
    seen_acct_shas: set[tuple[str, str, date | None]] | None = None,
) -> tuple[Account, ReconciliationResult]:
    """Validate account, per-account SHA-256 uniqueness (DB + optional batch), and reconciliation before commit."""
    account_map = {a.account_id: a for a in config.accounts.accounts}
    if parsed.account_id not in account_map:
        raise CasparError(f"Unknown account_id {parsed.account_id!r} for statement {parsed.source_file!r}")
    account = account_map[parsed.account_id]

    primary_is_pdf = parsed.source_format == SourceFormat.PDF_AI or parsed.source_file.lower().endswith(".pdf")
    primary_period: date | None = None if primary_is_pdf else parsed.period_end
    primary_key: tuple[str, str, date | None] = (parsed.account_id, parsed.file_sha256, primary_period)
    if (seen_acct_shas is not None and primary_key in seen_acct_shas) or store.has_statement_sha256(
        parsed.file_sha256, account_id=parsed.account_id, period_end=primary_period
    ):
        raise CasparError(
            f"Duplicate statement rejected: {parsed.source_file!r} (sha256={parsed.file_sha256[:12]}...) "
            f"has already been ingested for account {parsed.account_id!r}."
        )
    if seen_acct_shas is not None:
        seen_acct_shas.add(primary_key)

    for comp in parsed.companion_files:
        comp_is_pdf = comp.path.lower().endswith(".pdf")
        comp_period: date | None = None if comp_is_pdf else parsed.period_end
        comp_key: tuple[str, str, date | None] = (parsed.account_id, comp.sha256, comp_period)
        if (seen_acct_shas is not None and comp_key in seen_acct_shas) or store.has_statement_sha256(
            comp.sha256, account_id=parsed.account_id, period_end=comp_period
        ):
            raise CasparError(
                f"Duplicate companion file rejected: {comp.path!r} (sha256={comp.sha256[:12]}...) "
                f"has already been ingested for account {parsed.account_id!r}."
            )
        if seen_acct_shas is not None:
            seen_acct_shas.add(comp_key)

    recon = reconcile_statement(
        parsed,
        excluded_boundary_txns=excluded_boundary_txns,
        account_type=account.type,
    )
    if recon.status == ReconciliationStatus.MISMATCH and not accept_mismatch:
        diag_lines = "\n".join(f"  - {line}" for line in recon.diagnostics)
        raise CasparError(
            f"Reconciliation mismatch on {parsed.source_file!r} (delta={recon.delta} {parsed.currency}):\n"
            f"{diag_lines}\n"
            "Run `caspar export-ai reconcile` for AI-assisted diagnosis, or pass --accept-mismatch."
        )
    return account, recon


def commit_parsed_statement(
    parsed: ParsedStatement,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    excluded_boundary_txns: Sequence[ParsedTransaction] = (),
    extra_warnings: Sequence[str] = (),
    accept_mismatch: bool = False,
    dry_run: bool = False,
    ai_job_id_to_commit: str | None = None,
    ai_job_type: str | None = None,
) -> StatementCommitSummary:
    """Validate, reconcile, deduplicate, and atomically commit a ParsedStatement into SQLite."""
    account, recon = validate_statement_for_commit(
        parsed,
        config,
        store,
        excluded_boundary_txns=excluded_boundary_txns,
        accept_mismatch=accept_mismatch,
    )
    final_status = ReconciliationStatus.MANUAL if recon.status == ReconciliationStatus.MISMATCH else recon.status

    warnings = [*extra_warnings, *check_continuity_warnings(parsed, store.get_statements())]

    now = utc_now()
    statement_id = make_statement_id(
        parsed.account_id,
        parsed.file_sha256,
        parsed.period_end,
        [c.sha256 for c in parsed.companion_files],
    )

    statement_rec = StatementRecord(
        statement_id=statement_id,
        account_id=parsed.account_id,
        source_file=parsed.source_file,
        source_format=parsed.source_format,
        file_sha256=parsed.file_sha256,
        companion_files=list(parsed.companion_files),
        period_start=parsed.period_start,
        period_end=parsed.period_end,
        currency=parsed.currency,
        opening_balance=parsed.opening_balance,
        closing_balance=parsed.closing_balance,
        total_credits=parsed.total_credits,
        total_debits=parsed.total_debits,
        reconciliation_status=final_status,
        reconciliation_delta=recon.delta,
        provenance=parsed.provenance,
        ingested_at=now,
    )

    balances: list[BalanceSnapshot] = []
    if parsed.closing_balance is not None:
        balances.append(
            BalanceSnapshot(
                snapshot_id=make_snapshot_id(
                    parsed.account_id,
                    statement_id,
                    parsed.period_end,
                    BalanceSource.STATEMENT,
                ),
                account_id=parsed.account_id,
                statement_id=statement_id,
                as_of_date=parsed.period_end,
                balance=parsed.closing_balance,
                currency=parsed.currency,
                source=BalanceSource.STATEMENT,
            )
        )

    holdings: list[HoldingSnapshot] = []
    sym_counts: dict[str, int] = {}
    for hold in parsed.holdings:
        unit_price, price_source = resolve_holding_unit_price(hold)
        sym_up = hold.symbol.upper()
        occ = sym_counts.get(sym_up, 0) + 1
        sym_counts[sym_up] = occ
        holdings.append(
            HoldingSnapshot(
                holding_id=make_holding_id(
                    parsed.account_id,
                    statement_id,
                    parsed.period_end,
                    sym_up,
                    occ,
                ),
                account_id=parsed.account_id,
                statement_id=statement_id,
                as_of_date=parsed.period_end,
                symbol=sym_up,
                name=hold.name,
                asset_class=hold.asset_class,
                quantity=hold.quantity,
                unit_price=unit_price,
                price_source=price_source,
                market_value=hold.market_value,
                currency=hold.currency,
            )
        )

    existing_fps = store.get_existing_fingerprints(parsed.account_id)
    fingerprints = build_dedup_fingerprints(parsed.account_id, parsed.transactions)
    new_txns: list[TransactionRecord] = []
    deduped = 0
    rule_classified = 0
    uncategorized = 0

    for ptxn, fp in zip(parsed.transactions, fingerprints, strict=True):
        if fp in existing_fps:
            deduped += 1
            continue
        existing_fps.add(fp)
        merchant = normalize_merchant(ptxn.normalized_merchant or ptxn.raw_description)
        base_txn = TransactionRecord(
            txn_id=make_txn_id(parsed.account_id, fp),
            account_id=parsed.account_id,
            statement_id=statement_id,
            posted_date=ptxn.posted_date,
            dedup_fingerprint=fp,
            amount=ptxn.amount,
            currency=ptxn.currency,
            settled_usd_amount=ptxn.settled_usd_amount,
            raw_description=ptxn.raw_description,
            normalized_merchant=merchant,
            card_member_hint=ptxn.card_member_hint,
        )
        rule_id, rule_cat, rule_members = match_rule_for_transaction(base_txn, account, config.rules.rules)
        if ptxn.is_profile_transfer and rule_cat is None:
            rule_cat = "internal_transfer"
        is_transfer = ptxn.is_profile_transfer or rule_cat == "internal_transfer"
        txn_rec = base_txn.model_copy(
            update={
                "rule_id": rule_id,
                "auto_category_id": rule_cat,
                "auto_member_ids": rule_members,
                "is_internal_transfer": is_transfer,
            }
        )
        if rule_cat is not None:
            rule_classified += 1
        else:
            uncategorized += 1
        new_txns.append(txn_rec)

    all_txns_for_transfers = [*store.get_transactions(), *new_txns]
    transfer_pairs = find_transfer_pairs(all_txns_for_transfers, config)
    pair_lookup: dict[str, str] = {}
    for txn_a, txn_b in transfer_pairs:
        pair_lookup[txn_a] = txn_b
        pair_lookup[txn_b] = txn_a
    txns_post_transfer = [
        t.model_copy(update={"is_internal_transfer": True, "transfer_pair_id": pair_lookup[t.txn_id]})
        if t.txn_id in pair_lookup
        else t
        for t in all_txns_for_transfers
    ]
    all_stmts_post = [*store.get_statements(), statement_rec]
    cc_links, cc_transfer_txns = reconcile_credit_card_payments(all_stmts_post, txns_post_transfer, config, now)

    if not dry_run:
        with store.transaction() as conn:
            store.insert_statement_bundle(conn, statement_rec, balances, holdings, new_txns)
            for txn_a, txn_b in transfer_pairs:
                store.update_transaction_transfer(conn, txn_a, txn_b)
                store.update_transaction_transfer(conn, txn_b, txn_a)
            for tid in cc_transfer_txns:
                store.mark_transaction_internal_transfer(conn, tid)
            store.replace_statement_payment_links(conn, cc_links)
            if ai_job_id_to_commit is not None and ai_job_type is not None:
                store.record_committed_ai_job(conn, ai_job_id_to_commit, ai_job_type, now)

    primary_role = "pdf" if parsed.source_file.lower().endswith(".pdf") else "csv"
    logged_inputs: list[LoggedInputFile] = [
        LoggedInputFile(role=primary_role, path=parsed.source_file, sha256=parsed.file_sha256),
    ]
    for comp in parsed.companion_files:
        comp_role = "pdf" if comp.path.lower().endswith(".pdf") else "csv"
        logged_inputs.append(LoggedInputFile(role=comp_role, path=comp.path, sha256=comp.sha256))

    return StatementCommitSummary(
        statement_id=statement_id,
        account_id=parsed.account_id,
        source_file=parsed.source_file,
        reconciliation_status=final_status,
        reconciliation_delta=recon.delta,
        transactions_added=len(new_txns),
        transactions_deduped=deduped,
        holdings_added=len(holdings),
        transfers_paired=len(transfer_pairs),
        rule_classified=rule_classified,
        uncategorized=uncategorized,
        warnings=tuple(warnings),
        logged_inputs=tuple(logged_inputs),
    )


def _resolve_paired_account(
    profile: CsvProfile,
    explicit_account_id: str | None,
    acct_map: dict[str, Account],
) -> Account:
    if profile.account_id is not None:
        if profile.account_id not in acct_map:
            raise CasparError(
                f"CSV profile {profile.profile_id!r} references unknown account_id {profile.account_id!r}"
            )
        if explicit_account_id is not None and explicit_account_id != profile.account_id:
            raise CasparError(
                f"--account {explicit_account_id!r} conflicts with CSV profile {profile.profile_id!r} "
                f"(bound to {profile.account_id!r})"
            )
        return acct_map[profile.account_id]
    if explicit_account_id is None:
        raise CasparError(
            f"Multi-account CSV profile {profile.profile_id!r} requires --account <account_id> "
            "for manual paired ingest."
        )
    if explicit_account_id not in acct_map:
        raise CasparError(f"Unknown --account {explicit_account_id!r} (not in config/accounts.yaml)")
    return acct_map[explicit_account_id]


def _ensure_account_source_dir(account: Account, file_source_dir: str, label: str) -> None:
    expected = account.resolved_source_dir()
    if expected != file_source_dir:
        raise CasparError(
            f"Account {account.account_id!r} uses source_dir {expected!r}, which does not match "
            f"{label} inside {file_source_dir!r}."
        )


def _slice_already_committed(
    parsed: ParsedStatement,
    committed_stmts: Sequence[StatementRecord],
    *,
    has_explicit_as_of: bool = False,
) -> bool:
    for stmt in committed_stmts:
        if stmt.account_id != parsed.account_id:
            continue
        shas = {stmt.file_sha256, *(c.sha256 for c in stmt.companion_files)}
        if parsed.file_sha256 not in shas:
            continue
        if stmt.period_end == parsed.period_end:
            return True
        if stmt.source_format == SourceFormat.CSV_PDF_PAIR:
            if (
                not parsed.holdings
                and stmt.period_start <= parsed.period_start
                and parsed.period_end <= stmt.period_end
            ):
                return True
            if parsed.holdings and not has_explicit_as_of:
                return True
    return False


def ingest_paired_manual(
    *,
    pdf_path: Path,
    summary: PdfSummaryAnchor,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    account_id: str | None = None,
    csv_path: Path | None = None,
    positions_csv_path: Path | None = None,
    activity_csv_path: Path | None = None,
    explicit_profile_id: str | None = None,
    explicit_positions_profile_id: str | None = None,
    explicit_activity_profile_id: str | None = None,
    accept_mismatch: bool = False,
    dry_run: bool = False,
) -> StatementCommitSummary:
    """Zero-AI fast path: cross-reconcile explicit CSV(s) + PDF (or PDF-only) using CLI summary anchors."""
    acct_map = {a.account_id: a for a in config.accounts.accounts}
    resolved_pdf, pdf_rel, file_source_dir = resolve_statement_file(pdf_path, statements_dir)
    target_acct: Account | None = None
    if account_id is not None:
        if account_id not in acct_map:
            raise CasparError(f"Unknown --account {account_id!r} (not in config/accounts.yaml)")
        target_acct = acct_map[account_id]

    if positions_csv_path is not None:
        pos_p, _, _ = resolve_statement_file(
            positions_csv_path,
            statements_dir,
            expected_source_dir=file_source_dir,
        )
        pos_prof = match_csv_profile(
            pos_p,
            config.csv_profiles,
            explicit_positions_profile_id or explicit_profile_id,
            required_kind=CsvProfileKind.HOLDINGS,
            target_account=target_acct,
            file_source_dir=file_source_dir,
            accounts=config.accounts.accounts,
        )
        account = _resolve_paired_account(pos_prof, account_id, acct_map)
        _ensure_account_source_dir(account, file_source_dir, pdf_rel)
        act_p = (
            resolve_statement_file(
                activity_csv_path,
                statements_dir,
                expected_source_dir=file_source_dir,
            )[0]
            if activity_csv_path is not None
            else None
        )
        act_prof = (
            match_csv_profile(
                act_p,
                config.csv_profiles,
                explicit_activity_profile_id,
                required_kind=CsvProfileKind.TRANSACTIONS,
                target_account=account,
                file_source_dir=file_source_dir,
                accounts=config.accounts.accounts,
            )
            if act_p is not None
            else None
        )
        if act_prof is not None and act_prof.account_id is not None and act_prof.account_id != account.account_id:
            raise CasparError(
                f"Activity CSV profile {act_prof.profile_id!r} is bound to {act_prof.account_id!r}, "
                f"which conflicts with target account {account.account_id!r}"
            )
        prov = f"paired-manual:{pos_prof.profile_id}" + (f"+{act_prof.profile_id}" if act_prof else "")
        bundle = build_paired_statement(
            statements_dir=statements_dir,
            account=account,
            pdf_path=resolved_pdf,
            summary=summary,
            provenance=prov,
            positions_csv_path=pos_p,
            positions_profile=pos_prof,
            activity_csv_path=act_p,
            activity_profile=act_prof,
        )
    elif csv_path is not None:
        c_p, _, _ = resolve_statement_file(
            csv_path,
            statements_dir,
            expected_source_dir=file_source_dir,
        )
        dual_match = (
            match_dual_table_profiles(
                c_p,
                config.csv_profiles,
                positions_profile_id=explicit_positions_profile_id,
                activity_profile_id=explicit_activity_profile_id,
                target_account=target_acct,
                file_source_dir=file_source_dir,
                accounts=config.accounts.accounts,
            )
            if explicit_profile_id is None
            else None
        )
        if dual_match is not None:
            dual_pos, dual_act = dual_match
            account = _resolve_paired_account(dual_pos, account_id, acct_map)
            _ensure_account_source_dir(account, file_source_dir, pdf_rel)
            bundle = build_paired_statement(
                statements_dir=statements_dir,
                account=account,
                pdf_path=resolved_pdf,
                summary=summary,
                provenance=f"paired-manual:{dual_pos.profile_id}+{dual_act.profile_id}",
                positions_csv_path=c_p,
                positions_profile=dual_pos,
                activity_csv_path=c_p,
                activity_profile=dual_act,
            )
        else:
            c_prof = match_csv_profile(
                c_p,
                config.csv_profiles,
                explicit_profile_id,
                target_account=target_acct,
                file_source_dir=file_source_dir,
                accounts=config.accounts.accounts,
            )
            account = _resolve_paired_account(c_prof, account_id, acct_map)
            _ensure_account_source_dir(account, file_source_dir, pdf_rel)
            bundle = build_paired_statement(
                statements_dir=statements_dir,
                account=account,
                pdf_path=resolved_pdf,
                summary=summary,
                provenance=f"paired-manual:{c_prof.profile_id}",
                csv_path=c_p,
                csv_profile=c_prof,
            )
    elif target_acct is not None:
        _ensure_account_source_dir(target_acct, file_source_dir, pdf_rel)
        bundle = build_paired_statement(
            statements_dir=statements_dir,
            account=target_acct,
            pdf_path=resolved_pdf,
            summary=summary,
            provenance="paired-manual:pdf-summary-only",
        )
    else:
        raise CasparError("Manual paired ingest requires --csv, --positions-csv, or --account alongside --pdf")

    return commit_parsed_statement(
        bundle.statement,
        config,
        store,
        excluded_boundary_txns=bundle.excluded_boundary_txns,
        extra_warnings=bundle.warnings,
        accept_mismatch=accept_mismatch,
        dry_run=dry_run,
    )


def ingest_path(
    target: Path | None,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    source_dir: str | None = None,
    explicit_profile_id: str | None = None,
    explicit_account_id: str | None = None,
    as_of_date: date | None = None,
    accept_mismatch: bool = False,
    dry_run: bool = False,
) -> IngestRunSummary:
    """Ingest standalone deterministic CSV statements and detect paired CSV+PDF statements in statements_dir."""
    stmt_root = statements_dir.expanduser().resolve()
    if target is not None:
        scan_target = resolve_statement_target(target, stmt_root)
    elif source_dir is not None:
        cand = (stmt_root / source_dir).resolve()
        if not cand.is_relative_to(stmt_root) or cand.parent != stmt_root or source_dir.startswith("."):
            raise CasparError(
                f"Invalid --source-dir {source_dir!r}: must be a top-level subdirectory inside {stmt_root}"
            )
        if not cand.is_dir():
            raise CasparError(f"Source directory does not exist: {cand}")
        scan_target = cand
    else:
        if not stmt_root.is_dir():
            raise CasparError(f"Statements directory does not exist: {stmt_root}")
        scan_target = stmt_root

    acct_map = {a.account_id: a for a in config.accounts.accounts}
    if explicit_account_id is not None and explicit_account_id not in acct_map:
        raise CasparError(f"Unknown --account {explicit_account_id!r} (not in config/accounts.yaml)")

    pending_pairs: list[DiscoveredStatementPair] = []
    pending_pdfs: list[Path] = []
    staged_batches: list[list[ParsedStatement]] = []
    seen_acct_shas: set[tuple[str, str, date | None]] = set()
    target_acct_opt = acct_map[explicit_account_id] if explicit_account_id is not None else None

    if scan_target.is_file():
        resolved_file, rel_path, file_source_dir = resolve_statement_file(scan_target, stmt_root)
        if resolved_file.suffix.lower() == ".pdf":
            return IngestRunSummary(committed=(), pending_pairs=(), pending_pdfs=(resolved_file,))
        if resolved_file.suffix.lower() != ".csv":
            return IngestRunSummary(committed=(), pending_pairs=(), pending_pdfs=())
        profile = match_csv_profile(
            resolved_file,
            config.csv_profiles,
            explicit_profile_id,
            target_account=target_acct_opt,
            file_source_dir=file_source_dir,
            accounts=config.accounts.accounts,
        )
        if explicit_account_id is not None:
            target_account = _resolve_paired_account(profile, explicit_account_id, acct_map)
            _ensure_account_source_dir(target_account, file_source_dir, rel_path)
            parsed_list = [
                parse_csv_statement(
                    resolved_file,
                    profile,
                    target_account,
                    as_of_date=as_of_date,
                    source_rel_path=rel_path,
                )
            ]
        else:
            parsed_list = parse_csv_statements(
                resolved_file,
                profile,
                config,
                as_of_date=as_of_date,
                source_rel_path=rel_path,
            )
            for parsed in parsed_list:
                _ensure_account_source_dir(acct_map[parsed.account_id], file_source_dir, rel_path)
        for parsed in parsed_list:
            validate_statement_for_commit(
                parsed,
                config,
                store,
                accept_mismatch=accept_mismatch,
                seen_acct_shas=seen_acct_shas,
            )
        staged_batches.append(parsed_list)
    else:
        disc = discover_statement_files(scan_target, stmt_root)
        if disc.misplaced_root_files:
            names = ", ".join(p.name for p in disc.misplaced_root_files)
            raise CasparError(
                f"Misplaced statement file(s) at root of statements_dir ({stmt_root}): {names}. "
                "Move them into <statements_dir>/<source_dir>/<YYYY>/ before ingesting."
            )

        accts_by_dir: dict[str, list[Account]] = {}
        for acct in config.accounts.accounts:
            accts_by_dir.setdefault(acct.resolved_source_dir(), []).append(acct)

        committed_stmts = store.get_statements()

        def _is_pdf_committed_in_dir(pdf_p: Path, sdir: str) -> bool:
            pdf_sha = compute_file_sha256(pdf_p.read_bytes())
            return any(
                store.has_statement_sha256(pdf_sha, account_id=acct.account_id, period_end=None)
                for acct in accts_by_dir.get(sdir, ())
            )

        for pair in disc.pairs:
            if not _is_pdf_committed_in_dir(pair.pdf_path, pair.source_dir):
                pending_pairs.append(pair)
        for sdir, pdf_p in disc.unpaired_pdfs:
            if not _is_pdf_committed_in_dir(pdf_p, sdir):
                pending_pdfs.append(pdf_p)

        for file_source_dir, file_path in disc.unpaired_csvs:
            if explicit_profile_id is None and file_source_dir not in accts_by_dir:
                continue
            rel_path = file_path.resolve().relative_to(stmt_root).as_posix()
            csv_sha = compute_file_sha256(file_path.read_bytes())
            dir_acct_ids = {a.account_id for a in accts_by_dir.get(file_source_dir, ())}
            already_paired_in_dir = any(
                s.source_format == SourceFormat.CSV_PDF_PAIR
                and s.account_id in dir_acct_ids
                and csv_sha in {s.file_sha256, *(c.sha256 for c in s.companion_files)}
                for s in committed_stmts
            )
            if explicit_profile_id is None and already_paired_in_dir:
                dual_match = match_dual_table_profiles(
                    file_path,
                    config.csv_profiles,
                    target_account=target_acct_opt,
                    file_source_dir=file_source_dir,
                    accounts=config.accounts.accounts,
                )
                if dual_match is not None and as_of_date is None:
                    continue

            profile = match_csv_profile(
                file_path,
                config.csv_profiles,
                explicit_profile_id,
                target_account=target_acct_opt,
                file_source_dir=file_source_dir,
                accounts=config.accounts.accounts,
            )
            try:
                if explicit_account_id is not None:
                    target_account = _resolve_paired_account(profile, explicit_account_id, acct_map)
                    _ensure_account_source_dir(target_account, file_source_dir, rel_path)
                    parsed_list = [
                        parse_csv_statement(
                            file_path,
                            profile,
                            target_account,
                            as_of_date=as_of_date,
                            source_rel_path=rel_path,
                        )
                    ]
                else:
                    parsed_list = parse_csv_statements(
                        file_path,
                        profile,
                        config,
                        as_of_date=as_of_date,
                        source_rel_path=rel_path,
                    )
                    for parsed in parsed_list:
                        _ensure_account_source_dir(acct_map[parsed.account_id], file_source_dir, rel_path)
            except CasparError as exc:
                if already_paired_in_dir and "contained zero parseable transactions" in str(exc):
                    continue
                raise

            new_slices = [
                p
                for p in parsed_list
                if not _slice_already_committed(p, committed_stmts, has_explicit_as_of=(as_of_date is not None))
            ]
            if not new_slices:
                continue
            for parsed in new_slices:
                validate_statement_for_commit(
                    parsed,
                    config,
                    store,
                    accept_mismatch=accept_mismatch,
                    seen_acct_shas=seen_acct_shas,
                )
            staged_batches.append(new_slices)

    committed: list[StatementCommitSummary] = []
    for parsed_list in staged_batches:
        for parsed in parsed_list:
            summary = commit_parsed_statement(
                parsed,
                config,
                store,
                accept_mismatch=accept_mismatch,
                dry_run=dry_run,
            )
            committed.append(summary)

    return IngestRunSummary(
        committed=tuple(committed),
        pending_pairs=tuple(pending_pairs),
        pending_pdfs=tuple(pending_pdfs),
    )
