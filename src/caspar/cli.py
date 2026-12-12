"""Caspar CLI entrypoint with strict exit codes (0=ok, 1=domain/validation, 2=usage/config)."""

from __future__ import annotations

import argparse
import sys
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from caspar.ai_jobs import (
    ExplicitExtractPair,
    export_categorize_job,
    export_extract_job,
    export_reconcile_job,
    export_review_job,
    import_ai_job,
)
from caspar.analytics import compute_credit_card_payments
from caspar.backtest import format_backtest_report, run_backtest
from caspar.ingest import StatementCommitSummary, ingest_paired_manual, ingest_path
from caspar.models import (
    USD,
    Account,
    AccountType,
    AssetsLiabilitiesConfig,
    CasparError,
    CasparUsageError,
    FxRate,
    FxRatesConfig,
    FxSource,
    LifeEvent,
    LifeEventsConfig,
    LifeEventType,
    LoggedInputFile,
    ManualStatementPaymentLink,
    MemoryRule,
    OverridesConfig,
    PdfSummaryAnchor,
    RulesConfig,
    RuleSource,
    RuleType,
    StatementPaymentLinkRecord,
    TransactionOverride,
    ValuationRecord,
    ValuationSource,
    VirtualAssetCategory,
    VirtualAssetEntry,
    VirtualLiabilityCategory,
    VirtualLiabilityEntry,
    WorkspaceConfig,
    utc_now,
)
from caspar.onboard import apply_onboard_job, export_onboard_job
from caspar.ops_log import append_operation_log
from caspar.parsers import inspect_csv_file
from caspar.pdf_text import inspect_pdf_file
from caspar.reconcile import compute_file_sha256, reconcile_credit_card_payments
from caspar.report import generate_report
from caspar.scan import format_scan_report, scan_statements
from caspar.storage import LedgerStore
from caspar.workspace import (
    init_workspace,
    load_workspace_config,
    resolve_data_dir,
    resolve_statements_dir,
    validate_workspace,
    write_yaml_atomic,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from caspar.redaction import RedactionAuditStats


@dataclass(frozen=True, slots=True)
class _CliContext:
    args: argparse.Namespace
    raw_argv: list[str]
    data_dir: Path
    statements_dir: Path
    config: WorkspaceConfig
    store: LedgerStore
    info: Callable[[str], None]


def _parse_decimal_arg(raw: str, label: str) -> Decimal:
    try:
        val = Decimal(raw.strip())
    except InvalidOperation as exc:
        raise CasparUsageError(f"Invalid decimal for {label}: {raw!r}") from exc
    if not val.is_finite():
        raise CasparUsageError(f"Non-finite decimal for {label}: {raw!r}")
    return val


def _parse_date_arg(raw: str, label: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise CasparUsageError(f"Invalid YYYY-MM-DD date for {label}: {raw!r}") from exc


def _parse_period_arg(raw: str) -> tuple[date, date]:
    if ".." not in raw:
        raise CasparUsageError(f"Invalid --period {raw!r}; expected YYYY-MM-DD..YYYY-MM-DD")
    start_s, end_s = raw.split("..", 1)
    start_d = _parse_date_arg(start_s, "--period start")
    end_d = _parse_date_arg(end_s, "--period end")
    if end_d < start_d:
        raise CasparUsageError(f"Invalid --period {raw!r}: end date precedes start date")
    return start_d, end_d


def _parse_member_arg(raw: str) -> Literal["shared"] | list[str]:
    cleaned = raw.strip()
    if cleaned == "shared":
        return "shared"
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if not parts:
        raise CasparUsageError("Member attribution cannot be empty")
    return parts


def _parse_ownership_arg(raw: str) -> dict[str, Decimal]:
    result: dict[str, Decimal] = {}
    for pair in raw.split(","):
        if "=" not in pair:
            raise CasparUsageError(
                f"Invalid ownership entry {pair!r}; expected member_id=weight (e.g. alex=0.5,jordan=0.5)"
            )
        mid, weight_s = pair.split("=", 1)
        result[mid.strip()] = _parse_decimal_arg(weight_s, f"ownership[{mid.strip()}]")
    return result


def _parse_bool_arg(raw: str) -> bool:
    low = raw.strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    raise CasparUsageError(f"Expected 'true' or 'false', got {raw!r}")


def _parse_positive_int_arg(raw: str) -> int:
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"must be an integer >= 1, got {raw!r}") from exc
    if val < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {val}")
    return val


def _opt_path(raw: object) -> Path | None:
    return Path(str(raw)) if raw is not None else None


def _add_paired_file_args(parser: argparse.ArgumentParser, *, pdf_required: bool = False) -> None:
    parser.add_argument("--csv", dest="csv_path", default=None, help="Transactions (or single) CSV file")
    parser.add_argument(
        "--positions-csv",
        dest="positions_csv_path",
        default=None,
        help="Brokerage positions/holdings CSV file",
    )
    parser.add_argument(
        "--activity-csv",
        dest="activity_csv_path",
        default=None,
        help="Optional brokerage activity/transactions CSV file",
    )
    parser.add_argument(
        "--pdf",
        dest="pdf_path",
        required=pdf_required,
        default=None,
        help="Authoritative digital statement PDF",
    )


def _add_virtual_entry_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    cmd_name: str,
    account_label: str,
    value_help: str,
    category_choices: list[str],
) -> None:
    p_virt = sub.add_parser(cmd_name, help=f"Manage entries in built-in virtual {account_label} account")
    v_sub = p_virt.add_subparsers(dest=f"{cmd_name}_cmd", required=True)
    p_set = v_sub.add_parser("set", help=f"Add or append a dated valuation for a virtual {account_label} entry")
    p_set.add_argument("entry_id", help=f"Virtual {cmd_name} entry slug")
    p_set.add_argument("--value", required=True, help=value_help)
    p_set.add_argument("--date", dest="as_of_date", required=True, help="YYYY-MM-DD valuation date")
    p_set.add_argument("--name", default=None, help=f"Human-readable {cmd_name} name (required for new entries)")
    p_set.add_argument("--category", default="other", choices=category_choices)
    p_set.add_argument("--currency", default=USD, help="ISO-4217 currency code")
    p_set.add_argument("--ownership", default=None, help="member_id=weight,... (required for new entries)")
    p_set.add_argument("--life-event", default=None, help="Optional linked life_event_id")
    p_set.add_argument("--notes", default=None, help="Optional valuation notes")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="caspar",
        description="Local-first household personal finance CLI (YAML config + SQLite ledger + offline AI jobs).",
    )
    parser.add_argument("--data-dir", default=None, help="Path to Caspar household data directory")
    parser.add_argument(
        "--statements-dir",
        default=None,
        help="Path to statements root directory (overrides CASPAR_STATEMENTS_DIR and config)",
    )
    parser.add_argument("--quiet", action="store_true", help="Suppress informational output")
    parser.add_argument("--verbose", action="store_true", help="Print verbose diagnostic output")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a new Caspar data workspace")
    p_init.add_argument("target_dir", help="Target directory to initialize")
    p_init.add_argument(
        "--statements-dir",
        dest="init_statements_dir",
        default=None,
        help="Custom statements root directory (defaults to <target_dir>/statements)",
    )
    p_init.add_argument("--force", action="store_true", help="Overwrite existing starter files")
    p_init.add_argument(
        "--set-default",
        action="store_true",
        help="Update ~/.config/caspar.yaml to point to this workspace",
    )

    # validate
    sub.add_parser("validate", help="Validate all YAML configs, statements_dir, ops_log.jsonl, and ledger integrity")

    # scan
    p_scan = sub.add_parser("scan", help="Read-only triage of statements_dir and committed source file integrity")
    p_scan.add_argument(
        "--source-dir",
        default=None,
        help="Optional top-level <source_dir> slug under statements_dir to scope the scan",
    )

    # backtest
    p_bt = sub.add_parser(
        "backtest",
        help="Read-only replay of committed statements against current code, config, and source files",
    )
    p_bt.add_argument("--all", action="store_true", dest="bt_all", help="Replay all committed statements")
    p_bt.add_argument("--institution", default=None, help="Filter by account institution display name")
    p_bt.add_argument("--source-dir", default=None, help="Filter by statement <source_dir> slug")
    p_bt.add_argument("--account", dest="account_id", default=None, help="Filter by account_id")
    p_bt.add_argument("--period", default=None, help="Filter by period YYYY-MM")
    p_bt.add_argument("--statement", dest="statement_id", default=None, help="Filter by statement_id")

    # inspect-csv
    p_insp = sub.add_parser("inspect-csv", help="Read-only inspection of a CSV file's framing, headers, and sections")
    p_insp.add_argument("csv_path", help="Path to CSV file to inspect")

    # inspect-pdf
    p_insp_pdf = sub.add_parser(
        "inspect-pdf",
        help="Read-only local inspection of a digital PDF's allowlist-filtered summary text and grounding index",
    )
    p_insp_pdf.add_argument("pdf_path", help="Path to PDF file to inspect")
    p_insp_pdf.add_argument(
        "--summary-pages",
        type=_parse_positive_int_arg,
        default=2,
        help="Number of leading PDF pages to inspect through the financial-summary allowlist (default: 2)",
    )

    # onboard
    p_onb = sub.add_parser(
        "onboard",
        help="2-step AI-assisted orthogonal onboarding for a new account and/or CSV profile(s)",
    )
    onb_sub = p_onb.add_subparsers(dest="onboard_cmd", required=True)

    p_onb_start = onb_sub.add_parser(
        "start",
        help="Step 1: Export a redacted CSV sample + PDF summary text onboarding job",
    )
    p_onb_start.add_argument("--account", default=None, help="Existing account_id to attach new CSV profile(s) to")
    p_onb_start.add_argument("--account-id", default=None, help="New account slug (creates entry in accounts.yaml)")
    p_onb_start.add_argument("--name", default=None, help="New account display name")
    p_onb_start.add_argument("--institution", default=None, help="New account institution name")
    p_onb_start.add_argument(
        "--source-dir",
        default=None,
        help="New account subdirectory slug inside statements_dir (defaults to sample file's directory)",
    )
    p_onb_start.add_argument(
        "--type",
        dest="account_type",
        default=None,
        choices=[t.value for t in AccountType],
        help="New account type",
    )
    p_onb_start.add_argument("--currency", default=USD, help="New account ISO-4217 currency (default USD)")
    p_onb_start.add_argument(
        "--ownership",
        default=None,
        help="New account ownership weights: member_id=weight,... (must sum to 1.0)",
    )
    p_onb_start.add_argument(
        "--default-member",
        default="shared",
        help="New account default member attribution ('shared' or a configured member_id)",
    )
    p_onb_start.add_argument(
        "--identifier",
        dest="identifiers",
        action="append",
        default=None,
        help="Optional account identifier / last-4 digits (repeatable; redacted before AI export)",
    )
    _add_paired_file_args(p_onb_start, pdf_required=True)
    p_onb_start.add_argument(
        "--format",
        dest="bundle_format",
        choices=["md", "zip"],
        default="md",
        help="Bundle format (default: md)",
    )
    p_onb_start.add_argument(
        "--summary-pages",
        type=_parse_positive_int_arg,
        default=2,
        help="Number of leading PDF pages to extract summary text from (default: 2)",
    )
    p_onb_start.add_argument("--output", default=None, help="Explicit output path")

    p_onb_fin = onb_sub.add_parser(
        "finish",
        help="Step 2: Prove CSV+PDF reconciliation & verbatim grounding, then save config YAML only",
    )
    p_onb_fin.add_argument("result_path", help="Path to AI result.json, .zip, or fenced-JSON .md/.txt")
    _add_paired_file_args(p_onb_fin, pdf_required=True)
    p_onb_fin.add_argument("--dry-run", action="store_true", help="Verify reconciliation without writing YAML config")
    p_onb_fin.add_argument("--force", action="store_true", help="Allow overwriting existing profile/account config")

    # ingest
    p_ing = sub.add_parser("ingest", help="Deterministically ingest CSV or zero-AI paired CSV+PDF statements")
    p_ing.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Optional file or folder inside statements_dir (defaults to entire statements_dir)",
    )
    p_ing.add_argument(
        "--source-dir",
        default=None,
        help="Optional top-level <source_dir> slug under statements_dir to scope directory ingest",
    )
    p_ing.add_argument("--profile", default=None, help="Explicit CSV profile ID")
    p_ing.add_argument(
        "--account",
        dest="account_id",
        default=None,
        help="Target account_id for multi-account CSVs or PDF-only manual ingest",
    )
    _add_paired_file_args(p_ing)
    p_ing.add_argument("--positions-profile", default=None, help="Explicit holdings CSV profile ID")
    p_ing.add_argument("--activity-profile", default=None, help="Explicit activity CSV profile ID")
    p_ing.add_argument("--period", default=None, help="Statement period YYYY-MM-DD..YYYY-MM-DD (paired fast path)")
    p_ing.add_argument(
        "--as-of",
        dest="as_of_date",
        default=None,
        help="Snapshot date YYYY-MM-DD (standalone or paired Positions CSV)",
    )
    p_ing.add_argument("--opening", default=None, help="Authoritative opening balance from PDF")
    p_ing.add_argument("--closing", default=None, help="Authoritative closing balance / total value from PDF")
    p_ing.add_argument("--total-credits", default=None, help="Optional PDF total credits/payments anchor")
    p_ing.add_argument("--total-debits", default=None, help="Optional PDF total debits/charges anchor")
    p_ing.add_argument("--currency", default=USD, help="Statement ISO-4217 currency (default USD)")
    p_ing.add_argument(
        "--accept-mismatch",
        action="store_true",
        help="Commit mismatched statement with reconciliation_status=manual",
    )
    p_ing.add_argument("--dry-run", action="store_true", help="Validate and reconcile without writing")

    # export-ai
    p_exp = sub.add_parser("export-ai", help="Export a PII-redacted offline AI job bundle")
    p_exp.add_argument(
        "job_type",
        choices=["extract", "categorize", "reconcile", "review"],
        help="Type of offline AI job to export",
    )
    p_exp.add_argument(
        "--source-dir",
        default=None,
        help="Optional top-level <source_dir> slug under statements_dir to scope extract auto-discovery",
    )
    p_exp.add_argument("--month", default=None, help="Target YYYY-MM month")
    p_exp.add_argument(
        "--format",
        dest="bundle_format",
        choices=["zip", "md"],
        default=None,
        help="Bundle format (zip or single-file md; defaults to md for extract, zip for others)",
    )
    p_exp.add_argument("--output", default=None, help="Explicit output path")
    _add_paired_file_args(p_exp)
    p_exp.add_argument(
        "--account",
        dest="account_ids",
        action="append",
        default=None,
        help="Target account_id for consolidated multi-account PDF or PDF-only extract (repeatable)",
    )
    p_exp.add_argument("--profile", default=None, help="Explicit CSV profile ID for extract")
    p_exp.add_argument("--positions-profile", default=None, help="Explicit holdings CSV profile ID for extract")
    p_exp.add_argument("--activity-profile", default=None, help="Explicit activity CSV profile ID for extract")
    p_exp.add_argument(
        "--summary-pages",
        type=_parse_positive_int_arg,
        default=2,
        help="Number of leading PDF pages to extract summary text from (default: 2)",
    )
    p_exp.add_argument(
        "--statement",
        dest="statement_id",
        default=None,
        help="Committed statement_id for reconcile job",
    )

    # import-ai
    p_imp = sub.add_parser("import-ai", help="Validate, de-tokenize, and import an AI job result")
    p_imp.add_argument("result_path", help="Path to result.json, .zip, or fenced-JSON .md/.txt")
    p_imp.add_argument(
        "--accept-mismatch",
        action="store_true",
        help="Commit mismatched extract/reconcile statement as manual",
    )
    p_imp.add_argument("--dry-run", action="store_true", help="Validate without mutating ledger")

    # report
    p_rep = sub.add_parser("report", help="Generate single-file Markdown report and terminal summary")
    p_rep.add_argument("--month", default=None, help="Target YYYY-MM month (defaults to latest)")
    p_rep.add_argument(
        "--member",
        default="everyone",
        help="Member scope: everyone, shared, or a configured member_id",
    )
    p_rep.add_argument(
        "--include-one-offs",
        action="store_true",
        help="Include life-event and one-off transactions in operating cash flow",
    )
    p_rep.add_argument("--output", default=None, help="Explicit Markdown report output path")

    # export-csv
    p_csv = sub.add_parser("export-csv", help="Dump SQLite ledger tables to RFC 4180 CSV files")
    p_csv.add_argument("out_dir", help="Destination directory for exported CSV files")

    # override
    p_ov = sub.add_parser("override", help="Manage authoritative per-transaction human overrides")
    ov_sub = p_ov.add_subparsers(dest="override_cmd", required=True)
    p_ov_set = ov_sub.add_parser("set", help="Set or update a transaction override in config/overrides.yaml")
    p_ov_set.add_argument("txn_id", help="Transaction ID to override")
    p_ov_set.add_argument("--category", default=None, help="Override category_id")
    p_ov_set.add_argument("--member", default=None, help="'shared' or comma-separated member_ids")
    p_ov_set.add_argument("--one-off", default=None, help="'true' or 'false'")
    p_ov_set.add_argument("--life-event", default=None, help="Linked life event_id")
    p_ov_set.add_argument("--notes", default=None, help="Optional override notes")

    # payment-link
    p_pl = sub.add_parser(
        "payment-link",
        help="Inspect or manually link payment transaction(s) to a credit card statement balance",
    )
    pl_sub = p_pl.add_subparsers(dest="payment_link_cmd", required=True)
    p_pl_set = pl_sub.add_parser(
        "set",
        help="Manually link one or more payment transactions to a credit card statement (overrides auto-match)",
    )
    p_pl_set.add_argument("statement_id", help="Credit card statement_id to settle")
    p_pl_set.add_argument(
        "--txn",
        dest="txn_ids",
        action="append",
        required=True,
        help="Payment txn_id (repeat --txn for multiple prepayments)",
    )
    p_pl_set.add_argument("--notes", default=None, help="Optional settlement note (e.g. post-close refund)")
    p_pl_rm = pl_sub.add_parser(
        "remove",
        help="Remove a manual payment link from config/overrides.yaml and re-run automatic matching",
    )
    p_pl_rm.add_argument("statement_id", help="Credit card statement_id to unlink")
    pl_sub.add_parser("list", help="List credit card statements and their linked payment status")

    # rule
    p_rule = sub.add_parser("rule", help="Manage deterministic Household Memory rules")
    r_sub = p_rule.add_subparsers(dest="rule_cmd", required=True)
    p_r_add = r_sub.add_parser("add", help="Add a deterministic rule to config/rules.yaml")
    p_r_add.add_argument("--type", dest="rule_type", required=True, choices=[t.value for t in RuleType])
    p_r_add.add_argument("--pattern", required=True, help="Match pattern or key")
    p_r_add.add_argument("--category", default=None, help="Target category_id")
    p_r_add.add_argument("--member", default=None, help="'shared' or comma-separated member_ids")
    p_r_add.add_argument("--notes", default=None, help="Optional rule notes")
    p_r_tog = r_sub.add_parser("toggle", help="Activate or pause a rule")
    p_r_tog.add_argument("rule_id", help="Rule ID to toggle")
    p_r_tog.add_argument("--active", required=True, help="'true' or 'false'")
    r_sub.add_parser("list", help="List configured rules")

    # asset & liability (virtual accounts)
    _add_virtual_entry_parser(
        sub, "asset", "Assets", "Non-negative valuation in native currency", [c.value for c in VirtualAssetCategory]
    )
    _add_virtual_entry_parser(
        sub,
        "liability",
        "Liabilities",
        "Non-positive liability value (<= 0)",
        [c.value for c in VirtualLiabilityCategory],
    )

    # life-event
    p_le = sub.add_parser("life-event", help="Manage one-off life events")
    le_sub = p_le.add_subparsers(dest="le_cmd", required=True)
    p_le_add = le_sub.add_parser("add", help="Add a life event to config/life_events.yaml")
    p_le_add.add_argument("--id", dest="event_id", default=None, help="Optional event slug")
    p_le_add.add_argument("--title", required=True, help="Life event title")
    p_le_add.add_argument("--date", dest="event_date", required=True, help="YYYY-MM-DD event date")
    p_le_add.add_argument("--type", dest="event_type", required=True, choices=[t.value for t in LifeEventType])
    p_le_add.add_argument("--txn", dest="linked_txns", action="append", default=None)
    p_le_add.add_argument("--virtual-entry", dest="virtual_entries", action="append", default=None)
    p_le_add.add_argument("--account", dest="account_ids", action="append", default=None)
    p_le_add.add_argument("--notes", default=None)

    # fx
    p_fx = sub.add_parser("fx", help="Manage cached FX rates")
    fx_sub = p_fx.add_subparsers(dest="fx_cmd", required=True)
    p_fx_set = fx_sub.add_parser("set", help="Set a cached FX rate in config/fx_rates.yaml")
    p_fx_set.add_argument("--from", dest="from_currency", required=True)
    p_fx_set.add_argument("--to", dest="to_currency", default=USD)
    p_fx_set.add_argument("--date", dest="rate_date", required=True)
    p_fx_set.add_argument("--rate", required=True)

    return parser


