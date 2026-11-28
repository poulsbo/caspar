"""Caspar CLI entrypoint with strict exit codes (0=ok, 1=domain/validation, 2=usage/config)."""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from caspar.ai_jobs import (
    export_categorize_job,
    export_extract_job,
    export_reconcile_job,
    export_review_job,
    import_ai_job,
)
from caspar.ingest import ingest_path
from caspar.models import (
    USD,
    AssetsLiabilitiesConfig,
    CasparError,
    CasparUsageError,
    FxRate,
    FxRatesConfig,
    FxSource,
    LifeEvent,
    LifeEventsConfig,
    LifeEventType,
    MemoryRule,
    OverridesConfig,
    RulesConfig,
    RuleSource,
    RuleType,
    TransactionOverride,
    ValuationRecord,
    ValuationSource,
    VirtualAssetCategory,
    VirtualAssetEntry,
    VirtualLiabilityCategory,
    VirtualLiabilityEntry,
)
from caspar.report import generate_report
from caspar.storage import LedgerStore
from caspar.workspace import (
    init_workspace,
    load_workspace_config,
    resolve_data_dir,
    utc_now,
    validate_workspace,
    write_yaml_atomic,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="caspar",
        description="Local-first household personal finance CLI (YAML config + SQLite ledger + offline AI jobs).",
    )
    parser.add_argument("--data-dir", default=None, help="Path to Caspar household data directory")
    parser.add_argument("--quiet", action="store_true", help="Suppress informational output")
    parser.add_argument("--verbose", action="store_true", help="Print verbose diagnostic output")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a new Caspar data workspace")
    p_init.add_argument("target_dir", help="Target directory to initialize")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing starter files")
    p_init.add_argument(
        "--set-default",
        action="store_true",
        help="Update ~/.config/caspar.yaml to point to this workspace",
    )

    # validate
    sub.add_parser("validate", help="Validate all YAML configs and SQLite ledger integrity")

    # ingest
    p_ing = sub.add_parser("ingest", help="Deterministically ingest CSV/OFX/QFX statements")
    p_ing.add_argument("path", nargs="?", default=None, help="Optional file or folder (defaults to inbox/)")
    p_ing.add_argument("--profile", default=None, help="Explicit CSV profile ID")
    p_ing.add_argument("--account", default=None, help="Explicit account ID for OFX/QFX")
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
    p_exp.add_argument("--month", default=None, help="Target YYYY-MM month")
    p_exp.add_argument(
        "--format",
        dest="bundle_format",
        choices=["zip", "md"],
        default="zip",
        help="Bundle format (zip or single-file md)",
    )
    p_exp.add_argument("--output", default=None, help="Explicit output path")
    p_exp.add_argument(
        "--file",
        dest="pdf_files",
        action="append",
        default=None,
        help="Explicit PDF file(s) for extract job",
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

    # asset (virtual Assets)
    p_asset = sub.add_parser("asset", help="Manage entries in built-in virtual Assets account")
    a_sub = p_asset.add_subparsers(dest="asset_cmd", required=True)
    p_a_set = a_sub.add_parser("set", help="Add or append a dated valuation for a virtual Asset entry")
    p_a_set.add_argument("entry_id", help="Virtual asset entry slug")
    p_a_set.add_argument("--value", required=True, help="Non-negative valuation in native currency")
    p_a_set.add_argument("--date", dest="as_of_date", required=True, help="YYYY-MM-DD valuation date")
    p_a_set.add_argument("--name", default=None, help="Human-readable asset name (required for new entries)")
    p_a_set.add_argument(
        "--category",
        default="other",
        choices=[c.value for c in VirtualAssetCategory],
    )
    p_a_set.add_argument("--currency", default=USD, help="ISO-4217 currency code")
    p_a_set.add_argument("--ownership", default=None, help="member_id=weight,... (required for new entries)")
    p_a_set.add_argument("--life-event", default=None, help="Optional linked life_event_id")
    p_a_set.add_argument("--notes", default=None, help="Optional valuation notes")

    # liability (virtual Liabilities)
    p_liab = sub.add_parser("liability", help="Manage entries in built-in virtual Liabilities account")
    l_sub = p_liab.add_subparsers(dest="liability_cmd", required=True)
    p_l_set = l_sub.add_parser("set", help="Add or append a dated valuation for a virtual Liability entry")
    p_l_set.add_argument("entry_id", help="Virtual liability entry slug")
    p_l_set.add_argument("--value", required=True, help="Non-positive liability value (<= 0)")
    p_l_set.add_argument("--date", dest="as_of_date", required=True, help="YYYY-MM-DD valuation date")
    p_l_set.add_argument("--name", default=None, help="Human-readable liability name")
    p_l_set.add_argument(
        "--category",
        default="other",
        choices=[c.value for c in VirtualLiabilityCategory],
    )
    p_l_set.add_argument("--currency", default=USD, help="ISO-4217 currency code")
    p_l_set.add_argument("--ownership", default=None, help="member_id=weight,... (required for new entries)")
    p_l_set.add_argument("--life-event", default=None, help="Optional linked life_event_id")
    p_l_set.add_argument("--notes", default=None, help="Optional valuation notes")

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


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Execute Caspar CLI and return specification exit code (0, 1, or 2)."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return code

    quiet: bool = bool(args.quiet)

    def _info(msg: str) -> None:
        if not quiet:
            print(msg)

    try:
        cmd: str = str(args.command)
        if cmd == "init":
            created, skipped, wrote_cfg = init_workspace(
                Path(str(args.target_dir)),
                force=bool(args.force),
                set_default=bool(args.set_default),
            )
            _info(f"Initialized Caspar workspace at {Path(str(args.target_dir)).expanduser().resolve()}")
            _info(f"  Created: {len(created)} file(s), Skipped: {len(skipped)} file(s)")
            if wrote_cfg:
                _info("  Updated user config pointer (~/.config/caspar.yaml)")
            return 0

        data_dir = resolve_data_dir(args.data_dir)
        store = LedgerStore(data_dir / "ledger" / "caspar.db")

        if cmd == "validate":
            issues = validate_workspace(data_dir)
            if issues:
                for issue in issues:
                    print(f"ERROR: {issue}", file=sys.stderr)
                return 1
            _info(f"Workspace valid: {data_dir}")
            return 0

        config = load_workspace_config(data_dir)

        if cmd == "ingest":
            target = Path(str(args.path)) if args.path is not None else None
            summary = ingest_path(
                target,
                data_dir,
                config,
                store,
                explicit_profile_id=args.profile,
                explicit_account_id=args.account,
                accept_mismatch=bool(args.accept_mismatch),
                dry_run=bool(args.dry_run),
            )
            for item in summary.committed:
                _info(
                    f"Ingested {item.source_file} -> {item.statement_id} "
                    f"[{item.reconciliation_status.value}, delta={item.reconciliation_delta}]: "
                    f"+{item.transactions_added} txns ({item.transactions_deduped} deduped), "
                    f"+{item.holdings_added} holdings, {item.transfers_paired} transfer pair(s), "
                    f"{item.rule_classified} rule-classified, {item.uncategorized} uncategorized"
                )
            for pdf in summary.pending_pdfs:
                _info(
                    f"PDF detected (not heuristically parsed): {pdf.name} — "
                    "run `caspar export-ai extract` to process via offline AI job."
                )
            if not summary.committed and not summary.pending_pdfs:
                _info("No statements found to ingest.")
            return 0

        if cmd == "export-ai":
            job_kind: str = str(args.job_type)
            fmt: Literal["zip", "md"] = "md" if args.bundle_format == "md" else "zip"
            out_p = Path(str(args.output)) if args.output is not None else None
            if job_kind == "extract":
                pdf_list = [Path(p) for p in args.pdf_files] if args.pdf_files else None
                info = export_extract_job(data_dir, config, pdf_files=pdf_list, output_path=out_p)
            elif job_kind == "categorize":
                info = export_categorize_job(
                    data_dir, config, store, month=args.month, bundle_format=fmt, output_path=out_p
                )
            elif job_kind == "reconcile":
                if not args.statement_id:
                    raise CasparUsageError("export-ai reconcile requires --statement <statement_id>")
                info = export_reconcile_job(
                    data_dir,
                    config,
                    store,
                    statement_id=str(args.statement_id),
                    bundle_format=fmt,
                    output_path=out_p,
                )
            else:
                info = export_review_job(
                    data_dir, config, store, month=args.month, bundle_format=fmt, output_path=out_p
                )

            if info.output_path is None:
                _info(f"No items require {job_kind}; nothing exported.")
                return 0
            _info(f"Exported AI job {info.job_id} ({info.job_type.value}): {info.output_path}")
            _info(f"  Items: {info.item_count} (PII redaction enabled; single-use local map saved)")
            if info.pdf_warning:
                _info(
                    "  Privacy reminder: metadata is redacted, but attached raw PDFs may still "
                    "visually contain names or account numbers printed by your institution."
                )
            return 0

        if cmd == "import-ai":
            imp_summary = import_ai_job(
                Path(str(args.result_path)),
                data_dir,
                config,
                store,
                accept_mismatch=bool(args.accept_mismatch),
                dry_run=bool(args.dry_run),
            )
            _info(f"Imported AI job {imp_summary.job_id} ({imp_summary.job_type.value}):")
            for line in imp_summary.details:
                _info(f"  {line}")
            if imp_summary.proposed_rules_text:
                _info("  Proposed rules (review and run if desired; never auto-activated):")
                for rline in imp_summary.proposed_rules_text:
                    _info(f"    {rline}")
            return 0

        if cmd == "report":
            out_p = Path(str(args.output)) if args.output is not None else None
            _, text_summary = generate_report(
                data_dir,
                config,
                store,
                month=args.month,
                member_scope=str(args.member),
                include_one_offs=bool(args.include_one_offs),
                output_path=out_p,
            )
            _info(text_summary)
            return 0

        if cmd == "export-csv":
            written = store.export_csv(Path(str(args.out_dir)).expanduser().resolve())
            _info(f"Exported {len(written)} CSV file(s) to {args.out_dir}")
            return 0

        if cmd == "override":
            txn_id = str(args.txn_id)
            existing = {o.txn_id: o for o in config.overrides.overrides}
            prev = existing.get(txn_id)
            new_ov = TransactionOverride(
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
                    str(args.life_event)
                    if args.life_event is not None
                    else (prev.override_life_event_id if prev else None)
                ),
                notes=str(args.notes) if args.notes is not None else (prev.notes if prev else None),
                updated_at=utc_now(),
            )
            existing[txn_id] = new_ov
            updated_cfg = OverridesConfig(overrides=[existing[k] for k in sorted(existing.keys())])
            # Validate cross-store before writing
            txns_by_id = {t.txn_id: t for t in store.get_transactions()}
            if txn_id not in txns_by_id:
                raise CasparError(f"Transaction {txn_id!r} not found in ledger/caspar.db")
            write_yaml_atomic(data_dir / "config" / "overrides.yaml", updated_cfg)
            issues = validate_workspace(data_dir)
            if issues:
                write_yaml_atomic(data_dir / "config" / "overrides.yaml", config.overrides)
                raise CasparError("Override validation failed:\n" + "\n".join(issues))
            _info(f"Saved override for {txn_id} in config/overrides.yaml")
            return 0

        if cmd == "rule":
            r_cmd = str(args.rule_cmd)
            if r_cmd == "list":
                for r in config.rules.rules:
                    state = "active" if r.active else "paused"
                    _info(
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
                    member_ids=(_parse_member_arg(str(args.member)) if args.member is not None else None),
                    active=True,
                    source=RuleSource.USER_CREATED,
                    notes=str(args.notes) if args.notes is not None else None,
                    updated_at=utc_now(),
                )
                updated_rules = RulesConfig(rules=[*config.rules.rules, new_rule])
                write_yaml_atomic(data_dir / "config" / "rules.yaml", updated_rules)
                issues = validate_workspace(data_dir)
                if issues:
                    write_yaml_atomic(data_dir / "config" / "rules.yaml", config.rules)
                    raise CasparError("Rule validation failed:\n" + "\n".join(issues))
                _info(f"Added rule {rule_id} to config/rules.yaml")
                return 0
            if r_cmd == "toggle":
                target_id = str(args.rule_id)
                active_val = _parse_bool_arg(str(args.active))
                found = False
                new_list: list[MemoryRule] = []
                for r in config.rules.rules:
                    if r.rule_id == target_id:
                        found = True
                        new_list.append(r.model_copy(update={"active": active_val, "updated_at": utc_now()}))
                    else:
                        new_list.append(r)
                if not found:
                    raise CasparError(f"Unknown rule_id: {target_id!r}")
                write_yaml_atomic(data_dir / "config" / "rules.yaml", RulesConfig(rules=new_list))
                _info(f"Set rule {target_id} active={active_val}")
                return 0

        if cmd in ("asset", "liability"):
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
            al = config.assets_liabilities
            if cmd == "asset":
                assets_list = list(al.assets)
                idx_found = next((i for i, a in enumerate(assets_list) if a.entry_id == entry_id), None)
                if idx_found is not None:
                    cur_entry = assets_list[idx_found]
                    vals = [v for v in cur_entry.valuations if v.as_of_date != val_date]
                    vals.append(new_val)
                    vals.sort(key=lambda v: v.as_of_date)
                    assets_list[idx_found] = cur_entry.model_copy(update={"valuations": vals})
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
                new_al = AssetsLiabilitiesConfig(assets=assets_list, liabilities=list(al.liabilities))
            else:
                liabs_list = list(al.liabilities)
                idx_found = next((i for i, x in enumerate(liabs_list) if x.entry_id == entry_id), None)
                if idx_found is not None:
                    cur_l = liabs_list[idx_found]
                    vals = [v for v in cur_l.valuations if v.as_of_date != val_date]
                    vals.append(new_val)
                    vals.sort(key=lambda v: v.as_of_date)
                    liabs_list[idx_found] = cur_l.model_copy(update={"valuations": vals})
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
                new_al = AssetsLiabilitiesConfig(assets=list(al.assets), liabilities=liabs_list)

            write_yaml_atomic(data_dir / "config" / "assets_liabilities.yaml", new_al)
            issues = validate_workspace(data_dir)
            if issues:
                write_yaml_atomic(data_dir / "config" / "assets_liabilities.yaml", al)
                raise CasparError("Virtual account validation failed:\n" + "\n".join(issues))
            _info(f"Updated virtual {cmd} entry {entry_id} ({val_date}: {val_dec})")
            return 0

        if cmd == "life-event":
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
            updated_le = LifeEventsConfig(life_events=[*config.life_events.life_events, new_ev])
            write_yaml_atomic(data_dir / "config" / "life_events.yaml", updated_le)
            issues = validate_workspace(data_dir)
            if issues:
                write_yaml_atomic(data_dir / "config" / "life_events.yaml", config.life_events)
                raise CasparError("Life event validation failed:\n" + "\n".join(issues))
            _info(f"Added life event {ev_id} to config/life_events.yaml")
            return 0

        if cmd == "fx":
            new_fx = FxRate(
                from_currency=str(args.from_currency).upper(),
                to_currency=str(args.to_currency).upper(),
                rate_date=_parse_date_arg(str(args.rate_date), "--date"),
                rate=_parse_decimal_arg(str(args.rate), "--rate"),
                source=FxSource.MANUAL,
            )
            remaining = [
                r
                for r in config.fx_rates.fx_rates
                if not (
                    r.from_currency == new_fx.from_currency
                    and r.to_currency == new_fx.to_currency
                    and r.rate_date == new_fx.rate_date
                )
            ]
            remaining.append(new_fx)
            remaining.sort(key=lambda r: (r.from_currency, r.to_currency, r.rate_date))
            write_yaml_atomic(data_dir / "config" / "fx_rates.yaml", FxRatesConfig(fx_rates=remaining))
            _info(
                f"Set FX rate: 1 {new_fx.from_currency} -> {new_fx.to_currency} = {new_fx.rate} "
                f"(as of {new_fx.rate_date})"
            )
            return 0

        raise CasparUsageError(f"Unknown command: {cmd!r}")
    except CasparUsageError as exc:
        print(f"Usage error: {exc}", file=sys.stderr)
        return 2
    except CasparError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    """Console script entry point."""
    raise SystemExit(run_cli())
