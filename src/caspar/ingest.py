"""Statement ingestion pipeline (CSV, OFX, QFX) with ACID commits and PDF detection."""

from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from caspar.models import (
    BalanceSnapshot,
    BalanceSource,
    CasparError,
    HoldingSnapshot,
    ParsedStatement,
    ReconciliationStatus,
    StatementRecord,
    TransactionRecord,
    WorkspaceConfig,
)
from caspar.parsers import match_csv_profile, parse_csv_statement, parse_ofx_statement
from caspar.reconcile import (
    build_dedup_fingerprints,
    find_transfer_pairs,
    match_rule_for_transaction,
    normalize_merchant,
    reconcile_statement,
    resolve_holding_unit_price,
)
from caspar.workspace import utc_now

if TYPE_CHECKING:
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
    archived_path: Path | None


@dataclass(frozen=True, slots=True)
class IngestRunSummary:
    committed: tuple[StatementCommitSummary, ...]
    pending_pdfs: tuple[Path, ...]


def commit_parsed_statement(
    parsed: ParsedStatement,
    source_path: Path | None,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool = False,
    dry_run: bool = False,
    ai_job_id_to_commit: str | None = None,
    ai_job_type: str | None = None,
) -> StatementCommitSummary:
    """Validate, reconcile, deduplicate, and atomically commit a ParsedStatement into SQLite."""
    account_map = {a.account_id: a for a in config.accounts.accounts}
    if parsed.account_id not in account_map:
        raise CasparError(f"Unknown account_id {parsed.account_id!r} for statement {parsed.source_file!r}")
    account = account_map[parsed.account_id]

    if store.has_statement_sha256(parsed.file_sha256):
        raise CasparError(
            f"Duplicate statement rejected: {parsed.source_file!r} (sha256={parsed.file_sha256[:12]}...) "
            "has already been ingested."
        )

    recon = reconcile_statement(parsed)
    final_status = recon.status
    if recon.status == ReconciliationStatus.MISMATCH:
        if not accept_mismatch:
            diag_lines = "\n".join(f"  - {line}" for line in recon.diagnostics)
            raise CasparError(
                f"Reconciliation mismatch on {parsed.source_file!r} (delta={recon.delta} {parsed.currency}):\n"
                f"{diag_lines}\n"
                "Run `caspar export-ai reconcile` for AI-assisted diagnosis, or pass --accept-mismatch."
            )
        final_status = ReconciliationStatus.MANUAL

    now = utc_now()
    statement_id = f"stmt-{parsed.period_end.strftime('%Y%m')}-{uuid.uuid4().hex[:8]}"
    archive_rel = f"archive/{parsed.period_end.strftime('%Y-%m')}/{parsed.source_file}"

    statement_rec = StatementRecord(
        statement_id=statement_id,
        account_id=parsed.account_id,
        source_file=archive_rel,
        source_format=parsed.source_format,
        file_sha256=parsed.file_sha256,
        period_start=parsed.period_start,
        period_end=parsed.period_end,
        currency=parsed.currency,
        opening_balance=parsed.opening_balance,
        closing_balance=parsed.closing_balance,
        reconciliation_status=final_status,
        reconciliation_delta=recon.delta,
        provenance=parsed.provenance,
        ingested_at=now,
    )

    balances: list[BalanceSnapshot] = []
    if parsed.closing_balance is not None:
        balances.append(
            BalanceSnapshot(
                snapshot_id=f"bal-{uuid.uuid4().hex[:10]}",
                account_id=parsed.account_id,
                statement_id=statement_id,
                as_of_date=parsed.period_end,
                balance=parsed.closing_balance,
                currency=parsed.currency,
                source=BalanceSource.STATEMENT,
            )
        )

    holdings: list[HoldingSnapshot] = []
    for hold in parsed.holdings:
        unit_price, price_source = resolve_holding_unit_price(hold)
        holdings.append(
            HoldingSnapshot(
                holding_id=f"hold-{uuid.uuid4().hex[:10]}",
                account_id=parsed.account_id,
                statement_id=statement_id,
                as_of_date=parsed.period_end,
                symbol=hold.symbol.upper(),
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
            txn_id=f"txn-{uuid.uuid4().hex[:10]}",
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
        is_transfer = rule_cat == "internal_transfer"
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

    archived_path: Path | None = None
    if not dry_run:
        with store.transaction() as conn:
            store.insert_statement_bundle(conn, statement_rec, balances, holdings, new_txns)
            for txn_a, txn_b in transfer_pairs:
                store.update_transaction_transfer(conn, txn_a, True, txn_b)
                store.update_transaction_transfer(conn, txn_b, True, txn_a)
            if ai_job_id_to_commit is not None and ai_job_type is not None:
                store.record_committed_ai_job(conn, ai_job_id_to_commit, ai_job_type, now)

        if source_path is not None and source_path.exists():
            dest_dir = data_dir / "archive" / parsed.period_end.strftime("%Y-%m")
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / source_path.name
            if source_path.resolve() != dest.resolve():
                shutil.move(str(source_path), str(dest))
            archived_path = dest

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
        archived_path=archived_path,
    )


def ingest_path(
    target: Path | None,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    explicit_profile_id: str | None = None,
    explicit_account_id: str | None = None,
    accept_mismatch: bool = False,
    dry_run: bool = False,
) -> IngestRunSummary:
    """Ingest all deterministic CSV/OFX/QFX statements from inbox/ or an explicit path."""
    scan_target = target.expanduser().resolve() if target is not None else (data_dir / "inbox")
    if not scan_target.exists():
        raise CasparError(f"Ingest path does not exist: {scan_target}")

    files: list[Path] = (
        [scan_target]
        if scan_target.is_file()
        else sorted(p for p in scan_target.iterdir() if p.is_file() and not p.name.startswith("."))
    )

    committed: list[StatementCommitSummary] = []
    pending_pdfs: list[Path] = []
    account_map = {a.account_id: a for a in config.accounts.accounts}

    for file_path in files:
        suffix = file_path.suffix.lower()
        if suffix == ".pdf":
            pending_pdfs.append(file_path)
            continue
        if suffix == ".csv":
            profile = match_csv_profile(file_path, config.csv_profiles, explicit_profile_id)
            if profile.account_id not in account_map:
                raise CasparError(
                    f"CSV profile {profile.profile_id!r} references unknown account_id {profile.account_id!r}"
                )
            parsed = parse_csv_statement(file_path, profile, account_map[profile.account_id])
        elif suffix in (".ofx", ".qfx"):
            parsed = parse_ofx_statement(file_path, config, explicit_account_id)
        else:
            continue

        summary = commit_parsed_statement(
            parsed,
            file_path,
            data_dir,
            config,
            store,
            accept_mismatch=accept_mismatch,
            dry_run=dry_run,
        )
        committed.append(summary)

    return IngestRunSummary(committed=tuple(committed), pending_pdfs=tuple(pending_pdfs))