def _config_input(data_dir: Path, rel_path: str) -> LoggedInputFile:
    return LoggedInputFile(
        role="config",
        path=rel_path,
        sha256=compute_file_sha256((data_dir / rel_path).read_bytes()),
    )


def _save_and_validate_config(
    ctx: _CliContext,
    rel_path: str,
    updated_model: BaseModel,
    rollback_model: BaseModel,
    error_prefix: str,
) -> None:
    """Atomically save a config YAML, validate the full workspace, and roll back on any failure."""
    dest = ctx.data_dir / rel_path
    write_yaml_atomic(dest, updated_model)
    issues = validate_workspace(ctx.data_dir, cli_statements_dir=ctx.args.statements_dir)
    if issues:
        write_yaml_atomic(dest, rollback_model)
        raise CasparError(f"{error_prefix}:\n" + "\n".join(issues))


def _refresh_cc_payment_links(
    ctx: _CliContext,
    updated_overrides: OverridesConfig,
) -> tuple[WorkspaceConfig, list[StatementPaymentLinkRecord]]:
    """Recompute and atomically persist credit-card statement payment links after override edits."""
    refreshed_cfg = ctx.config.model_copy(update={"overrides": updated_overrides})
    cc_links, cc_transfer_txns = reconcile_credit_card_payments(
        ctx.store.get_statements(),
        ctx.store.get_transactions(),
        refreshed_cfg,
        utc_now(),
    )
    with ctx.store.transaction() as conn:
        ctx.store.persist_transfer_and_payment_links(conn, cc_links, cc_transfer_txns)
    return refreshed_cfg, cc_links


