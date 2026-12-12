"""Workspace resolution (~/.config/caspar.yaml), initialization, YAML I/O, and validation."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final, assert_type

import yaml
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from caspar.models import (
    USD,
    AccountsConfig,
    AccountType,
    AssetsLiabilitiesConfig,
    CasparError,
    CasparUsageError,
    CategoriesConfig,
    Category,
    CategoryKind,
    CsvProfile,
    FxRatesConfig,
    HouseholdConfig,
    HouseholdMember,
    LifeEventsConfig,
    MemberRole,
    OverridesConfig,
    PrivacyConfig,
    RulesConfig,
    UserPointerConfig,
    WorkspaceConfig,
    write_text_atomic,
)
from caspar.ops_log import OPS_LOG_FILENAME, read_operation_log
from caspar.reconcile import compute_file_sha256
from caspar.storage import LedgerStore

if TYPE_CHECKING:
    from datetime import date

    from caspar.models import StatementRecord

DEFAULT_CATEGORIES: Final[tuple[Category, ...]] = (
    Category(category_id="income", name="Income", kind=CategoryKind.INCOME, is_system_default=True),
    Category(category_id="housing", name="Housing", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="groceries", name="Groceries", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="dining", name="Dining & Coffee", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="utilities", name="Utilities & Bills", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="transportation", name="Transportation", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="healthcare", name="Healthcare", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="childcare", name="Childcare & Education", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="shopping", name="Shopping", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="travel", name="Travel", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(
        category_id="entertainment",
        name="Entertainment & Subscriptions",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(category_id="giving", name="Giving/Gifts", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(category_id="uncategorized", name="Uncategorized", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(
        category_id="investments_savings",
        name="Investments & Savings",
        kind=CategoryKind.SAVINGS_INVESTMENT,
        is_system_default=True,
    ),
    Category(
        category_id="internal_transfer",
        name="Internal Transfer",
        kind=CategoryKind.TRANSFER,
        is_system_default=True,
    ),
)

REQUIRED_SYSTEM_CATEGORIES: Final[frozenset[str]] = frozenset({"uncategorized", "internal_transfer"})


def user_config_path() -> Path:
    """Return $XDG_CONFIG_HOME/caspar.yaml or ~/.config/caspar.yaml."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "caspar.yaml"


def load_user_pointer_config(config_file: Path) -> UserPointerConfig | None:
    """Load and strictly validate ~/.config/caspar.yaml if present."""
    if not config_file.exists():
        return None
    raw = _read_yaml_raw(config_file)
    try:
        parsed = UserPointerConfig.model_validate(raw)
    except PydanticValidationError as exc:
        raise CasparUsageError(f"Invalid user config {config_file}: {exc}") from exc
    return assert_type(parsed, UserPointerConfig)


def _resolve_relative_to(raw: str, base_dir: Path) -> Path:
    expanded = Path(raw.strip()).expanduser()
    return expanded.resolve() if expanded.is_absolute() else (base_dir / expanded).resolve()


