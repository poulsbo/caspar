"""Workspace resolution (~/.config/caspar.yaml), initialization, YAML I/O, and validation."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final, assert_type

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
    RulesConfig,
    UserPointerConfig,
    WorkspaceConfig,
)
from caspar.storage import LedgerStore

DEFAULT_CATEGORIES: Final[tuple[Category, ...]] = (
    Category(category_id="income", name="Income", kind=CategoryKind.INCOME, is_system_default=True),
    Category(category_id="housing", name="Housing", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(
        category_id="groceries",
        name="Groceries",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="dining",
        name="Dining & Coffee",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="utilities",
        name="Utilities & Bills",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="transportation",
        name="Transportation",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="healthcare",
        name="Healthcare",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="childcare",
        name="Childcare & Education",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="shopping",
        name="Shopping",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(category_id="travel", name="Travel", kind=CategoryKind.EXPENSE, is_system_default=True),
    Category(
        category_id="entertainment",
        name="Entertainment & Subscriptions",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="giving",
        name="Giving/Gifts",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
    Category(
        category_id="uncategorized",
        name="Uncategorized",
        kind=CategoryKind.EXPENSE,
        is_system_default=True,
    ),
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


def load_user_pointer_config(config_file: Path | None = None) -> UserPointerConfig | None:
    """Load and strictly validate ~/.config/caspar.yaml if present."""
    path = config_file if config_file is not None else user_config_path()
    if not path.exists():
        return None
    raw = _read_yaml_raw(path)
    try:
        parsed = UserPointerConfig.model_validate(raw)
    except PydanticValidationError as exc:
        raise CasparUsageError(f"Invalid user config {path}: {exc}") from exc
    return assert_type(parsed, UserPointerConfig)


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
        raw_path = Path(pointer.data_dir).expanduser()
        if not raw_path.is_absolute():
            raw_path = (cfg_file.parent / raw_path).resolve()
        return raw_path.resolve()

    raise CasparUsageError(
        "No Caspar workspace configured. Run `caspar init <data-dir>` or set "
        f"`data_dir` in {cfg_file} (or pass --data-dir / CASPAR_DATA_DIR)."
    )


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


def _serialize_for_yaml(value: object) -> object:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f") if value != Decimal("0") else "0"
    if isinstance(value, dict):
        return {str(k): _serialize_for_yaml(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_serialize_for_yaml(item) for item in value]
    return value


def write_yaml_atomic(path: Path, model: BaseModel) -> None:
    """Serialize a Pydantic model to clean UTF-8 YAML atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped: object = model.model_dump(mode="json", exclude_none=True)
    text = yaml.safe_dump(
        _serialize_for_yaml(dumped),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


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
    force: bool = False,
    set_default: bool = False,
) -> tuple[list[Path], list[Path], bool]:
    """Initialize a Caspar workspace and optionally update ~/.config/caspar.yaml."""
    root = data_dir.expanduser().resolve()
    subdirs = (
        root / "config" / "csv_profiles",
        root / "inbox",
        root / "archive",
        root / "ledger",
        root / "ai_jobs" / "outbox",
        root / "ai_jobs" / "inbox",
        root / "ai_jobs" / ".redaction_maps",
        root / "reports",
    )
    for subdir in subdirs:
        subdir.mkdir(parents=True, exist_ok=True)

    created: list[Path] = []
    skipped: list[Path] = []

    starter_files: tuple[tuple[Path, BaseModel], ...] = (
        (
            root / "config" / "household.yaml",
            HouseholdConfig(
                reporting_currency="USD",
                members=[HouseholdMember(member_id="primary", name="Primary Member", role=MemberRole.ADULT)],
            ),
        ),
        (root / "config" / "accounts.yaml", AccountsConfig(accounts=[])),
        (
            root / "config" / "assets_liabilities.yaml",
            AssetsLiabilitiesConfig(assets=[], liabilities=[]),
        ),
        (
            root / "config" / "categories.yaml",
            CategoriesConfig(categories=list(DEFAULT_CATEGORIES)),
        ),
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
        write_yaml_atomic(cfg_file, UserPointerConfig(data_dir=str(root)))
        wrote_user_cfg = True

    return created, skipped, wrote_user_cfg


def load_workspace_config(data_dir: Path) -> WorkspaceConfig:
    """Load and validate all human-owned YAML files from config/."""
    cfg = data_dir / "config"
    if not cfg.is_dir():
        raise CasparUsageError(f"Not a Caspar workspace (missing config/ directory): {data_dir}")

    household = _load_model(cfg / "household.yaml", HouseholdConfig)
    accounts = _load_model(cfg / "accounts.yaml", AccountsConfig)
    assets_liabilities = _load_model(cfg / "assets_liabilities.yaml", AssetsLiabilitiesConfig)
    categories = _load_model(cfg / "categories.yaml", CategoriesConfig)
    rules = _load_model(cfg / "rules.yaml", RulesConfig)
    overrides = _load_model(cfg / "overrides.yaml", OverridesConfig)
    life_events = _load_model(cfg / "life_events.yaml", LifeEventsConfig)
    fx_rates = _load_model(cfg / "fx_rates.yaml", FxRatesConfig)

    profiles_dir = cfg / "csv_profiles"
    profiles: list[CsvProfile] = []
    if profiles_dir.is_dir():
        for prof_path in sorted(profiles_dir.glob("*.yaml")):
            profiles.append(_load_model(prof_path, CsvProfile))

    result = WorkspaceConfig(
        household=household,
        accounts=accounts,
        assets_liabilities=assets_liabilities,
        categories=categories,
        rules=rules,
        overrides=overrides,
        life_events=life_events,
        fx_rates=fx_rates,
        csv_profiles=profiles,
    )
    return assert_type(result, WorkspaceConfig)


def validate_workspace(data_dir: Path) -> list[str]:
    """Validate all YAML configs, SQLite ledger integrity, and cross-store references."""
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

    # Unique member IDs
    member_ids: set[str] = set()
    for member in config.household.members:
        if member.member_id in member_ids:
            errors.append(f"config/household.yaml: duplicate member_id {member.member_id!r}")
        member_ids.add(member.member_id)

    # Categories invariants
    category_map: dict[str, Category] = {}
    for cat in config.categories.categories:
        if cat.category_id in category_map:
            errors.append(f"config/categories.yaml: duplicate category_id {cat.category_id!r}")
        category_map[cat.category_id] = cat
    for req_cat in sorted(REQUIRED_SYSTEM_CATEGORIES):
        if req_cat not in category_map:
            errors.append(f"config/categories.yaml: missing required system category {req_cat!r}")

    # Accounts invariants
    account_ids: set[str] = set()
    account_currencies: dict[str, str] = {}
    for acct in config.accounts.accounts:
        if acct.account_id in account_ids:
            errors.append(f"config/accounts.yaml: duplicate account_id {acct.account_id!r}")
        account_ids.add(acct.account_id)
        account_currencies[acct.account_id] = acct.currency
        for owner_id in acct.ownership:
            if owner_id not in member_ids:
                errors.append(f"config/accounts.yaml ({acct.account_id}): unknown member_id {owner_id!r} in ownership")
        if acct.default_member_attribution != "shared" and acct.default_member_attribution not in member_ids:
            errors.append(
                f"config/accounts.yaml ({acct.account_id}): invalid default_member_attribution "
                f"{acct.default_member_attribution!r}"
            )

    # Virtual Assets & Liabilities invariants
    virtual_ids: set[str] = set()
    for asset in config.assets_liabilities.assets:
        if asset.entry_id in virtual_ids:
            errors.append(f"config/assets_liabilities.yaml: duplicate virtual entry_id {asset.entry_id!r}")
        virtual_ids.add(asset.entry_id)
        for owner_id in asset.ownership:
            if owner_id not in member_ids:
                errors.append(f"config/assets_liabilities.yaml ({asset.entry_id}): unknown owner {owner_id!r}")
    for liab in config.assets_liabilities.liabilities:
        if liab.entry_id in virtual_ids:
            errors.append(f"config/assets_liabilities.yaml: duplicate virtual entry_id {liab.entry_id!r}")
        virtual_ids.add(liab.entry_id)
        for owner_id in liab.ownership:
            if owner_id not in member_ids:
                errors.append(f"config/assets_liabilities.yaml ({liab.entry_id}): unknown owner {owner_id!r}")

    # CSV profile account references & duplicate profile_ids
    profile_ids: set[str] = set()
    for profile in config.csv_profiles:
        if profile.profile_id in profile_ids:
            errors.append(f"config/csv_profiles: duplicate profile_id {profile.profile_id!r}")
        profile_ids.add(profile.profile_id)
        if profile.account_id is not None and profile.account_id not in account_ids:
            errors.append(f"config/csv_profiles/{profile.profile_id}.yaml: unknown account_id {profile.account_id!r}")

    # Life events
    event_ids: set[str] = set()
    for ev in config.life_events.life_events:
        if ev.event_id in event_ids:
            errors.append(f"config/life_events.yaml: duplicate event_id {ev.event_id!r}")
        event_ids.add(ev.event_id)
        for v_id in ev.virtual_entry_ids:
            if v_id not in virtual_ids:
                errors.append(f"config/life_events.yaml ({ev.event_id}): unknown virtual_entry_id {v_id!r}")
        for a_id in ev.account_ids:
            if a_id not in account_ids:
                errors.append(f"config/life_events.yaml ({ev.event_id}): unknown account_id {a_id!r}")

    for asset in config.assets_liabilities.assets:
        if asset.life_event_id is not None and asset.life_event_id not in event_ids:
            errors.append(
                f"config/assets_liabilities.yaml ({asset.entry_id}): unknown life_event_id {asset.life_event_id!r}"
            )
    for liab in config.assets_liabilities.liabilities:
        if liab.life_event_id is not None and liab.life_event_id not in event_ids:
            errors.append(
                f"config/assets_liabilities.yaml ({liab.entry_id}): unknown life_event_id {liab.life_event_id!r}"
            )

    # Rules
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

    # SQLite ledger checks + cross-store referential integrity
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    if not store.db_path.exists():
        errors.append(f"Missing ledger database: {store.db_path}")
        return errors

    errors.extend(store.check_integrity())
    statements = store.get_statements()
    balances = store.get_balances()
    holdings = store.get_holdings()
    transactions = store.get_transactions()

    for stmt in statements:
        if stmt.account_id not in account_ids:
            errors.append(f"ledger/caspar.db (statement {stmt.statement_id}): unknown account_id {stmt.account_id!r}")

    for bal in balances:
        if bal.account_id not in account_ids:
            errors.append(f"ledger/caspar.db (balance {bal.snapshot_id}): unknown account_id {bal.account_id!r}")
        elif bal.currency != account_currencies[bal.account_id]:
            errors.append(
                f"ledger/caspar.db (balance {bal.snapshot_id}): currency {bal.currency!r} does not "
                f"match account currency {account_currencies[bal.account_id]!r}"
            )

    for hold in holdings:
        if hold.account_id not in account_ids:
            errors.append(f"ledger/caspar.db (holding {hold.holding_id}): unknown account_id {hold.account_id!r}")

    txn_map = {t.txn_id: t for t in transactions}
    for txn in transactions:
        if txn.account_id not in account_ids:
            errors.append(f"ledger/caspar.db (txn {txn.txn_id}): unknown account_id {txn.account_id!r}")
        if txn.auto_category_id is not None and txn.auto_category_id not in category_map:
            errors.append(f"ledger/caspar.db (txn {txn.txn_id}): unknown auto_category_id {txn.auto_category_id!r}")
        if txn.ai_category_id is not None and txn.ai_category_id not in category_map:
            errors.append(f"ledger/caspar.db (txn {txn.txn_id}): unknown ai_category_id {txn.ai_category_id!r}")

    # Overrides cross-store validation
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

    # Manual credit-card statement payment links cross-store validation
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

    # Check non-USD FX coverage for existing snapshots/txns/virtual entries
    non_usd_dates: list[tuple[str, object]] = []
    for bal in balances:
        if bal.currency != USD:
            non_usd_dates.append((bal.currency, bal.as_of_date))
    for asset in config.assets_liabilities.assets:
        if asset.currency != USD:
            for val in asset.valuations:
                non_usd_dates.append((asset.currency, val.as_of_date))
    for liab in config.assets_liabilities.liabilities:
        if liab.currency != USD:
            for val in liab.valuations:
                non_usd_dates.append((liab.currency, val.as_of_date))
    for cur_code, _ in non_usd_dates:
        has_pair = any(
            (r.from_currency == cur_code and r.to_currency == USD)
            or (r.from_currency == USD and r.to_currency == cur_code)
            for r in config.fx_rates.fx_rates
        )
        if not has_pair:
            errors.append(f"config/fx_rates.yaml: missing USD FX rate pair for currency {cur_code!r}")
            break

    return errors


def utc_now() -> datetime:
    """Return current UTC timestamp truncated to seconds."""
    return datetime.now(tz=UTC).replace(microsecond=0)