def _print_commit_summary(
    item: StatementCommitSummary,
    info_fn: Callable[[str], None],
    *,
    prefix: str,
) -> None:
    info_fn(
        f"{prefix} {item.account_id} ({item.source_file}) -> {item.statement_id} "
        f"[{item.reconciliation_status.value}, delta={item.reconciliation_delta}]: "
        f"+{item.transactions_added} txns ({item.transactions_deduped} deduped), "
        f"+{item.holdings_added} holdings, {item.transfers_paired} transfer pair(s), "
        f"{item.rule_classified} rule-classified, {item.uncategorized} uncategorized"
    )
    for warn in item.warnings:
        info_fn(f"  Warning: {warn}")


def _emit_redaction_audit(stats: RedactionAuditStats, info_fn: Callable[[str], None]) -> int:
    """Print local-only Pass 1/Pass 2 redaction summary and return exit 3 on Pass 2 fallback hits."""
    info_fn(
        f"  Redaction audit (local-only): Pass 1 = {stats.pass1_hits} hit(s), "
        f"Pass 2 = {stats.pass2_total_hits} hit(s) "
        f"(NUM={stats.pass2_num_hits}, EMAIL={stats.pass2_email_hits}, "
        f"PHONE={stats.pass2_phone_hits}, ADDR={stats.pass2_addr_hits})"
    )
    if stats.pass2_total_hits > 0:
        print(
            f"Warning [REDACTION_PASS2_HIT]: Pass 2 fallback redacted {stats.pass2_total_hits} unrecognized "
            f"pattern(s) (NUM={stats.pass2_num_hits}, EMAIL={stats.pass2_email_hits}, "
            f"PHONE={stats.pass2_phone_hits}, ADDR={stats.pass2_addr_hits}). "
            "Review the outbox bundle locally and consider registering missing `account_identifiers` in "
            "config/accounts.yaml or personal blocklist entries in config/privacy.yaml before handing to agy.",
            file=sys.stderr,
        )
        return 3
    return 0


