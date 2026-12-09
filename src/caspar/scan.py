"""Read-only statement directory triage (`caspar scan`) with source-integrity checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from caspar.models import Account, CasparError, SourceFormat, StatementRecord, WorkspaceConfig
from caspar.parsers import (
    discover_statement_files,
    find_unconfigured_accounts_in_csv,
    match_csv_profile,
    match_dual_table_profiles,
    parse_csv_statements,
)
from caspar.reconcile import compute_file_sha256

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from caspar.models import ParsedStatement
    from caspar.storage import LedgerStore


@dataclass(frozen=True, slots=True)
class IntegrityIssue:
    """Missing, escaped, or SHA-mismatched source/companion file for a committed statement."""

    statement_id: str
    path: str
    reason: str


@dataclass(frozen=True, slots=True)
class UnconfiguredCsvAccounts:
    """Multi-account CSV containing account_column values not present in config/accounts.yaml."""

    source_dir: str
    path: str
    profile_id: str
    unconfigured_identifiers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PendingExtractionItem:
    """Unprocessed PDF (paired or unpaired) awaiting `export-ai extract` or manual paired ingest."""

    source_dir: str
    pdf_path: str
    paired_csv_paths: tuple[str, ...] = ()
    candidate_csv_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReadyStandaloneCsv:
    """Standalone CSV matching profile(s) with uncommitted statement slices."""

    source_dir: str
    path: str
    profile_ids: tuple[str, ...]
    account_ids: tuple[str, ...]
    note: str | None = None


@dataclass(frozen=True, slots=True)
class AlreadyIngestedItem:
    """Source file already reflected in committed ledger statements."""

    source_dir: str
    path: str
    companion_paths: tuple[str, ...]
    statement_ids: tuple[str, ...]
    account_ids: tuple[str, ...]
    partial_coverage_note: str | None = None


@dataclass(frozen=True, slots=True)
class ScanReport:
    """Deterministic read-only triage report for statements_dir."""

    statements_dir: str
    scanned_scope: str
    integrity_issues: tuple[IntegrityIssue, ...] = ()
    misplaced_root_files: tuple[str, ...] = ()
    unonboarded_source_dirs: tuple[str, ...] = ()
    unmatched_csvs: tuple[tuple[str, str], ...] = ()
    ambiguous_csvs: tuple[tuple[str, str, str], ...] = ()
    unconfigured_csv_accounts: tuple[UnconfiguredCsvAccounts, ...] = ()
    pending_extractions: tuple[PendingExtractionItem, ...] = ()
    ready_standalone_csvs: tuple[ReadyStandaloneCsv, ...] = ()
    already_ingested: tuple[AlreadyIngestedItem, ...] = ()

    @property
    def has_errors(self) -> bool:
        return bool(self.integrity_issues or self.misplaced_root_files)


def _slice_covered(parsed: ParsedStatement, committed_stmts: Sequence[StatementRecord]) -> bool:
    for stmt in committed_stmts:
        if stmt.account_id != parsed.account_id:
            continue
        shas = {stmt.file_sha256, *(c.sha256 for c in stmt.companion_files)}
        if parsed.file_sha256 not in shas:
            continue
        if stmt.period_end == parsed.period_end:
            return True
        if parsed.holdings:
            return True
        if (
            stmt.source_format == SourceFormat.CSV_PDF_PAIR
            and stmt.period_start <= parsed.period_start
            and parsed.period_end <= stmt.period_end
        ):
            return True
    return False


def scan_statements(
    data_dir: Path,
    statements_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    source_dir: str | None = None,
) -> ScanReport:
    """Scan statements_dir (or one source_dir) read-only and triage every statement file."""
    del data_dir  # ledger is already bound via store; signature stays aligned with other ops
    stmt_root = statements_dir.expanduser().resolve()
    if not stmt_root.is_dir():
        raise CasparError(f"Statements directory does not exist: {stmt_root}")

    if source_dir is not None:
        scan_root = (stmt_root / source_dir).resolve()
        if not scan_root.is_relative_to(stmt_root) or scan_root.parent != stmt_root or source_dir.startswith("."):
            raise CasparError(
                f"Invalid --source-dir {source_dir!r}: must be a top-level subdirectory inside {stmt_root}"
            )
        if not scan_root.is_dir():
            raise CasparError(f"Source directory does not exist: {scan_root}")
        scanned_scope = f"{stmt_root}/{source_dir}"
    else:
        scan_root = stmt_root
        scanned_scope = str(stmt_root)

    acct_map = {a.account_id: a for a in config.accounts.accounts}
    accts_by_dir: dict[str, list[Account]] = {}
    for acct in config.accounts.accounts:
        accts_by_dir.setdefault(acct.resolved_source_dir(), []).append(acct)

    committed_stmts = store.get_statements()

    # 1. Integrity check on committed source & companion files in scope
    integrity_issues: list[IntegrityIssue] = []
    for stmt in committed_stmts:
        stmt_acct = acct_map.get(stmt.account_id)
        if source_dir is not None:
            stmt_dir = stmt_acct.resolved_source_dir() if stmt_acct is not None else stmt.source_file.split("/", 1)[0]
            if stmt_dir != source_dir:
                continue

        files_to_verify = [(stmt.source_file, stmt.file_sha256)] + [
            (comp.path, comp.sha256) for comp in stmt.companion_files
        ]
        for rel_p, expected_sha in files_to_verify:
            resolved_p = (stmt_root / rel_p).resolve()
            if not resolved_p.is_relative_to(stmt_root):
                integrity_issues.append(
                    IntegrityIssue(
                        statement_id=stmt.statement_id,
                        path=rel_p,
                        reason="path escapes statements_dir",
                    )
                )
            elif not resolved_p.is_file():
                integrity_issues.append(
                    IntegrityIssue(
                        statement_id=stmt.statement_id,
                        path=rel_p,
                        reason="missing file",
                    )
                )
            else:
                actual_sha = compute_file_sha256(resolved_p.read_bytes())
                if actual_sha != expected_sha:
                    integrity_issues.append(
                        IntegrityIssue(
                            statement_id=stmt.statement_id,
                            path=rel_p,
                            reason=f"SHA-256 mismatch (expected {expected_sha[:12]}..., got {actual_sha[:12]}...)",
                        )
                    )

    # 2. Discover directory tree
    disc = discover_statement_files(scan_root, stmt_root)
    misplaced_root = tuple(p.relative_to(stmt_root).as_posix() for p in disc.misplaced_root_files)

    if source_dir is not None:
        top_dirs = [source_dir]
    else:
        top_dirs = sorted(d.name for d in stmt_root.iterdir() if d.is_dir() and not d.name.startswith("."))
    unonboarded_dirs = tuple(d for d in top_dirs if d not in accts_by_dir)

    # Index committed files by sha256 -> list[StatementRecord]
    stmts_by_file_sha: dict[str, list[StatementRecord]] = {}
    for stmt in committed_stmts:
        stmts_by_file_sha.setdefault(stmt.file_sha256, []).append(stmt)
        for comp in stmt.companion_files:
            stmts_by_file_sha.setdefault(comp.sha256, []).append(stmt)

    # Index unpaired CSVs per source_dir for PDF candidate hints
    unpaired_csvs_by_dir: dict[str, list[Path]] = {}
    for sdir, csv_p in disc.unpaired_csvs:
        unpaired_csvs_by_dir.setdefault(sdir, []).append(csv_p)

    pending_extractions: list[PendingExtractionItem] = []
    already_ingested: list[AlreadyIngestedItem] = []
    unmatched_csvs: list[tuple[str, str]] = []
    ambiguous_csvs: list[tuple[str, str, str]] = []
    unconfigured_csv_accounts: list[UnconfiguredCsvAccounts] = []
    ready_standalone: list[ReadyStandaloneCsv] = []

    def _partial_coverage_note(sdir: str, covered_account_ids: set[str]) -> str | None:
        dir_accts = [a.account_id for a in accts_by_dir.get(sdir, ())]
        if len(dir_accts) <= 1:
            return None
        missing = sorted(a for a in dir_accts if a not in covered_account_ids)
        if not missing:
            return None
        covered_s = ", ".join(sorted(covered_account_ids))
        missing_s = ", ".join(missing)
        return (
            f"Partial coverage in {sdir!r}: committed for {covered_s}; "
            f"uncommitted configured account(s) in same source_dir: {missing_s}"
        )

    # 3. Classify stem-matched CSV+PDF pairs
    for pair in disc.pairs:
        if pair.source_dir not in accts_by_dir:
            continue
        dir_acct_ids = {a.account_id for a in accts_by_dir[pair.source_dir]}
        pdf_rel = pair.pdf_path.relative_to(stmt_root).as_posix()
        paired_csv_rels: list[str] = []
        for cp in (pair.csv_path, pair.positions_csv_path, pair.activity_csv_path):
            if cp is not None:
                paired_csv_rels.append(cp.relative_to(stmt_root).as_posix())

        pdf_sha = compute_file_sha256(pair.pdf_path.read_bytes())
        matched_stmts = [s for s in stmts_by_file_sha.get(pdf_sha, ()) if s.account_id in dir_acct_ids]
        if matched_stmts:
            covered_accts = {s.account_id for s in matched_stmts}
            already_ingested.append(
                AlreadyIngestedItem(
                    source_dir=pair.source_dir,
                    path=pdf_rel,
                    companion_paths=tuple(paired_csv_rels),
                    statement_ids=tuple(sorted({s.statement_id for s in matched_stmts})),
                    account_ids=tuple(sorted(covered_accts)),
                    partial_coverage_note=_partial_coverage_note(pair.source_dir, covered_accts),
                )
            )
        else:
            pending_extractions.append(
                PendingExtractionItem(
                    source_dir=pair.source_dir,
                    pdf_path=pdf_rel,
                    paired_csv_paths=tuple(paired_csv_rels),
                )
            )

    # 4. Classify unpaired PDFs
    for sdir, pdf_p in disc.unpaired_pdfs:
        if sdir not in accts_by_dir:
            continue
        dir_acct_ids = {a.account_id for a in accts_by_dir[sdir]}
        pdf_rel = pdf_p.relative_to(stmt_root).as_posix()
        pdf_sha = compute_file_sha256(pdf_p.read_bytes())
        matched_stmts = [s for s in stmts_by_file_sha.get(pdf_sha, ()) if s.account_id in dir_acct_ids]
        if matched_stmts:
            covered_accts = {s.account_id for s in matched_stmts}
            already_ingested.append(
                AlreadyIngestedItem(
                    source_dir=sdir,
                    path=pdf_rel,
                    companion_paths=(),
                    statement_ids=tuple(sorted({s.statement_id for s in matched_stmts})),
                    account_ids=tuple(sorted(covered_accts)),
                    partial_coverage_note=_partial_coverage_note(sdir, covered_accts),
                )
            )
        else:
            same_folder_csvs = [
                cp.relative_to(stmt_root).as_posix()
                for cp in unpaired_csvs_by_dir.get(sdir, ())
                if cp.parent == pdf_p.parent
            ]
            other_folder_csvs = [
                cp.relative_to(stmt_root).as_posix()
                for cp in unpaired_csvs_by_dir.get(sdir, ())
                if cp.parent != pdf_p.parent
            ]
            pending_extractions.append(
                PendingExtractionItem(
                    source_dir=sdir,
                    pdf_path=pdf_rel,
                    candidate_csv_paths=tuple([*same_folder_csvs, *other_folder_csvs]),
                )
            )

    # 5. Classify unpaired CSVs
    for sdir, csv_p in disc.unpaired_csvs:
        if sdir not in accts_by_dir:
            continue
        dir_acct_ids = {a.account_id for a in accts_by_dir[sdir]}
        csv_rel = csv_p.relative_to(stmt_root).as_posix()
        csv_sha = compute_file_sha256(csv_p.read_bytes())
        committed_for_csv = [s for s in stmts_by_file_sha.get(csv_sha, ()) if s.account_id in dir_acct_ids]

        dual_match = match_dual_table_profiles(
            csv_p,
            config.csv_profiles,
            file_source_dir=sdir,
            accounts=config.accounts.accounts,
        )
        if dual_match is not None:
            dual_pos, dual_act = dual_match
            unconf = find_unconfigured_accounts_in_csv(csv_p, dual_pos, config)
            if unconf:
                unconfigured_csv_accounts.append(
                    UnconfiguredCsvAccounts(
                        source_dir=sdir,
                        path=csv_rel,
                        profile_id=dual_pos.profile_id,
                        unconfigured_identifiers=tuple(unconf),
                    )
                )
                continue
            if committed_for_csv:
                covered_accts = {s.account_id for s in committed_for_csv}
                already_ingested.append(
                    AlreadyIngestedItem(
                        source_dir=sdir,
                        path=csv_rel,
                        companion_paths=(),
                        statement_ids=tuple(sorted({s.statement_id for s in committed_for_csv})),
                        account_ids=tuple(sorted(covered_accts)),
                        partial_coverage_note=_partial_coverage_note(sdir, covered_accts),
                    )
                )
                continue
            try:
                parsed_dual = parse_csv_statements(csv_p, dual_pos, config, source_rel_path=csv_rel)
                dual_accts = tuple(sorted({p.account_id for p in parsed_dual}))
            except CasparError:
                dual_accts = ()
            ready_standalone.append(
                ReadyStandaloneCsv(
                    source_dir=sdir,
                    path=csv_rel,
                    profile_ids=(dual_pos.profile_id, dual_act.profile_id),
                    account_ids=dual_accts,
                    note="Dual-table CSV (pair with --pdf for export-ai extract or manual paired ingest)",
                )
            )
            continue

        try:
            prof = match_csv_profile(
                csv_p,
                config.csv_profiles,
                file_source_dir=sdir,
                accounts=config.accounts.accounts,
            )
        except CasparError as exc:
            msg = str(exc)
            if "Ambiguous CSV profile match" in msg:
                ambiguous_csvs.append((sdir, csv_rel, msg))
            else:
                unmatched_csvs.append((sdir, csv_rel))
            continue

        unconf = find_unconfigured_accounts_in_csv(csv_p, prof, config)
        if unconf:
            unconfigured_csv_accounts.append(
                UnconfiguredCsvAccounts(
                    source_dir=sdir,
                    path=csv_rel,
                    profile_id=prof.profile_id,
                    unconfigured_identifiers=tuple(unconf),
                )
            )
            continue

        try:
            parsed_list = parse_csv_statements(csv_p, prof, config, source_rel_path=csv_rel)
        except CasparError as exc:
            if committed_for_csv and "contained zero parseable transactions" in str(exc):
                covered_accts = {s.account_id for s in committed_for_csv}
                already_ingested.append(
                    AlreadyIngestedItem(
                        source_dir=sdir,
                        path=csv_rel,
                        companion_paths=(),
                        statement_ids=tuple(sorted({s.statement_id for s in committed_for_csv})),
                        account_ids=tuple(sorted(covered_accts)),
                        partial_coverage_note=_partial_coverage_note(sdir, covered_accts),
                    )
                )
            else:
                unmatched_csvs.append((sdir, csv_rel))
            continue

        uncommitted_slices = [p for p in parsed_list if not _slice_covered(p, committed_stmts)]
        if not uncommitted_slices:
            matching_for_slices = [s for s in committed_for_csv if s.account_id in {p.account_id for p in parsed_list}]
            covered_accts = {s.account_id for s in matching_for_slices} or {p.account_id for p in parsed_list}
            already_ingested.append(
                AlreadyIngestedItem(
                    source_dir=sdir,
                    path=csv_rel,
                    companion_paths=(),
                    statement_ids=tuple(sorted({s.statement_id for s in matching_for_slices})),
                    account_ids=tuple(sorted(covered_accts)),
                    partial_coverage_note=_partial_coverage_note(sdir, covered_accts),
                )
            )
        else:
            ready_standalone.append(
                ReadyStandaloneCsv(
                    source_dir=sdir,
                    path=csv_rel,
                    profile_ids=(prof.profile_id,),
                    account_ids=tuple(sorted({p.account_id for p in uncommitted_slices})),
                )
            )

    return ScanReport(
        statements_dir=str(stmt_root),
        scanned_scope=scanned_scope,
        integrity_issues=tuple(integrity_issues),
        misplaced_root_files=misplaced_root,
        unonboarded_source_dirs=unonboarded_dirs,
        unmatched_csvs=tuple(unmatched_csvs),
        ambiguous_csvs=tuple(ambiguous_csvs),
        unconfigured_csv_accounts=tuple(unconfigured_csv_accounts),
        pending_extractions=tuple(pending_extractions),
        ready_standalone_csvs=tuple(ready_standalone),
        already_ingested=tuple(already_ingested),
    )


def format_scan_report(report: ScanReport, *, verbose: bool = False) -> str:
    """Format ScanReport as clear human-readable triage sections."""
    lines: list[str] = [f"Caspar Statement Scan: {report.scanned_scope}"]

    if report.has_errors:
        lines.append("\n[1] Misplaced / Integrity Issues (ACTION REQUIRED):")
        for issue in report.integrity_issues:
            lines.append(f"  - INTEGRITY [{issue.statement_id}] {issue.path}: {issue.reason}")
        for root_f in report.misplaced_root_files:
            lines.append(f"  - MISPLACED {root_f}: move into <statements_dir>/<source_dir>/<YYYY>/ before ingesting.")

    has_onboarding = bool(
        report.unonboarded_source_dirs
        or report.unmatched_csvs
        or report.ambiguous_csvs
        or report.unconfigured_csv_accounts
    )
    if has_onboarding:
        lines.append("\n[2] Needs Onboarding:")
        for sdir in report.unonboarded_source_dirs:
            lines.append(
                f"  - Source directory {sdir!r}: zero configured accounts "
                f"(run `caspar onboard start --source-dir {sdir} ...`)"
            )
        for sdir, rel in report.unmatched_csvs:
            lines.append(f"  - Unmatched CSV [{sdir}]: {rel} (run `caspar onboard start` or add profile)")
        for sdir, rel, msg in report.ambiguous_csvs:
            lines.append(f"  - Ambiguous CSV [{sdir}]: {rel} ({msg})")
        for unconf in report.unconfigured_csv_accounts:
            idents = ", ".join(unconf.unconfigured_identifiers)
            lines.append(
                f"  - Unconfigured account(s) in [{unconf.source_dir}] {unconf.path} "
                f"(profile {unconf.profile_id}): {idents}"
            )

    if report.pending_extractions:
        lines.append("\n[3] Pending Extraction (PDF / CSV+PDF):")
        for item in report.pending_extractions:
            if item.paired_csv_paths:
                csvs_s = ", ".join(item.paired_csv_paths)
                lines.append(
                    f"  - [{item.source_dir}] {item.pdf_path} + [{csvs_s}] "
                    "(stem-paired; run `caspar export-ai extract`)"
                )
            elif item.candidate_csv_paths:
                cands_s = ", ".join(item.candidate_csv_paths)
                lines.append(f"  - [{item.source_dir}] {item.pdf_path} (unpaired PDF; candidate CSVs: {cands_s})")
            else:
                lines.append(f"  - [{item.source_dir}] {item.pdf_path} (PDF-only; pass `--pdf ... --account ...`)")

    if report.ready_standalone_csvs:
        lines.append("\n[4] Ready for Deterministic Ingest (Standalone CSVs):")
        for ready_item in report.ready_standalone_csvs:
            profs_s = "+".join(ready_item.profile_ids)
            accts_s = ", ".join(ready_item.account_ids) if ready_item.account_ids else "?"
            note_s = f" — {ready_item.note}" if ready_item.note else ""
            lines.append(
                f"  - [{ready_item.source_dir}] {ready_item.path} (profile={profs_s}, accounts={accts_s}){note_s}"
            )

    if report.already_ingested:
        lines.append(f"\n[5] Already Ingested ({len(report.already_ingested)} item(s)):")
        for ingested_item in report.already_ingested:
            stmts_s = ", ".join(ingested_item.statement_ids)
            accts_s = ", ".join(ingested_item.account_ids)
            if ingested_item.partial_coverage_note:
                lines.append(
                    f"  - [{ingested_item.source_dir}] {ingested_item.path} "
                    f"(statements={stmts_s}, accounts={accts_s}) [{ingested_item.partial_coverage_note}]"
                )
            elif verbose:
                comp_s = (
                    f" (paired: {', '.join(ingested_item.companion_paths)})" if ingested_item.companion_paths else ""
                )
                lines.append(
                    f"  - [{ingested_item.source_dir}] {ingested_item.path}{comp_s} "
                    f"(statements={stmts_s}, accounts={accts_s})"
                )
            else:
                lines.append(f"  - [{ingested_item.source_dir}] {ingested_item.path} ({stmts_s})")

    if (
        not report.has_errors
        and not has_onboarding
        and not report.pending_extractions
        and not report.ready_standalone_csvs
        and not report.already_ingested
    ):
        lines.append("\nNo statement files found in statements_dir.")

    return "\n".join(lines)