def resolve_data_dir(cli_data_dir: str | None = None) -> Path:
    """Resolve workspace path strictly: --data-dir > CASPAR_DATA_DIR > ~/.config/caspar.yaml."""
    if cli_data_dir is not None and cli_data_dir.strip():
        return Path(cli_data_dir).expanduser().resolve()

    env_dir = os.environ.get("CASPAR_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    cfg_file = user_config_path()
    pointer = load_user_pointer_config(cfg_file)
    if pointer is not None:
        return _resolve_relative_to(pointer.data_dir, cfg_file.parent)

    raise CasparUsageError(
        "No Caspar workspace configured. Run `caspar init <data-dir>` or set "
        f"`data_dir` in {cfg_file} (or pass --data-dir / CASPAR_DATA_DIR)."
    )


def resolve_statements_dir(
    data_dir: Path,
    config: WorkspaceConfig,
    cli_statements_dir: str | None = None,
) -> Path:
    """Resolve statements root strictly: --statements-dir > CASPAR_STATEMENTS_DIR > caspar.yaml > household.yaml."""
    if cli_statements_dir is not None and cli_statements_dir.strip():
        return Path(cli_statements_dir.strip()).expanduser().resolve()

    env_dir = os.environ.get("CASPAR_STATEMENTS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()

    cfg_file = user_config_path()
    pointer = load_user_pointer_config(cfg_file)
    if pointer is not None and pointer.statements_dir is not None and pointer.statements_dir.strip():
        return _resolve_relative_to(pointer.statements_dir, cfg_file.parent)

    return _resolve_relative_to(config.household.statements_dir, data_dir)


def _expand_in_statements_dir(raw_path: Path, stmt_root: Path) -> Path:
    expanded = raw_path.expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    rel_candidate = (stmt_root / expanded).resolve()
    return rel_candidate if rel_candidate.exists() else expanded.resolve()


def resolve_source_dir_root(statements_dir: Path, source_dir: str | None, *, require_root: bool = True) -> Path:
    """Resolve statements_dir (or a validated top-level <source_dir> subdirectory inside it)."""
    stmt_root = statements_dir.expanduser().resolve()
    if require_root and not stmt_root.is_dir():
        raise CasparError(f"Statements directory does not exist: {stmt_root}")
    if source_dir is None:
        return stmt_root
    scan_root = (stmt_root / source_dir).resolve()
    if not scan_root.is_relative_to(stmt_root) or scan_root.parent != stmt_root or source_dir.startswith("."):
        raise CasparError(f"Invalid --source-dir {source_dir!r}: must be a top-level subdirectory inside {stmt_root}")
    if not scan_root.is_dir():
        raise CasparError(f"Source directory does not exist: {scan_root}")
    return scan_root


def resolve_statement_file(
    raw_path: Path,
    statements_dir: Path,
    *,
    expected_source_dir: str | None = None,
) -> tuple[Path, str, str]:
    """Validate that a statement file lives inside <statements_dir>/<source_dir>/ and return (abs, posix_rel, dir)."""
    stmt_root = statements_dir.expanduser().resolve()
    resolved = _expand_in_statements_dir(raw_path, stmt_root)

    if not resolved.exists():
        raise CasparError(f"Statement file not found: {resolved}")
    if not resolved.is_file():
        raise CasparError(f"Statement path is not a file: {resolved}")
    if not resolved.is_relative_to(stmt_root):
        raise CasparError(
            f"Statement file {resolved} is outside configured statements_dir ({stmt_root}). "
            "Place statement files under <statements_dir>/<source_dir>/<YYYY>/ before running Caspar."
        )
    rel = resolved.relative_to(stmt_root)
    if len(rel.parts) < 2:
        raise CasparError(
            f"Statement file {resolved.name!r} is directly at the root of statements_dir ({stmt_root}). "
            "Move it into a <source_dir>/ subdirectory (e.g., <statements_dir>/<source_dir>/2026/)."
        )
    file_source_dir = rel.parts[0]
    if any(part.startswith(".") for part in rel.parts):
        raise CasparError(f"Statement file {rel.as_posix()!r} cannot reside inside a hidden directory or filename.")
    if expected_source_dir is not None and file_source_dir != expected_source_dir:
        raise CasparError(
            f"Statement file {rel.as_posix()!r} is in source_dir {file_source_dir!r}, expected {expected_source_dir!r}."
        )
    return resolved, rel.as_posix(), file_source_dir


def resolve_statement_target(raw_path: Path, statements_dir: Path) -> Path:
    """Resolve a file or directory target for ingest strictly inside statements_dir."""
    stmt_root = statements_dir.expanduser().resolve()
    resolved = _expand_in_statements_dir(raw_path, stmt_root)

    if not resolved.exists():
        raise CasparError(f"Ingest path does not exist: {resolved}")
    if not resolved.is_relative_to(stmt_root):
        raise CasparError(
            f"Ingest path {resolved} is outside configured statements_dir ({stmt_root}). "
            "Caspar only ingests files located inside statements_dir."
        )
    if resolved.is_file():
        resolve_statement_file(resolved, stmt_root)
    return resolved


def check_statement_files_integrity(stmt_root: Path, stmt: StatementRecord) -> list[tuple[str, str, str]]:
    """Verify primary and companion files for a committed statement; return (kind_label, rel_path, reason) tuples."""
    findings: list[tuple[str, str, str]] = []
    files = [("source file", stmt.source_file, stmt.file_sha256)] + [
        ("companion file", comp.path, comp.sha256) for comp in stmt.companion_files
    ]
    for kind, rel_p, expected_sha in files:
        resolved_p = (stmt_root / rel_p).resolve()
        if not resolved_p.is_relative_to(stmt_root):
            findings.append((kind, rel_p, "escapes statements_dir"))
        elif not resolved_p.is_file():
            findings.append((kind, rel_p, "missing"))
        else:
            actual_sha = compute_file_sha256(resolved_p.read_bytes())
            if actual_sha != expected_sha:
                findings.append(
                    (kind, rel_p, f"SHA-256 mismatch (expected {expected_sha[:12]}..., got {actual_sha[:12]}...)")
                )
    return findings


def _read_yaml_raw(path: Path) -> object:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CasparError(f"Failed reading {path}: {exc}") from exc
    try:
        loaded: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise CasparError(f"Invalid YAML in {path}: {exc}") from exc
    return {} if loaded is None else loaded


def write_yaml_atomic(path: Path, model: BaseModel) -> None:
    """Serialize a Pydantic model to clean UTF-8 YAML atomically."""
    dumped: object = model.model_dump(mode="json", exclude_none=True)
    text = yaml.safe_dump(dumped, sort_keys=False, allow_unicode=True, default_flow_style=False)
    write_text_atomic(path, text)


def _load_model[T: BaseModel](path: Path, model_cls: type[T]) -> T:
    if not path.exists():
        raise CasparError(f"Missing required config file: {path}")
    raw = _read_yaml_raw(path)
    try:
        return model_cls.model_validate(raw)
    except PydanticValidationError as exc:
        raise CasparError(f"Schema error in {path}:\n{exc}") from exc


def init_workspace(
    data_dir: Path,
    *,
    statements_dir: str | None = None,
    force: bool = False,
    set_default: bool = False,
) -> tuple[list[Path], list[Path], bool]:
    """Initialize a Caspar workspace and optionally update ~/.config/caspar.yaml."""
    root = data_dir.expanduser().resolve()
    pointer_stmt_dir: str | None = None
    if statements_dir is not None and statements_dir.strip():
        resolved_stmt_dir = Path(statements_dir.strip()).expanduser().resolve()
        if resolved_stmt_dir == root:
            raise CasparUsageError(
                "statements_dir cannot be the same directory as data_dir; "
                "pass a subdirectory (such as 'statements') or a separate directory."
            )
        if resolved_stmt_dir.is_relative_to(root):
            hh_stmt_cfg = resolved_stmt_dir.relative_to(root).as_posix()
        else:
            hh_stmt_cfg = str(resolved_stmt_dir)
            pointer_stmt_dir = str(resolved_stmt_dir)
    else:
        hh_stmt_cfg = "statements"
        resolved_stmt_dir = (root / "statements").resolve()

    for subdir in (
        root / "config" / "csv_profiles",
        resolved_stmt_dir,
        root / "ledger",
        root / "ai_jobs" / "outbox",
        root / "ai_jobs" / "inbox",
        root / "ai_jobs" / "applied",
        root / "ai_jobs" / ".redaction_maps",
        root / "reports",
    ):
        subdir.mkdir(parents=True, exist_ok=True)

    created: list[Path] = []
    skipped: list[Path] = []

    starter_files: tuple[tuple[Path, BaseModel], ...] = (
        (
            root / "config" / "household.yaml",
            HouseholdConfig(
                reporting_currency="USD",
                statements_dir=hh_stmt_cfg,
                members=[HouseholdMember(member_id="primary", name="Primary Member", role=MemberRole.ADULT)],
            ),
        ),
        (root / "config" / "accounts.yaml", AccountsConfig(accounts=[])),
        (root / "config" / "assets_liabilities.yaml", AssetsLiabilitiesConfig(assets=[], liabilities=[])),
        (root / "config" / "categories.yaml", CategoriesConfig(categories=list(DEFAULT_CATEGORIES))),
        (root / "config" / "rules.yaml", RulesConfig(rules=[])),
        (root / "config" / "overrides.yaml", OverridesConfig(overrides=[])),
        (root / "config" / "life_events.yaml", LifeEventsConfig(life_events=[])),
        (root / "config" / "fx_rates.yaml", FxRatesConfig(fx_rates=[])),
    )

    for file_path, model in starter_files:
        if file_path.exists() and not force:
            skipped.append(file_path)
        else:
            write_yaml_atomic(file_path, model)
            created.append(file_path)

    db_path = root / "ledger" / "caspar.db"
    if db_path.exists() and not force:
        skipped.append(db_path)
    else:
        if db_path.exists() and force:
            db_path.unlink()
        LedgerStore(db_path).initialize()
        created.append(db_path)

    cfg_file = user_config_path()
    wrote_user_cfg = False
    if not cfg_file.exists() or set_default:
        write_yaml_atomic(cfg_file, UserPointerConfig(data_dir=str(root), statements_dir=pointer_stmt_dir))
        wrote_user_cfg = True

    return created, skipped, wrote_user_cfg


def load_workspace_config(data_dir: Path) -> WorkspaceConfig:
    """Load and validate all human-owned YAML files from config/."""
    cfg = data_dir / "config"
    if not cfg.is_dir():
        raise CasparUsageError(f"Not a Caspar workspace (missing config/ directory): {data_dir}")

    privacy_path = cfg / "privacy.yaml"
    profiles_dir = cfg / "csv_profiles"
    profiles = (
        [_load_model(p, CsvProfile) for p in sorted(profiles_dir.glob("*.yaml"))] if profiles_dir.is_dir() else []
    )

    result = WorkspaceConfig(
        household=_load_model(cfg / "household.yaml", HouseholdConfig),
        accounts=_load_model(cfg / "accounts.yaml", AccountsConfig),
        assets_liabilities=_load_model(cfg / "assets_liabilities.yaml", AssetsLiabilitiesConfig),
        categories=_load_model(cfg / "categories.yaml", CategoriesConfig),
        rules=_load_model(cfg / "rules.yaml", RulesConfig),
        overrides=_load_model(cfg / "overrides.yaml", OverridesConfig),
        life_events=_load_model(cfg / "life_events.yaml", LifeEventsConfig),
        fx_rates=_load_model(cfg / "fx_rates.yaml", FxRatesConfig),
        privacy=_load_model(privacy_path, PrivacyConfig) if privacy_path.exists() else PrivacyConfig(),
        csv_profiles=profiles,
    )
    return assert_type(result, WorkspaceConfig)


def validate_workspace(data_dir: Path, *, cli_statements_dir: str | None = None) -> list[str]:
    """Validate all YAML configs, statements_dir, ops_log.jsonl, SQLite ledger integrity, and cross-store refs."""
    errors: list[str] = []

    cfg_file = user_config_path()
    if cfg_file.exists():
        try:
            load_user_pointer_config(cfg_file)
        except CasparError as exc:
            errors.append(str(exc))

    try:
        config = load_workspace_config(data_dir)
    except CasparError as exc:
        errors.append(str(exc))
        return errors

    statements_dir: Path | None = None
    try:
        statements_dir = resolve_statements_dir(data_dir, config, cli_statements_dir)
        if not statements_dir.is_dir():
            errors.append(f"Missing statements_dir directory: {statements_dir}")
    except CasparError as exc:
        errors.append(str(exc))

    if (data_dir / OPS_LOG_FILENAME).exists():
        try:
            read_operation_log(data_dir)
        except CasparError as exc:
            errors.append(str(exc))

    member_ids, category_map, account_currencies, event_ids = _validate_config_refs(config, errors)

    # SQLite ledger checks + cross-store referential integrity
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    if not store.db_path.exists():
        errors.append(f"Missing ledger database: {store.db_path}")
        return errors

    errors.extend(store.check_integrity())
    stmt_root = statements_dir.resolve() if statements_dir is not None and statements_dir.is_dir() else None
    _validate_ledger_refs(config, store, stmt_root, member_ids, category_map, account_currencies, event_ids, errors)
    return errors


def _validate_config_refs(
    config: WorkspaceConfig,
    errors: list[str],
) -> tuple[set[str], dict[str, Category], dict[str, str], set[str]]:
    member_ids: set[str] = set()
    for member in config.household.members:
        if member.member_id in member_ids:
            errors.append(f"config/household.yaml: duplicate member_id {member.member_id!r}")
        member_ids.add(member.member_id)

    category_map: dict[str, Category] = {}
    for cat in config.categories.categories:
        if cat.category_id in category_map:
            errors.append(f"config/categories.yaml: duplicate category_id {cat.category_id!r}")
        category_map[cat.category_id] = cat
    for req_cat in sorted(REQUIRED_SYSTEM_CATEGORIES):
        if req_cat not in category_map:
            errors.append(f"config/categories.yaml: missing required system category {req_cat!r}")

    account_currencies: dict[str, str] = {}
    for acct in config.accounts.accounts:
        if acct.account_id in account_currencies:
            errors.append(f"config/accounts.yaml: duplicate account_id {acct.account_id!r}")
        account_currencies[acct.account_id] = acct.currency
        for owner_id in acct.ownership:
            if owner_id not in member_ids:
                errors.append(f"config/accounts.yaml ({acct.account_id}): unknown member_id {owner_id!r} in ownership")
        if acct.default_member_attribution != "shared" and acct.default_member_attribution not in member_ids:
            errors.append(
                f"config/accounts.yaml ({acct.account_id}): invalid default_member_attribution "
                f"{acct.default_member_attribution!r}"
            )

    virtual_entries = (*config.assets_liabilities.assets, *config.assets_liabilities.liabilities)
    virtual_ids: set[str] = set()
    for entry in virtual_entries:
        if entry.entry_id in virtual_ids:
            errors.append(f"config/assets_liabilities.yaml: duplicate virtual entry_id {entry.entry_id!r}")
        virtual_ids.add(entry.entry_id)
        for owner_id in entry.ownership:
            if owner_id not in member_ids:
                errors.append(f"config/assets_liabilities.yaml ({entry.entry_id}): unknown owner {owner_id!r}")

    profile_ids: set[str] = set()
    for profile in config.csv_profiles:
        if profile.profile_id in profile_ids:
            errors.append(f"config/csv_profiles: duplicate profile_id {profile.profile_id!r}")
        profile_ids.add(profile.profile_id)
        if profile.account_id is not None and profile.account_id not in account_currencies:
            errors.append(f"config/csv_profiles/{profile.profile_id}.yaml: unknown account_id {profile.account_id!r}")

    event_ids: set[str] = set()
    for ev in config.life_events.life_events:
        if ev.event_id in event_ids:
            errors.append(f"config/life_events.yaml: duplicate event_id {ev.event_id!r}")
        event_ids.add(ev.event_id)
        for v_id in ev.virtual_entry_ids:
            if v_id not in virtual_ids:
                errors.append(f"config/life_events.yaml ({ev.event_id}): unknown virtual_entry_id {v_id!r}")
        for a_id in ev.account_ids:
            if a_id not in account_currencies:
                errors.append(f"config/life_events.yaml ({ev.event_id}): unknown account_id {a_id!r}")

    for entry in virtual_entries:
        if entry.life_event_id is not None and entry.life_event_id not in event_ids:
            errors.append(
                f"config/assets_liabilities.yaml ({entry.entry_id}): unknown life_event_id {entry.life_event_id!r}"
            )

    rule_ids: set[str] = set()
    for rule in config.rules.rules:
        if rule.rule_id in rule_ids:
            errors.append(f"config/rules.yaml: duplicate rule_id {rule.rule_id!r}")
        rule_ids.add(rule.rule_id)
        if rule.category_id is not None and rule.category_id not in category_map:
            errors.append(f"config/rules.yaml ({rule.rule_id}): unknown category_id {rule.category_id!r}")
        if isinstance(rule.member_ids, list):
            for m_id in rule.member_ids:
                if m_id not in member_ids:
                    errors.append(f"config/rules.yaml ({rule.rule_id}): unknown member_id {m_id!r}")

    return member_ids, category_map, account_currencies, event_ids


def _validate_ledger_refs(
    config: WorkspaceConfig,
    store: LedgerStore,
    stmt_root: Path | None,
    member_ids: set[str],
    category_map: dict[str, Category],
    account_currencies: dict[str, str],
    event_ids: set[str],
    errors: list[str],
) -> None:
    statements = store.get_statements()
    balances = store.get_balances()
    holdings = store.get_holdings()
    transactions = store.get_transactions()

    for stmt in statements:
        if stmt.account_id not in account_currencies:
            errors.append(f"ledger/caspar.db (statement {stmt.statement_id}): unknown account_id {stmt.account_id!r}")
        if stmt_root is not None:
            for kind, rel_p, reason in check_statement_files_integrity(stmt_root, stmt):
                errors.append(f"ledger/caspar.db (statement {stmt.statement_id}): {kind} {rel_p!r}: {reason}")

    for bal in balances:
        if bal.account_id not in account_currencies:
            errors.append(f"ledger/caspar.db (balance {bal.snapshot_id}): unknown account_id {bal.account_id!r}")
        elif bal.currency != account_currencies[bal.account_id]:
            errors.append(
                f"ledger/caspar.db (balance {bal.snapshot_id}): currency {bal.currency!r} does not "
                f"match account currency {account_currencies[bal.account_id]!r}"
            )

    for hold in holdings:
        if hold.account_id not in account_currencies:
            errors.append(f"ledger/caspar.db (holding {hold.holding_id}): unknown account_id {hold.account_id!r}")

    txn_map = {t.txn_id: t for t in transactions}
    for txn in transactions:
        if txn.account_id not in account_currencies:
            errors.append(f"ledger/caspar.db (txn {txn.txn_id}): unknown account_id {txn.account_id!r}")
        if txn.auto_category_id is not None and txn.auto_category_id not in category_map:
            errors.append(f"ledger/caspar.db (txn {txn.txn_id}): unknown auto_category_id {txn.auto_category_id!r}")
        if txn.ai_category_id is not None and txn.ai_category_id not in category_map:
            errors.append(f"ledger/caspar.db (txn {txn.txn_id}): unknown ai_category_id {txn.ai_category_id!r}")

    seen_override_txns: set[str] = set()
    for ov in config.overrides.overrides:
        if ov.txn_id in seen_override_txns:
            errors.append(f"config/overrides.yaml: duplicate override for txn_id {ov.txn_id!r}")
        seen_override_txns.add(ov.txn_id)
        txn_opt = txn_map.get(ov.txn_id)
        if txn_opt is None:
            errors.append(f"config/overrides.yaml ({ov.txn_id}): txn_id not found in ledger/caspar.db")
            continue
        if ov.override_category_id is not None:
            cat_opt = category_map.get(ov.override_category_id)
            if cat_opt is None:
                errors.append(f"config/overrides.yaml ({ov.txn_id}): unknown category_id {ov.override_category_id!r}")
            elif txn_opt.amount < Decimal("0") and cat_opt.kind == CategoryKind.INCOME:
                errors.append(
                    f"config/overrides.yaml ({ov.txn_id}): negative outflow cannot be assigned "
                    f"income category {ov.override_category_id!r}"
                )
        if isinstance(ov.override_member_ids, list):
            for m_id in ov.override_member_ids:
                if m_id not in member_ids:
                    errors.append(f"config/overrides.yaml ({ov.txn_id}): unknown member_id {m_id!r}")
        if ov.override_life_event_id is not None and ov.override_life_event_id not in event_ids:
            errors.append(
                f"config/overrides.yaml ({ov.txn_id}): unknown override_life_event_id {ov.override_life_event_id!r}"
            )

    account_types = {a.account_id: a.type for a in config.accounts.accounts}
    stmt_map = {s.statement_id: s for s in statements}
    seen_link_stmts: set[str] = set()
    for plink in config.overrides.statement_payment_links:
        if plink.statement_id in seen_link_stmts:
            errors.append(f"config/overrides.yaml: duplicate statement_payment_links entry for {plink.statement_id!r}")
        seen_link_stmts.add(plink.statement_id)
        stmt_opt = stmt_map.get(plink.statement_id)
        if stmt_opt is None:
            errors.append(
                f"config/overrides.yaml (payment link {plink.statement_id!r}): "
                "statement_id not found in ledger/caspar.db"
            )
            continue
        if account_types.get(stmt_opt.account_id) != AccountType.CREDIT_CARD:
            errors.append(
                f"config/overrides.yaml (payment link {plink.statement_id!r}): account {stmt_opt.account_id!r} "
                "is not a credit_card account"
            )
        linked_set = set(plink.txn_ids)
        for tid in plink.txn_ids:
            txn_opt = txn_map.get(tid)
            if txn_opt is None:
                errors.append(
                    f"config/overrides.yaml (payment link {plink.statement_id!r}): txn_id {tid!r} "
                    "not found in ledger/caspar.db"
                )
            elif txn_opt.transfer_pair_id is not None and txn_opt.transfer_pair_id in linked_set:
                errors.append(
                    f"config/overrides.yaml (payment link {plink.statement_id!r}): cannot link both legs "
                    f"of the same transfer ({tid!r} and {txn_opt.transfer_pair_id!r})"
                )

    required_fx: dict[str, date | None] = {}

    def _require_fx(cur: str, req_date: date | None) -> None:
        if cur == USD:
            return
        if cur not in required_fx:
            required_fx[cur] = req_date
        else:
            existing = required_fx[cur]
            if req_date is not None and (existing is None or req_date < existing):
                required_fx[cur] = req_date

    for acct in config.accounts.accounts:
        _require_fx(acct.currency, None)
    for entry in (*config.assets_liabilities.assets, *config.assets_liabilities.liabilities):
        for val in entry.valuations:
            _require_fx(entry.currency, val.as_of_date)
    for stmt in statements:
        _require_fx(stmt.currency, stmt.period_end)
    for bal in balances:
        _require_fx(bal.currency, bal.as_of_date)
    for hold in holdings:
        _require_fx(hold.currency, hold.as_of_date)
    for txn in transactions:
        if txn.settled_usd_amount is None:
            _require_fx(txn.currency, txn.posted_date)

    for cur_code in sorted(required_fx):
        matching_dates = [
            r.rate_date
            for r in config.fx_rates.fx_rates
            if (r.from_currency == cur_code and r.to_currency == USD)
            or (r.from_currency == USD and r.to_currency == cur_code)
        ]
        if not matching_dates:
            errors.append(f"config/fx_rates.yaml: missing USD FX rate pair for currency {cur_code!r}")
        else:
            earliest_needed = required_fx[cur_code]
            if earliest_needed is not None and min(matching_dates) > earliest_needed:
                errors.append(
                    f"config/fx_rates.yaml: missing USD FX rate for currency {cur_code!r} "
                    f"on or before {earliest_needed.isoformat()}"
                )