def _cmd_init(args: argparse.Namespace, raw_argv: list[str], info_fn: Callable[[str], None]) -> int:
    init_target = Path(str(args.target_dir)).expanduser().resolve()
    init_stmt_raw: str | None = (
        str(args.init_statements_dir)
        if args.init_statements_dir is not None
        else (str(args.statements_dir) if args.statements_dir is not None else None)
    )
    created, skipped, wrote_cfg = init_workspace(
        init_target,
        statements_dir=init_stmt_raw,
        force=bool(args.force),
        set_default=bool(args.set_default),
    )
    append_operation_log(
        init_target,
        command="init",
        argv=raw_argv,
        inputs=(
            [_config_input(init_target, "config/household.yaml")]
            if (init_target / "config" / "household.yaml").is_file()
            else ()
        ),
        summary=f"Initialized Caspar workspace at {init_target}",
    )
    info_fn(f"Initialized Caspar workspace at {init_target}")
    info_fn(f"  Created: {len(created)} file(s), Skipped: {len(skipped)} file(s)")
    if wrote_cfg:
        info_fn("  Updated user config pointer (~/.config/caspar.yaml)")
    return 0


def _cmd_backtest(ctx: _CliContext) -> int:
    args = ctx.args
    has_bt_filter = bool(args.bt_all) or any(
        v is not None for v in (args.institution, args.source_dir, args.account_id, args.period, args.statement_id)
    )
    if not has_bt_filter:
        raise CasparUsageError(
            "backtest requires --all or at least one filter "
            "(--institution, --source-dir, --account, --period, --statement)."
        )
    bt_rep = run_backtest(
        ctx.data_dir,
        ctx.statements_dir,
        ctx.config,
        ctx.store,
        institution=args.institution,
        source_dir=args.source_dir,
        account_id=args.account_id,
        period=args.period,
        statement_id=args.statement_id,
    )
    ctx.info(format_backtest_report(bt_rep))
    return 0 if (bt_rep.failed_count == 0 and not bt_rep.cross_statement_diffs) else 1


def _cmd_onboard(ctx: _CliContext) -> int:
    args = ctx.args
    onb_cmd = str(args.onboard_cmd)
    if args.csv_path is not None and args.positions_csv_path is not None:
        raise CasparUsageError("Pass either --csv OR --positions-csv (not both).")
    if args.activity_csv_path is not None and args.positions_csv_path is None:
        raise CasparUsageError("--activity-csv requires --positions-csv.")
    if args.csv_path is None and args.positions_csv_path is None:
        raise CasparUsageError("onboard requires --csv <path> or --positions-csv <path> alongside --pdf <path>.")

    csv_p = _opt_path(args.csv_path)
    pos_p = _opt_path(args.positions_csv_path)
    act_p = _opt_path(args.activity_csv_path)
    pdf_p = Path(str(args.pdf_path))

    if onb_cmd == "start":
        new_account: Account | None = None
        existing_acct_id: str | None = str(args.account) if args.account is not None else None
        new_acct_flags_used = any(
            v is not None
            for v in (
                args.account_id,
                args.name,
                args.institution,
                args.source_dir,
                args.account_type,
                args.ownership,
            )
        )
        if existing_acct_id is not None and new_acct_flags_used:
            raise CasparUsageError(
                "Cannot combine --account with new-account flags "
                "(--account-id, --name, --institution, --source-dir, --type, --ownership)."
            )
        if existing_acct_id is None:
            missing = [
                flag
                for flag, val in (
                    ("--account-id", args.account_id),
                    ("--name", args.name),
                    ("--institution", args.institution),
                    ("--type", args.account_type),
                    ("--ownership", args.ownership),
                )
                if val is None
            ]
            if missing:
                raise CasparUsageError(
                    "New-account onboarding requires: "
                    + ", ".join(missing)
                    + " (or pass --account <existing_account_id>)."
                )
            try:
                new_account = Account(
                    account_id=str(args.account_id),
                    name=str(args.name),
                    institution=str(args.institution),
                    source_dir=str(args.source_dir) if args.source_dir is not None else None,
                    type=AccountType(str(args.account_type)),
                    currency=str(args.currency).upper(),
                    ownership=_parse_ownership_arg(str(args.ownership)),
                    default_member_attribution=str(args.default_member),
                    account_identifiers=list(args.identifiers or []),
                )
            except PydanticValidationError as exc:
                raise CasparUsageError(f"Invalid new-account flags:\n{exc}") from exc

        fmt_onb: Literal["zip", "md"] = "md" if args.bundle_format == "md" else "zip"
        info = export_onboard_job(
            ctx.data_dir,
            ctx.statements_dir,
            ctx.config,
            pdf_path=pdf_p,
            existing_account_id=existing_acct_id,
            new_account=new_account,
            csv_path=csv_p,
            positions_csv_path=pos_p,
            activity_csv_path=act_p,
            bundle_format=fmt_onb,
            summary_pages=int(args.summary_pages),
            output_path=_opt_path(args.output),
        )
        ctx.info(f"Exported onboarding AI job {info.job_id} ({info.job_type.value}): {info.output_path}")
        ctx.info("  PII redaction enabled (zero raw PDFs attached); single-use local map saved.")
        exit_code = _emit_redaction_audit(info.redaction_stats, ctx.info)
        ctx.info(
            "  Next: paste the bundle into your AI chat, save its JSON response, then run:\n"
            "    caspar onboard finish <result.json> --csv <same-csv> --pdf <same-pdf>"
        )
        return exit_code

    fin = apply_onboard_job(
        Path(str(args.result_path)),
        ctx.data_dir,
        ctx.statements_dir,
        ctx.config,
        pdf_path=pdf_p,
        csv_path=csv_p,
        positions_csv_path=pos_p,
        activity_csv_path=act_p,
        dry_run=bool(args.dry_run),
        force=bool(args.force),
    )
    if not args.dry_run:
        append_operation_log(
            ctx.data_dir,
            command="onboard finish",
            argv=ctx.raw_argv,
            inputs=fin.logged_inputs,
            job_id=fin.job_id,
            applied_result_file=fin.applied_result_file,
            summary=f"Onboarded {fin.account_id}: {fin.reconciliation_summary}",
        )
    prefix = "[DRY RUN] " if args.dry_run else ""
    ctx.info(f"{prefix}Onboarding verified ({fin.job_id}) for account {fin.account_id}:")
    ctx.info(f"  Proof: {fin.reconciliation_summary}")
    if fin.created_account:
        ctx.info(f"  Account config: created {fin.account_id} in config/accounts.yaml")
    for pth in fin.saved_profiles:
        ctx.info(f"  Saved CSV profile: {pth}")
    for warn in fin.warnings:
        ctx.info(f"  Warning: {warn}")
    ctx.info(
        "  Orthogonal guarantee: ledger/caspar.db was NOT written and source files were NOT moved. "
        "Ingest the statement normally via `caspar export-ai extract` -> `caspar import-ai` "
        "(or `caspar ingest --pdf ...`)."
    )
    return 0


def _cmd_ingest(ctx: _CliContext) -> int:
    args = ctx.args
    if args.pdf_path is not None:
        if args.source_dir is not None:
            raise CasparUsageError("Cannot combine --pdf manual paired ingest with --source-dir.")
        if args.csv_path is not None and args.positions_csv_path is not None:
            raise CasparUsageError("Pass either --csv OR --positions-csv alongside --pdf (not both).")
        if args.csv_path is None and args.positions_csv_path is None and args.account_id is None:
            raise CasparUsageError(
                "Manual paired ingest requires --csv, --positions-csv, or --account alongside --pdf."
            )
        if args.closing is None:
            raise CasparUsageError("Manual paired ingest requires --closing <amount> from the PDF.")
        if args.period is not None:
            p_start, p_end = _parse_period_arg(str(args.period))
        elif args.as_of_date is not None:
            as_of = _parse_date_arg(str(args.as_of_date), "--as-of")
            p_start, p_end = as_of, as_of
        else:
            raise CasparUsageError(
                "Manual paired ingest requires --period YYYY-MM-DD..YYYY-MM-DD or --as-of YYYY-MM-DD."
            )

        anchor = PdfSummaryAnchor(
            period_start=p_start,
            period_end=p_end,
            currency=str(args.currency).upper(),
            opening_balance=_parse_decimal_arg(str(args.opening), "--opening") if args.opening is not None else None,
            closing_balance=_parse_decimal_arg(str(args.closing), "--closing"),
            total_credits=(
                _parse_decimal_arg(str(args.total_credits), "--total-credits")
                if args.total_credits is not None
                else None
            ),
            total_debits=(
                _parse_decimal_arg(str(args.total_debits), "--total-debits") if args.total_debits is not None else None
            ),
        )
        item = ingest_paired_manual(
            pdf_path=Path(str(args.pdf_path)),
            summary=anchor,
            statements_dir=ctx.statements_dir,
            config=ctx.config,
            store=ctx.store,
            account_id=args.account_id,
            csv_path=_opt_path(args.csv_path),
            positions_csv_path=_opt_path(args.positions_csv_path),
            activity_csv_path=_opt_path(args.activity_csv_path),
            explicit_profile_id=args.profile,
            explicit_positions_profile_id=args.positions_profile,
            explicit_activity_profile_id=args.activity_profile,
            accept_mismatch=bool(args.accept_mismatch),
            dry_run=bool(args.dry_run),
        )
        if not args.dry_run:
            append_operation_log(
                ctx.data_dir,
                command="ingest",
                argv=ctx.raw_argv,
                inputs=item.logged_inputs,
                statement_ids=[item.statement_id],
                summary=f"Ingested paired statement {item.statement_id} ({item.account_id})",
            )
        _print_commit_summary(item, ctx.info, prefix="Ingested paired statement")
        return 0

    if args.path is not None and args.source_dir is not None:
        raise CasparUsageError("Pass either positional <path> or --source-dir, not both.")
    standalone_as_of = _parse_date_arg(str(args.as_of_date), "--as-of") if args.as_of_date is not None else None
    summary = ingest_path(
        _opt_path(args.path),
        ctx.statements_dir,
        ctx.config,
        ctx.store,
        source_dir=args.source_dir,
        explicit_profile_id=args.profile,
        explicit_account_id=args.account_id,
        as_of_date=standalone_as_of,
        accept_mismatch=bool(args.accept_mismatch),
        dry_run=bool(args.dry_run),
    )
    if not args.dry_run and summary.committed:
        deduped_inputs: dict[tuple[str, str, str], LoggedInputFile] = {}
        for committed_item in summary.committed:
            for inp in committed_item.logged_inputs:
                deduped_inputs.setdefault((inp.role, inp.path, inp.sha256), inp)
        append_operation_log(
            ctx.data_dir,
            command="ingest",
            argv=ctx.raw_argv,
            inputs=list(deduped_inputs.values()),
            statement_ids=[c.statement_id for c in summary.committed],
            summary=f"Ingested {len(summary.committed)} statement(s)",
        )
    for item in summary.committed:
        _print_commit_summary(item, ctx.info, prefix="Ingested")
    for pair in summary.pending_pairs:
        parts = [
            p.name
            for p in (pair.pdf_path, pair.csv_path, pair.positions_csv_path, pair.activity_csv_path)
            if p is not None
        ]
        ctx.info(
            f"Paired CSV+PDF detected ({', '.join(parts)}) — "
            "run `caspar export-ai extract` (or `caspar ingest --pdf ... --closing ...` for zero-AI fast path)."
        )
    for pdf in summary.pending_pdfs:
        ctx.info(
            f"Unpaired PDF detected: {pdf.name} — supply a matching CSV in the same folder under "
            f"{ctx.statements_dir} or pass explicit --pdf + --account/--csv flags to `caspar export-ai extract`."
        )
    if not summary.committed and not summary.pending_pairs and not summary.pending_pdfs:
        ctx.info("No statements found to ingest.")
    return 0


def _cmd_export_ai(ctx: _CliContext) -> int:
    args = ctx.args
    job_kind = str(args.job_type)
    default_fmt: Literal["zip", "md"] = "md" if job_kind == "extract" else "zip"
    fmt: Literal["zip", "md"] = (
        "md" if args.bundle_format == "md" else ("zip" if args.bundle_format == "zip" else default_fmt)
    )
    out_p = _opt_path(args.output)
    if job_kind == "extract":
        explicit_pairs: list[ExplicitExtractPair] | None = None
        acct_ids_list: tuple[str, ...] = tuple(str(a) for a in (args.account_ids or ()))
        if (
            args.pdf_path is not None
            or args.csv_path is not None
            or args.positions_csv_path is not None
            or args.activity_csv_path is not None
            or acct_ids_list
        ):
            if args.pdf_path is None:
                raise CasparUsageError("Explicit extract requires --pdf alongside --csv/--positions-csv/--account.")
            if args.csv_path is not None and args.positions_csv_path is not None:
                raise CasparUsageError("Pass either --csv OR --positions-csv (not both).")
            if args.csv_path is None and args.positions_csv_path is None and not acct_ids_list:
                raise CasparUsageError("Explicit extract requires --csv, --positions-csv, or --account with --pdf.")
            explicit_pairs = [
                ExplicitExtractPair(
                    pdf_path=Path(str(args.pdf_path)),
                    csv_path=_opt_path(args.csv_path),
                    positions_csv_path=_opt_path(args.positions_csv_path),
                    activity_csv_path=_opt_path(args.activity_csv_path),
                    csv_profile_id=args.profile,
                    positions_profile_id=args.positions_profile,
                    activity_profile_id=args.activity_profile,
                    account_ids=acct_ids_list,
                )
            ]
        info = export_extract_job(
            ctx.data_dir,
            ctx.statements_dir,
            ctx.config,
            ctx.store,
            source_dir=args.source_dir,
            explicit_pairs=explicit_pairs,
            bundle_format=fmt,
            summary_pages=int(args.summary_pages),
            output_path=out_p,
        )
    elif job_kind == "categorize":
        info = export_categorize_job(
            ctx.data_dir, ctx.config, ctx.store, month=args.month, bundle_format=fmt, output_path=out_p
        )
    elif job_kind == "reconcile":
        if not args.statement_id:
            raise CasparUsageError("export-ai reconcile requires --statement <statement_id>")
        info = export_reconcile_job(
            ctx.data_dir,
            ctx.statements_dir,
            ctx.config,
            ctx.store,
            statement_id=str(args.statement_id),
            bundle_format=fmt,
            output_path=out_p,
        )
    else:
        info = export_review_job(
            ctx.data_dir, ctx.config, ctx.store, month=args.month, bundle_format=fmt, output_path=out_p
        )

    if info.output_path is None:
        ctx.info(f"No items require {job_kind}; nothing exported.")
        return 0
    ctx.info(f"Exported AI job {info.job_id} ({info.job_type.value}): {info.output_path}")
    ctx.info(f"  Items: {info.item_count} (PII redaction enabled; zero raw PDFs attached; single-use local map saved)")
    return _emit_redaction_audit(info.redaction_stats, ctx.info)


def _cmd_import_ai(ctx: _CliContext) -> int:
    args = ctx.args
    imp_summary = import_ai_job(
        Path(str(args.result_path)),
        ctx.data_dir,
        ctx.statements_dir,
        ctx.config,
        ctx.store,
        accept_mismatch=bool(args.accept_mismatch),
        dry_run=bool(args.dry_run),
    )
    if not args.dry_run:
        append_operation_log(
            ctx.data_dir,
            command="import-ai",
            argv=ctx.raw_argv,
            inputs=imp_summary.logged_inputs,
            statement_ids=imp_summary.statement_ids,
            job_id=imp_summary.job_id,
            applied_result_file=imp_summary.applied_result_file,
            summary=f"Imported {imp_summary.job_type.value} ({imp_summary.job_id})",
        )
    ctx.info(f"Imported AI job {imp_summary.job_id} ({imp_summary.job_type.value}):")
    for line in imp_summary.details:
        ctx.info(f"  {line}")
    if imp_summary.proposed_rules_text:
        ctx.info("  Proposed rules (review and run if desired; never auto-activated):")
        for rline in imp_summary.proposed_rules_text:
            ctx.info(f"    {rline}")
    return 0


def _cmd_override(ctx: _CliContext) -> int:
    args = ctx.args
    txn_id = str(args.txn_id)
    existing = {o.txn_id: o for o in ctx.config.overrides.overrides}
    prev = existing.get(txn_id)
    existing[txn_id] = TransactionOverride(
        txn_id=txn_id,
        override_category_id=(
            str(args.category) if args.category is not None else (prev.override_category_id if prev else None)
        ),
        override_member_ids=(
            _parse_member_arg(str(args.member))
            if args.member is not None
            else (prev.override_member_ids if prev else None)
        ),
        is_one_off_exception=(
            _parse_bool_arg(str(args.one_off))
            if args.one_off is not None
            else (prev.is_one_off_exception if prev else False)
        ),
        override_life_event_id=(
            str(args.life_event) if args.life_event is not None else (prev.override_life_event_id if prev else None)
        ),
        notes=str(args.notes) if args.notes is not None else (prev.notes if prev else None),
        updated_at=utc_now(),
    )
    updated_cfg = OverridesConfig(
        overrides=[existing[k] for k in sorted(existing)],
        statement_payment_links=list(ctx.config.overrides.statement_payment_links),
    )
    txns_by_id = {t.txn_id: t for t in ctx.store.get_transactions()}
    if txn_id not in txns_by_id:
        raise CasparError(f"Transaction {txn_id!r} not found in ledger/caspar.db")
    _save_and_validate_config(
        ctx, "config/overrides.yaml", updated_cfg, ctx.config.overrides, "Override validation failed"
    )
    append_operation_log(
        ctx.data_dir,
        command="override set",
        argv=ctx.raw_argv,
        inputs=[_config_input(ctx.data_dir, "config/overrides.yaml")],
        summary=f"Set override for {txn_id}",
    )
    ctx.info(f"Saved override for {txn_id} in config/overrides.yaml")
    return 0


def _cmd_payment_link(ctx: _CliContext) -> int:
    args = ctx.args
    pl_cmd = str(args.payment_link_cmd)
    if pl_cmd == "list":
        rows = compute_credit_card_payments(
            None,
            "everyone",
            ctx.config,
            ctx.store.get_statements(),
            ctx.store.get_transactions(),
            ctx.store.get_statement_payment_links(),
        )
        if not rows:
            ctx.info("No credit card statements found in ledger.")
            return 0
        for row in rows:
            src_s = row.link_source.value if row.link_source is not None else "none"
            txns_s = ",".join(row.linked_txn_ids) if row.linked_txn_ids else "-"
            note_s = f" ({row.notes})" if row.notes else ""
            ctx.info(
                f"{row.statement_id} | {row.account_name} | closed={row.period_end} | "
                f"due={row.statement_balance:.2f} | paid={row.linked_paid_amount:.2f} | "
                f"delta={row.delta:+.2f} {row.currency} | {row.status.value} [{src_s}] | "
                f"txns={txns_s}{note_s}"
            )
        return 0

    stmt_id = str(args.statement_id)
    if pl_cmd == "set":
        txn_id_list = [str(t) for t in args.txn_ids]
        existing_links = {lnk.statement_id: lnk for lnk in ctx.config.overrides.statement_payment_links}
        try:
            existing_links[stmt_id] = ManualStatementPaymentLink(
                statement_id=stmt_id,
                txn_ids=txn_id_list,
                notes=str(args.notes) if args.notes is not None else None,
                updated_at=utc_now(),
            )
        except PydanticValidationError as exc:
            raise CasparUsageError(f"Invalid payment-link arguments:\n{exc}") from exc
        updated_ov_cfg = OverridesConfig(
            overrides=list(ctx.config.overrides.overrides),
            statement_payment_links=[existing_links[k] for k in sorted(existing_links)],
        )
        _save_and_validate_config(
            ctx, "config/overrides.yaml", updated_ov_cfg, ctx.config.overrides, "Payment link validation failed"
        )
        refreshed_cfg, cc_links = _refresh_cc_payment_links(ctx, updated_ov_cfg)
        append_operation_log(
            ctx.data_dir,
            command="payment-link set",
            argv=ctx.raw_argv,
            inputs=[_config_input(ctx.data_dir, "config/overrides.yaml")],
            statement_ids=[stmt_id],
            summary=f"Linked {len(txn_id_list)} payment txn(s) to {stmt_id}",
        )
        rows = compute_credit_card_payments(
            None, "everyone", refreshed_cfg, ctx.store.get_statements(), ctx.store.get_transactions(), cc_links
        )
        matched_row = next((r for r in rows if r.statement_id == stmt_id), None)
        if matched_row is not None:
            ctx.info(
                f"Linked {len(txn_id_list)} payment txn(s) to {stmt_id}: "
                f"due={matched_row.statement_balance:.2f}, paid={matched_row.linked_paid_amount:.2f}, "
                f"delta={matched_row.delta:+.2f} {matched_row.currency} ({matched_row.status.value})"
            )
        else:
            ctx.info(f"Saved manual payment link for {stmt_id} in config/overrides.yaml")
        return 0

    remaining_links = [lnk for lnk in ctx.config.overrides.statement_payment_links if lnk.statement_id != stmt_id]
    if len(remaining_links) == len(ctx.config.overrides.statement_payment_links):
        raise CasparError(f"No manual payment link found for statement {stmt_id!r} in config/overrides.yaml")
    updated_ov_cfg = OverridesConfig(
        overrides=list(ctx.config.overrides.overrides),
        statement_payment_links=remaining_links,
    )
    write_yaml_atomic(ctx.data_dir / "config" / "overrides.yaml", updated_ov_cfg)
    _refresh_cc_payment_links(ctx, updated_ov_cfg)
    append_operation_log(
        ctx.data_dir,
        command="payment-link remove",
        argv=ctx.raw_argv,
        inputs=[_config_input(ctx.data_dir, "config/overrides.yaml")],
        statement_ids=[stmt_id],
        summary=f"Removed manual payment link for {stmt_id}",
    )
    ctx.info(f"Removed manual payment link for {stmt_id} and refreshed automatic matching.")
    return 0


def _cmd_rule(ctx: _CliContext) -> int:
    args = ctx.args
    r_cmd = str(args.rule_cmd)
    if r_cmd == "list":
        for r in ctx.config.rules.rules:
            state = "active" if r.active else "paused"
            ctx.info(
                f"{r.rule_id} [{state}] {r.rule_type.value}: {r.pattern!r} -> "
                f"cat={r.category_id} members={r.member_ids}"
            )
        return 0
    if r_cmd == "add":
        rule_id = f"rule-{uuid.uuid4().hex[:8]}"
        new_rule = MemoryRule(
            rule_id=rule_id,
            rule_type=RuleType(str(args.rule_type)),
            pattern=str(args.pattern),
            category_id=str(args.category) if args.category is not None else None,
            member_ids=_parse_member_arg(str(args.member)) if args.member is not None else None,
            active=True,
            source=RuleSource.USER_CREATED,
            notes=str(args.notes) if args.notes is not None else None,
            updated_at=utc_now(),
        )
        updated_rules = RulesConfig(rules=[*ctx.config.rules.rules, new_rule])
        _save_and_validate_config(ctx, "config/rules.yaml", updated_rules, ctx.config.rules, "Rule validation failed")
        append_operation_log(
            ctx.data_dir,
            command="rule add",
            argv=ctx.raw_argv,
            inputs=[_config_input(ctx.data_dir, "config/rules.yaml")],
            summary=f"Added rule {rule_id}",
        )
        ctx.info(f"Added rule {rule_id} to config/rules.yaml")
        return 0

    target_id = str(args.rule_id)
    active_val = _parse_bool_arg(str(args.active))
    found = False
    new_list: list[MemoryRule] = []
    for r in ctx.config.rules.rules:
        if r.rule_id == target_id:
            found = True
            new_list.append(r.model_copy(update={"active": active_val, "updated_at": utc_now()}))
        else:
            new_list.append(r)
    if not found:
        raise CasparError(f"Unknown rule_id: {target_id!r}")
    write_yaml_atomic(ctx.data_dir / "config" / "rules.yaml", RulesConfig(rules=new_list))
    append_operation_log(
        ctx.data_dir,
        command="rule toggle",
        argv=ctx.raw_argv,
        inputs=[_config_input(ctx.data_dir, "config/rules.yaml")],
        summary=f"Set rule {target_id} active={active_val}",
    )
    ctx.info(f"Set rule {target_id} active={active_val}")
    return 0


def _merge_valuation(existing: Sequence[ValuationRecord], new_val: ValuationRecord) -> list[ValuationRecord]:
    vals = [v for v in existing if v.as_of_date != new_val.as_of_date]
    vals.append(new_val)
    vals.sort(key=lambda v: v.as_of_date)
    return vals


def _cmd_virtual_entry(ctx: _CliContext, kind: Literal["asset", "liability"]) -> int:
    args = ctx.args
    entry_id = str(args.entry_id)
    val_dec = _parse_decimal_arg(str(args.value), "--value")
    val_date = _parse_date_arg(str(args.as_of_date), "--date")
    src = ValuationSource.LIFE_EVENT if args.life_event else ValuationSource.MANUAL
    new_val = ValuationRecord(
        as_of_date=val_date,
        value=val_dec,
        source=src,
        notes=str(args.notes) if args.notes is not None else None,
    )
    al = ctx.config.assets_liabilities
    assets_list = list(al.assets)
    liabs_list = list(al.liabilities)

    if kind == "asset":
        idx_found = next((i for i, a in enumerate(assets_list) if a.entry_id == entry_id), None)
        if idx_found is not None:
            cur_a = assets_list[idx_found]
            assets_list[idx_found] = cur_a.model_copy(
                update={"valuations": _merge_valuation(cur_a.valuations, new_val)}
            )
        else:
            if not args.name or not args.ownership:
                raise CasparUsageError("New virtual Asset entry requires --name and --ownership")
            assets_list.append(
                VirtualAssetEntry(
                    entry_id=entry_id,
                    name=str(args.name),
                    category=VirtualAssetCategory(str(args.category)),
                    currency=str(args.currency).upper(),
                    ownership=_parse_ownership_arg(str(args.ownership)),
                    life_event_id=str(args.life_event) if args.life_event else None,
                    valuations=[new_val],
                )
            )
    else:
        idx_found = next((i for i, x in enumerate(liabs_list) if x.entry_id == entry_id), None)
        if idx_found is not None:
            cur_l = liabs_list[idx_found]
            liabs_list[idx_found] = cur_l.model_copy(update={"valuations": _merge_valuation(cur_l.valuations, new_val)})
        else:
            if not args.name or not args.ownership:
                raise CasparUsageError("New virtual Liability entry requires --name and --ownership")
            liabs_list.append(
                VirtualLiabilityEntry(
                    entry_id=entry_id,
                    name=str(args.name),
                    category=VirtualLiabilityCategory(str(args.category)),
                    currency=str(args.currency).upper(),
                    ownership=_parse_ownership_arg(str(args.ownership)),
                    life_event_id=str(args.life_event) if args.life_event else None,
                    valuations=[new_val],
                )
            )

    new_al = AssetsLiabilitiesConfig(assets=assets_list, liabilities=liabs_list)
    _save_and_validate_config(ctx, "config/assets_liabilities.yaml", new_al, al, "Virtual account validation failed")
    append_operation_log(
        ctx.data_dir,
        command=f"{kind} set",
        argv=ctx.raw_argv,
        inputs=[_config_input(ctx.data_dir, "config/assets_liabilities.yaml")],
        summary=f"Updated virtual {kind} entry {entry_id} ({val_date}: {val_dec})",
    )
    ctx.info(f"Updated virtual {kind} entry {entry_id} ({val_date}: {val_dec})")
    return 0


def _cmd_life_event(ctx: _CliContext) -> int:
    args = ctx.args
    ev_id = str(args.event_id) if args.event_id else f"ev-{uuid.uuid4().hex[:8]}"
    new_ev = LifeEvent(
        event_id=ev_id,
        title=str(args.title),
        event_date=_parse_date_arg(str(args.event_date), "--date"),
        event_type=LifeEventType(str(args.event_type)),
        notes=str(args.notes) if args.notes else None,
        virtual_entry_ids=list(args.virtual_entries or []),
        account_ids=list(args.account_ids or []),
        linked_txn_ids=list(args.linked_txns or []),
    )
    updated_le = LifeEventsConfig(life_events=[*ctx.config.life_events.life_events, new_ev])
    _save_and_validate_config(
        ctx, "config/life_events.yaml", updated_le, ctx.config.life_events, "Life event validation failed"
    )
    append_operation_log(
        ctx.data_dir,
        command="life-event add",
        argv=ctx.raw_argv,
        inputs=[_config_input(ctx.data_dir, "config/life_events.yaml")],
        summary=f"Added life event {ev_id}",
    )
    ctx.info(f"Added life event {ev_id} to config/life_events.yaml")
    return 0


def _cmd_fx(ctx: _CliContext) -> int:
    args = ctx.args
    new_fx = FxRate(
        from_currency=str(args.from_currency).upper(),
        to_currency=str(args.to_currency).upper(),
        rate_date=_parse_date_arg(str(args.rate_date), "--date"),
        rate=_parse_decimal_arg(str(args.rate), "--rate"),
        source=FxSource.MANUAL,
    )
    remaining = [
        r
        for r in ctx.config.fx_rates.fx_rates
        if (r.from_currency, r.to_currency, r.rate_date) != (new_fx.from_currency, new_fx.to_currency, new_fx.rate_date)
    ]
    remaining.append(new_fx)
    remaining.sort(key=lambda r: (r.from_currency, r.to_currency, r.rate_date))
    write_yaml_atomic(ctx.data_dir / "config" / "fx_rates.yaml", FxRatesConfig(fx_rates=remaining))
    append_operation_log(
        ctx.data_dir,
        command="fx set",
        argv=ctx.raw_argv,
        inputs=[_config_input(ctx.data_dir, "config/fx_rates.yaml")],
        summary=f"Set FX {new_fx.from_currency}->{new_fx.to_currency} = {new_fx.rate}",
    )
    ctx.info(
        f"Set FX rate: 1 {new_fx.from_currency} -> {new_fx.to_currency} = {new_fx.rate} (as of {new_fx.rate_date})"
    )
    return 0


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Execute Caspar CLI and return specification exit code (0, 1, 2, or 3)."""
    raw_argv = list(argv) if argv is not None else list(sys.argv[1:])
    parser = _build_parser()
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    quiet: bool = bool(args.quiet)

    def _info(msg: str) -> None:
        if not quiet:
            print(msg)

    try:
        cmd: str = str(args.command)
        if cmd == "init":
            return _cmd_init(args, raw_argv, _info)
        if cmd == "inspect-csv":
            _info(inspect_csv_file(Path(str(args.csv_path)).expanduser().resolve()))
            return 0
        if cmd == "inspect-pdf":
            _info(
                inspect_pdf_file(
                    Path(str(args.pdf_path)).expanduser().resolve(),
                    summary_pages=int(args.summary_pages),
                )
            )
            return 0

        data_dir = resolve_data_dir(args.data_dir)
        store = LedgerStore(data_dir / "ledger" / "caspar.db")

        if cmd == "validate":
            issues = validate_workspace(data_dir, cli_statements_dir=args.statements_dir)
            if issues:
                for issue in issues:
                    print(f"ERROR: {issue}", file=sys.stderr)
                return 1
            _info(f"Workspace valid: {data_dir}")
            return 0

        if cmd == "export-csv":
            written = store.export_csv(Path(str(args.out_dir)).expanduser().resolve())
            _info(f"Exported {len(written)} CSV file(s) to {args.out_dir}")
            return 0

        config = load_workspace_config(data_dir)
        statements_dir = resolve_statements_dir(data_dir, config, args.statements_dir)
        ctx = _CliContext(
            args=args,
            raw_argv=raw_argv,
            data_dir=data_dir,
            statements_dir=statements_dir,
            config=config,
            store=store,
            info=_info,
        )

        if cmd == "scan":
            scan_rep = scan_statements(statements_dir, config, store, source_dir=args.source_dir)
            _info(format_scan_report(scan_rep, verbose=bool(args.verbose)))
            return 1 if scan_rep.has_errors else 0
        if cmd == "report":
            _, text_summary = generate_report(
                data_dir,
                config,
                store,
                month=args.month,
                member_scope=str(args.member),
                include_one_offs=bool(args.include_one_offs),
                output_path=_opt_path(args.output),
            )
            _info(text_summary)
            return 0

        handlers: dict[str, Callable[[_CliContext], int]] = {
            "backtest": _cmd_backtest,
            "onboard": _cmd_onboard,
            "ingest": _cmd_ingest,
            "export-ai": _cmd_export_ai,
            "import-ai": _cmd_import_ai,
            "override": _cmd_override,
            "payment-link": _cmd_payment_link,
            "rule": _cmd_rule,
            "asset": lambda c: _cmd_virtual_entry(c, "asset"),
            "liability": lambda c: _cmd_virtual_entry(c, "liability"),
            "life-event": _cmd_life_event,
            "fx": _cmd_fx,
        }
        handler = handlers.get(cmd)
        if handler is None:
            raise CasparUsageError(f"Unknown command: {cmd!r}")
        return handler(ctx)
    except CasparUsageError as exc:
        print(f"Usage error: {exc}", file=sys.stderr)
        return 2
    except CasparError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    """Console script entry point."""
    raise SystemExit(run_cli())
