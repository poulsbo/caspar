"""Deterministic Net Worth, Holdings Rollup, Cash Flow, and Category Behavior (Median +/- MAD)."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median
from typing import TYPE_CHECKING, Final, Literal, assert_never

from caspar.models import (
    CC_PAYMENT_WINDOW_DAYS,
    LOW_CONFIDENCE_THRESHOLD,
    STALE_STATEMENT_DAYS,
    STALE_VALUATION_DAYS,
    AccountType,
    BalanceSnapshot,
    BalanceSource,
    BehaviorStatus,
    CasparError,
    CategoryKind,
    ClassificationOrigin,
    HoldingSnapshot,
    ReconciliationStatus,
    StatementPaymentLinkRecord,
    StatementPaymentLinkSource,
    StatementPaymentStatus,
    StatementRecord,
    TransactionRecord,
    WorkspaceConfig,
)
from caspar.reconcile import (
    BANK_RECON_TOLERANCE,
    FUNDING_ACCOUNT_TYPES,
    build_life_event_txn_index,
    convert_to_usd,
    detect_likely_cc_payment_targets,
    find_post_close_credit_adjustment,
    get_fx_rate_to_usd,
    resolve_effective_classification,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MAD_MIN_HALF_BAND: Final[Decimal] = Decimal("25.00")
MAD_REL_FLOOR: Final[Decimal] = Decimal("0.15")
MAD_MULTIPLIER: Final[Decimal] = Decimal("2")
MIN_HISTORY_MONTHS: Final[int] = 3
MAX_HISTORY_MONTHS: Final[int] = 6


@dataclass(frozen=True, slots=True)
class AccountBalanceRow:
    name: str
    institution: str
    account_type: AccountType
    ownership_label: str
    native_balance: Decimal
    currency: str
    usd_balance: Decimal
    as_of_date: date | None
    is_stale: bool
    status_label: str


@dataclass(frozen=True, slots=True)
class VirtualEntryRow:
    virtual_account: Literal["Assets", "Liabilities"]
    entry_id: str
    name: str
    category: str
    ownership_label: str
    native_value: Decimal
    currency: str
    usd_value: Decimal
    as_of_date: date
    is_stale: bool


@dataclass(frozen=True, slots=True)
class _NetWorthCore:
    liquid_cash: Decimal
    taxable_investments: Decimal
    retirement: Decimal
    real_manual_assets: Decimal
    liabilities: Decimal
    gross_assets: Decimal
    net_worth: Decimal
    financial_accounts: tuple[AccountBalanceRow, ...]
    virtual_entries: tuple[VirtualEntryRow, ...]
    virtual_assets_total: Decimal
    virtual_liabilities_total: Decimal


@dataclass(frozen=True, slots=True)
class _ResolvedCashFlowTxn:
    usd_amount: Decimal
    category_id: str
    is_one_off: bool


@dataclass(frozen=True, slots=True)
class NetWorthSummary:
    liquid_cash: Decimal
    taxable_investments: Decimal
    retirement: Decimal
    real_manual_assets: Decimal
    liabilities: Decimal
    gross_assets: Decimal
    net_worth: Decimal
    mom_delta: Decimal | None
    mom_pct: Decimal | None
    financial_accounts: tuple[AccountBalanceRow, ...]
    virtual_entries: tuple[VirtualEntryRow, ...]
    virtual_assets_total: Decimal
    virtual_liabilities_total: Decimal


@dataclass(frozen=True, slots=True)
class HoldingRollupRow:
    symbol: str
    name: str
    asset_class: str
    quantity: Decimal
    usd_value: Decimal
    portfolio_pct: Decimal
    accounts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HoldingsRollupSummary:
    rows: tuple[HoldingRollupRow, ...]
    total_usd: Decimal
    invested_balance_usd: Decimal
    reconciliation_delta_usd: Decimal | None
    latest_as_of_date: date | None
    is_historical_mismatch: bool


@dataclass(frozen=True, slots=True)
class CategoryEvidenceItem:
    txn_id: str
    posted_date: date
    merchant: str
    account_name: str
    native_amount: Decimal
    currency: str
    usd_amount: Decimal
    origin: ClassificationOrigin
    ai_confidence: Decimal | None


@dataclass(frozen=True, slots=True)
class CategoryBehaviorRow:
    category_id: str
    category_name: str
    current_spend: Decimal
    band_low: Decimal | None
    band_high: Decimal | None
    status: BehaviorStatus
    excluded_one_off_total: Decimal
    evidence: tuple[CategoryEvidenceItem, ...]


@dataclass(frozen=True, slots=True)
class MonthlyCashFlowPoint:
    month: str
    inflows: Decimal
    outflows: Decimal
    savings_contributions: Decimal
    net_cash_flow: Decimal
    savings_rate: Decimal | None
    excluded_one_offs: Decimal


@dataclass(frozen=True, slots=True)
class CashFlowSummary:
    current: MonthlyCashFlowPoint
    trend: tuple[MonthlyCashFlowPoint, ...]
    categories: tuple[CategoryBehaviorRow, ...]
    coverage_notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CreditCardPaymentRow:
    statement_id: str
    account_name: str
    period_end: date
    currency: str
    statement_balance: Decimal
    linked_paid_amount: Decimal
    delta: Decimal
    status: StatementPaymentStatus
    link_source: StatementPaymentLinkSource | None
    linked_txn_ids: tuple[str, ...]
    notes: str | None


@dataclass(frozen=True, slots=True)
class UnlinkedCreditCardPaymentItem:
    txn_id: str
    posted_date: date
    funding_account_name: str
    merchant: str
    native_amount: Decimal
    currency: str
    usd_amount: Decimal
    suspected_cards: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NeedsAttentionSummary:
    unverified_statements: tuple[StatementRecord, ...]
    low_confidence_txns: tuple[CategoryEvidenceItem, ...]
    uncategorized_txns: tuple[CategoryEvidenceItem, ...]
    unmatched_cc_payments: tuple[CreditCardPaymentRow, ...] = ()
    unlinked_cc_payments: tuple[UnlinkedCreditCardPaymentItem, ...] = ()


def end_of_month(month: str) -> date:
    year_str, mon_str = month.split("-")
    year = int(year_str)
    mon = int(mon_str)
    last_day = calendar.monthrange(year, mon)[1]
    return date(year, mon, last_day)


def shift_month(month: str, delta_months: int) -> str:
    year_str, mon_str = month.split("-")
    total = int(year_str) * 12 + (int(mon_str) - 1) + delta_months
    new_year, zero_mon = divmod(total, 12)
    return f"{new_year:04d}-{zero_mon + 1:02d}"


def resolve_latest_month(
    config: WorkspaceConfig,
    balances: Sequence[BalanceSnapshot],
    transactions: Sequence[TransactionRecord],
) -> str:
    months: list[str] = []
    for bal in balances:
        months.append(bal.as_of_date.strftime("%Y-%m"))
    for txn in transactions:
        months.append(txn.posted_date.strftime("%Y-%m"))
    for asset in config.assets_liabilities.assets:
        for val in asset.valuations:
            months.append(val.as_of_date.strftime("%Y-%m"))
    for liab in config.assets_liabilities.liabilities:
        for val in liab.valuations:
            months.append(val.as_of_date.strftime("%Y-%m"))
    if not months:
        return date.today().strftime("%Y-%m")
    return max(months)


def _scope_weight(ownership: Mapping[str, Decimal], scope: str) -> Decimal:
    if scope == "everyone":
        return Decimal("1")
    if scope == "shared":
        return Decimal("1") if len(ownership) > 1 else Decimal("0")
    return ownership.get(scope, Decimal("0"))


def _format_ownership(ownership: Mapping[str, Decimal], member_names: Mapping[str, str]) -> str:
    if len(ownership) == 1:
        only_id = next(iter(ownership))
        return member_names.get(only_id, only_id)
    parts = [
        f"{member_names.get(mid, mid)} {int((w * Decimal('100')).to_integral_value())}%"
        for mid, w in sorted(ownership.items())
    ]
    return "Shared (" + ", ".join(parts) + ")"


def _compute_net_worth_for_month_core(
    month: str,
    scope: str,
    config: WorkspaceConfig,
    balances: Sequence[BalanceSnapshot],
    statements_by_id: Mapping[str, StatementRecord],
) -> _NetWorthCore:
    cutoff = end_of_month(month)
    member_names = {m.member_id: m.name for m in config.household.members}

    liquid_cash = Decimal("0")
    taxable_investments = Decimal("0")
    retirement = Decimal("0")
    real_manual_assets = Decimal("0")
    liabilities = Decimal("0")

    account_rows: list[AccountBalanceRow] = []
    for acct in sorted(config.accounts.accounts, key=lambda a: a.account_id):
        if not acct.active:
            continue
        weight = _scope_weight(acct.ownership, scope)
        if weight == Decimal("0"):
            continue
        snaps = [b for b in balances if b.account_id == acct.account_id and b.as_of_date <= cutoff]
        if snaps:
            latest = max(snaps, key=lambda b: (b.as_of_date, b.snapshot_id))
            native_bal = latest.balance * weight
            usd_bal = convert_to_usd(
                native_bal,
                latest.currency,
                latest.as_of_date,
                config.fx_rates.fx_rates,
            )
            as_of = latest.as_of_date
            age_days = (cutoff - latest.as_of_date).days
            if latest.source == BalanceSource.MANUAL:
                is_stale = age_days > STALE_VALUATION_DAYS
                status_label = f"Stale >{STALE_VALUATION_DAYS}d" if is_stale else "Manual"
            else:
                if latest.statement_id is not None and latest.statement_id in statements_by_id:
                    st = statements_by_id[latest.statement_id].reconciliation_status
                    base_label = "Verified" if st == ReconciliationStatus.VERIFIED else st.value.title()
                else:
                    base_label = "Statement"
                if age_days > STALE_STATEMENT_DAYS:
                    is_stale = True
                    status_label = f"Stale >{STALE_STATEMENT_DAYS}d"
                elif latest.as_of_date.strftime("%Y-%m") < month:
                    is_stale = False
                    status_label = f"{base_label} (Prior Month)"
                else:
                    is_stale = False
                    status_label = base_label
        else:
            native_bal = Decimal("0")
            usd_bal = Decimal("0")
            as_of = None
            is_stale = False
            status_label = "No Snapshot"

        match acct.type:
            case AccountType.CHECKING | AccountType.SAVINGS:
                liquid_cash += usd_bal
            case AccountType.BROKERAGE:
                taxable_investments += usd_bal
            case AccountType.RETIREMENT:
                retirement += usd_bal
            case AccountType.CREDIT_CARD | AccountType.LOAN:
                liabilities += usd_bal
            case _ as unreachable:
                assert_never(unreachable)

        account_rows.append(
            AccountBalanceRow(
                name=acct.name,
                institution=acct.institution,
                account_type=acct.type,
                ownership_label=_format_ownership(acct.ownership, member_names),
                native_balance=native_bal,
                currency=acct.currency,
                usd_balance=usd_bal,
                as_of_date=as_of,
                is_stale=is_stale,
                status_label=status_label,
            )
        )

    virtual_rows: list[VirtualEntryRow] = []
    virtual_assets_total = Decimal("0")
    virtual_liabilities_total = Decimal("0")

    for asset in sorted(config.assets_liabilities.assets, key=lambda a: a.entry_id):
        if not asset.active:
            continue
        weight = _scope_weight(asset.ownership, scope)
        if weight == Decimal("0"):
            continue
        eligible = [v for v in asset.valuations if v.as_of_date <= cutoff]
        if not eligible:
            continue
        latest_val = max(eligible, key=lambda v: v.as_of_date)
        native_v = latest_val.value * weight
        usd_v = convert_to_usd(
            native_v,
            asset.currency,
            latest_val.as_of_date,
            config.fx_rates.fx_rates,
        )
        is_stale = (cutoff - latest_val.as_of_date).days > STALE_VALUATION_DAYS
        real_manual_assets += usd_v
        virtual_assets_total += usd_v
        virtual_rows.append(
            VirtualEntryRow(
                virtual_account="Assets",
                entry_id=asset.entry_id,
                name=asset.name,
                category=asset.category.value,
                ownership_label=_format_ownership(asset.ownership, member_names),
                native_value=native_v,
                currency=asset.currency,
                usd_value=usd_v,
                as_of_date=latest_val.as_of_date,
                is_stale=is_stale,
            )
        )

    for liab in sorted(config.assets_liabilities.liabilities, key=lambda x: x.entry_id):
        if not liab.active:
            continue
        weight = _scope_weight(liab.ownership, scope)
        if weight == Decimal("0"):
            continue
        eligible = [v for v in liab.valuations if v.as_of_date <= cutoff]
        if not eligible:
            continue
        latest_val = max(eligible, key=lambda v: v.as_of_date)
        native_v = latest_val.value * weight
        usd_v = convert_to_usd(
            native_v,
            liab.currency,
            latest_val.as_of_date,
            config.fx_rates.fx_rates,
        )
        is_stale = (cutoff - latest_val.as_of_date).days > STALE_VALUATION_DAYS
        liabilities += usd_v
        virtual_liabilities_total += usd_v
        virtual_rows.append(
            VirtualEntryRow(
                virtual_account="Liabilities",
                entry_id=liab.entry_id,
                name=liab.name,
                category=liab.category.value,
                ownership_label=_format_ownership(liab.ownership, member_names),
                native_value=native_v,
                currency=liab.currency,
                usd_value=usd_v,
                as_of_date=latest_val.as_of_date,
                is_stale=is_stale,
            )
        )

    gross_assets = liquid_cash + taxable_investments + retirement + real_manual_assets
    net_worth = gross_assets + liabilities
    return _NetWorthCore(
        liquid_cash=liquid_cash,
        taxable_investments=taxable_investments,
        retirement=retirement,
        real_manual_assets=real_manual_assets,
        liabilities=liabilities,
        gross_assets=gross_assets,
        net_worth=net_worth,
        financial_accounts=tuple(account_rows),
        virtual_entries=tuple(virtual_rows),
        virtual_assets_total=virtual_assets_total,
        virtual_liabilities_total=virtual_liabilities_total,
    )


def compute_net_worth(
    month: str,
    scope: str,
    config: WorkspaceConfig,
    balances: Sequence[BalanceSnapshot],
    statements: Sequence[StatementRecord],
) -> NetWorthSummary:
    """Compute Net Worth, liquidity tiers, virtual Assets/Liabilities, and MoM deltas."""
    _validate_scope(scope, config)
    statements_by_id = {s.statement_id: s for s in statements}
    core = _compute_net_worth_for_month_core(month, scope, config, balances, statements_by_id)

    prev_month = shift_month(month, -1)
    prev_cutoff = end_of_month(prev_month)
    has_prior_data = (
        any(b.as_of_date <= prev_cutoff for b in balances)
        or any(v.as_of_date <= prev_cutoff for a in config.assets_liabilities.assets for v in a.valuations)
        or any(v.as_of_date <= prev_cutoff for x in config.assets_liabilities.liabilities for v in x.valuations)
    )

    mom_delta: Decimal | None = None
    mom_pct: Decimal | None = None
    if has_prior_data:
        prev_core = _compute_net_worth_for_month_core(prev_month, scope, config, balances, statements_by_id)
        mom_delta = core.net_worth - prev_core.net_worth
        if prev_core.net_worth != Decimal("0"):
            mom_pct = (mom_delta / abs(prev_core.net_worth)) * Decimal("100")

    return NetWorthSummary(
        liquid_cash=core.liquid_cash,
        taxable_investments=core.taxable_investments,
        retirement=core.retirement,
        real_manual_assets=core.real_manual_assets,
        liabilities=core.liabilities,
        gross_assets=core.gross_assets,
        net_worth=core.net_worth,
        mom_delta=mom_delta,
        mom_pct=mom_pct,
        financial_accounts=core.financial_accounts,
        virtual_entries=core.virtual_entries,
        virtual_assets_total=core.virtual_assets_total,
        virtual_liabilities_total=core.virtual_liabilities_total,
    )


def compute_holdings_rollup(
    month: str,
    scope: str,
    config: WorkspaceConfig,
    holdings: Sequence[HoldingSnapshot],
    net_worth: NetWorthSummary,
) -> HoldingsRollupSummary:
    """Roll up cross-brokerage holdings by symbol using statement-authoritative market values."""
    _validate_scope(scope, config)
    cutoff = end_of_month(month)
    invested_balance = net_worth.taxable_investments + net_worth.retirement

    grouped_qty: dict[str, Decimal] = {}
    grouped_val: dict[str, Decimal] = {}
    grouped_name: dict[str, str] = {}
    grouped_class: dict[str, str] = {}
    grouped_accts: dict[str, set[str]] = {}
    snapshot_dates: list[date] = []

    for acct in config.accounts.accounts:
        if not acct.active or acct.type not in (AccountType.BROKERAGE, AccountType.RETIREMENT):
            continue
        weight = _scope_weight(acct.ownership, scope)
        if weight == Decimal("0"):
            continue
        acct_holdings = [h for h in holdings if h.account_id == acct.account_id and h.as_of_date <= cutoff]
        if not acct_holdings:
            continue
        latest_date = max(h.as_of_date for h in acct_holdings)
        snapshot_dates.append(latest_date)
        for hold in acct_holdings:
            if hold.as_of_date != latest_date:
                continue
            sym = hold.symbol.upper()
            w_qty = hold.quantity * weight
            w_mv_usd = convert_to_usd(
                hold.market_value * weight,
                hold.currency,
                hold.as_of_date,
                config.fx_rates.fx_rates,
            )
            grouped_qty[sym] = grouped_qty.get(sym, Decimal("0")) + w_qty
            grouped_val[sym] = grouped_val.get(sym, Decimal("0")) + w_mv_usd
            grouped_name.setdefault(sym, hold.name)
            grouped_class.setdefault(sym, hold.asset_class.value)
            grouped_accts.setdefault(sym, set()).add(acct.name)

    total_usd = sum(grouped_val.values(), Decimal("0"))
    rows: list[HoldingRollupRow] = []
    for sym in sorted(grouped_val.keys(), key=lambda s: (-grouped_val[s], s)):
        val = grouped_val[sym]
        pct = (val / total_usd * Decimal("100")) if total_usd > Decimal("0") else Decimal("0")
        rows.append(
            HoldingRollupRow(
                symbol=sym,
                name=grouped_name[sym],
                asset_class=grouped_class[sym],
                quantity=grouped_qty[sym],
                usd_value=val,
                portfolio_pct=pct,
                accounts=tuple(sorted(grouped_accts[sym])),
            )
        )

    latest_as_of = max(snapshot_dates) if snapshot_dates else None
    all_in_target_month = bool(snapshot_dates) and all(d.strftime("%Y-%m") == month for d in snapshot_dates)
    recon_delta = (total_usd - invested_balance) if all_in_target_month else None
    is_hist_mismatch = bool(snapshot_dates) and not all_in_target_month

    return HoldingsRollupSummary(
        rows=tuple(rows),
        total_usd=total_usd,
        invested_balance_usd=invested_balance,
        reconciliation_delta_usd=recon_delta,
        latest_as_of_date=latest_as_of,
        is_historical_mismatch=is_hist_mismatch,
    )


def _txn_member_weight(
    member_ids: Literal["shared"] | tuple[str, ...],
    scope: str,
) -> Decimal:
    if scope == "everyone":
        return Decimal("1")
    if scope == "shared":
        return Decimal("1") if member_ids == "shared" else Decimal("0")
    if member_ids == "shared":
        return Decimal("0")
    if scope in member_ids:
        return Decimal("1") / Decimal(len(member_ids))
    return Decimal("0")


def compute_cash_flow(
    month: str,
    scope: str,
    include_one_offs: bool,
    config: WorkspaceConfig,
    transactions: Sequence[TransactionRecord],
    statements: Sequence[StatementRecord] = (),
) -> CashFlowSummary:
    """Compute monthly cash flow, trend table, coverage notes, and anomalies-first Category Behavior."""
    _validate_scope(scope, config)
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)
    categories_by_id = {c.category_id: c for c in config.categories.categories}
    accounts_by_id = {a.account_id: a for a in config.accounts.accounts}

    # Pre-resolve every transaction once
    resolved_by_month: dict[str, list[_ResolvedCashFlowTxn]] = {}
    excluded_by_month_cat: dict[tuple[str, str], Decimal] = {}
    excluded_total_by_month: dict[str, Decimal] = {}
    evidence_by_cat: dict[str, list[CategoryEvidenceItem]] = {}

    for txn in transactions:
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        if eff.is_internal_transfer:
            continue
        weight = _txn_member_weight(eff.member_ids, scope)
        if weight == Decimal("0"):
            continue
        m_key = txn.posted_date.strftime("%Y-%m")
        usd_amt = (
            convert_to_usd(
                txn.amount,
                txn.currency,
                txn.posted_date,
                config.fx_rates.fx_rates,
                settled_usd_amount=txn.settled_usd_amount,
            )
            * weight
        )
        if eff.is_one_off and not include_one_offs:
            excluded_total_by_month[m_key] = excluded_total_by_month.get(m_key, Decimal("0")) + abs(usd_amt)
            if usd_amt < Decimal("0"):
                excluded_by_month_cat[(m_key, eff.category_id)] = excluded_by_month_cat.get(
                    (m_key, eff.category_id), Decimal("0")
                ) + abs(usd_amt)
            continue

        resolved_by_month.setdefault(m_key, []).append(
            _ResolvedCashFlowTxn(usd_amount=usd_amt, category_id=eff.category_id, is_one_off=eff.is_one_off)
        )
        if m_key == month:
            acct_name = accounts_by_id[txn.account_id].name
            evidence_by_cat.setdefault(eff.category_id, []).append(
                CategoryEvidenceItem(
                    txn_id=txn.txn_id,
                    posted_date=txn.posted_date,
                    merchant=txn.normalized_merchant,
                    account_name=acct_name,
                    native_amount=txn.amount * weight,
                    currency=txn.currency,
                    usd_amount=usd_amt,
                    origin=eff.origin,
                    ai_confidence=txn.ai_confidence,
                )
            )

    def _point_for_month(m_key: str) -> MonthlyCashFlowPoint:
        inflows = Decimal("0")
        outflows = Decimal("0")
        savings_contrib = Decimal("0")
        for item in resolved_by_month.get(m_key, []):
            usd_amt = item.usd_amount
            cat_id = item.category_id
            if cat_id == "uncategorized":
                if usd_amt > Decimal("0"):
                    inflows += usd_amt
                else:
                    outflows += -usd_amt
                continue
            cat = categories_by_id.get(cat_id)
            kind = cat.kind if cat is not None else CategoryKind.EXPENSE
            if kind == CategoryKind.INCOME:
                inflows += usd_amt
            elif kind == CategoryKind.EXPENSE:
                outflows += -usd_amt  # outflows negative -> positive spend; refunds reduce spend
            elif kind == CategoryKind.SAVINGS_INVESTMENT:
                savings_contrib += -usd_amt
        net_cf = inflows - outflows
        rate = (net_cf / inflows * Decimal("100")) if inflows > Decimal("0") else None
        return MonthlyCashFlowPoint(
            month=m_key,
            inflows=inflows,
            outflows=outflows,
            savings_contributions=savings_contrib,
            net_cash_flow=net_cf,
            savings_rate=rate,
            excluded_one_offs=excluded_total_by_month.get(m_key, Decimal("0")),
        )

    current_point = _point_for_month(month)
    # Build up to 8 months trend ending at target month (only months with data or target month)
    candidate_months = [shift_month(month, -offset) for offset in range(7, -1, -1)]
    active_months = [m for m in candidate_months if m in resolved_by_month or m == month]
    trend_points = tuple(_point_for_month(m) for m in active_months)

    # Prior 3..6 completed months for Median +/- MAD baselines (always excluding one-offs)
    prior_months_all = [shift_month(month, -offset) for offset in range(MAX_HISTORY_MONTHS, 0, -1)]
    prior_months_with_data = [m for m in prior_months_all if m in resolved_by_month]

    # Precompute clean historical spend (excluding one-offs even if --include-one-offs was passed)
    hist_spend: dict[tuple[str, str], Decimal] = {}
    for m_key in prior_months_with_data:
        for item in resolved_by_month.get(m_key, []):
            if item.is_one_off:
                continue
            if item.category_id == "uncategorized" and item.usd_amount > Decimal("0"):
                continue
            cat = categories_by_id.get(item.category_id)
            if cat is not None and cat.kind == CategoryKind.EXPENSE:
                hist_spend[(m_key, item.category_id)] = hist_spend.get((m_key, item.category_id), Decimal("0")) + (
                    -item.usd_amount
                )

    current_spend_by_cat: dict[str, Decimal] = {}
    for item in resolved_by_month.get(month, []):
        if item.category_id == "uncategorized" and item.usd_amount > Decimal("0"):
            continue
        cat = categories_by_id.get(item.category_id)
        if cat is not None and cat.kind == CategoryKind.EXPENSE:
            current_spend_by_cat[item.category_id] = current_spend_by_cat.get(item.category_id, Decimal("0")) + (
                -item.usd_amount
            )

    cat_rows: list[CategoryBehaviorRow] = []
    for cat in config.categories.categories:
        if cat.kind != CategoryKind.EXPENSE:
            continue
        cur_spend = current_spend_by_cat.get(cat.category_id, Decimal("0"))
        excl_one_off = excluded_by_month_cat.get((month, cat.category_id), Decimal("0"))
        if (
            cur_spend == Decimal("0")
            and excl_one_off == Decimal("0")
            and not any(
                hist_spend.get((m, cat.category_id), Decimal("0")) != Decimal("0") for m in prior_months_with_data
            )
        ):
            continue

        if len(prior_months_with_data) < MIN_HISTORY_MONTHS:
            status = BehaviorStatus.INSUFFICIENT_HISTORY
            band_low: Decimal | None = None
            band_high: Decimal | None = None
        else:
            series = [hist_spend.get((m, cat.category_id), Decimal("0")) for m in prior_months_with_data]
            median_val = median(series)
            abs_devs = [abs(x - median_val) for x in series]
            mad_val = median(abs_devs)
            half_band = max(
                MAD_MULTIPLIER * mad_val,
                MAD_REL_FLOOR * abs(median_val),
                MAD_MIN_HALF_BAND,
            )
            band_low = max(Decimal("0"), median_val - half_band)
            band_high = median_val + half_band
            if cur_spend > band_high:
                status = BehaviorStatus.ABOVE_BAND
            elif cur_spend < band_low:
                status = BehaviorStatus.BELOW_BAND
            else:
                status = BehaviorStatus.TYPICAL

        ev_list = sorted(
            evidence_by_cat.get(cat.category_id, []),
            key=lambda e: (e.posted_date, e.txn_id),
        )
        cat_rows.append(
            CategoryBehaviorRow(
                category_id=cat.category_id,
                category_name=cat.name,
                current_spend=cur_spend,
                band_low=band_low,
                band_high=band_high,
                status=status,
                excluded_one_off_total=excl_one_off,
                evidence=tuple(ev_list),
            )
        )

    def _cat_sort_key(row: CategoryBehaviorRow) -> tuple[int, Decimal, Decimal, str]:
        match row.status:
            case BehaviorStatus.ABOVE_BAND:
                excess = row.current_spend - (row.band_high or Decimal("0"))
                return (0, -excess, -row.current_spend, row.category_name)
            case BehaviorStatus.BELOW_BAND:
                deficit = (row.band_low or Decimal("0")) - row.current_spend
                return (1, -deficit, -row.current_spend, row.category_name)
            case BehaviorStatus.TYPICAL:
                return (2, Decimal("0"), -row.current_spend, row.category_name)
            case BehaviorStatus.INSUFFICIENT_HISTORY:
                return (3, Decimal("0"), -row.current_spend, row.category_name)
            case _ as unreachable:
                assert_never(unreachable)

    cat_rows.sort(key=_cat_sort_key)

    # Option A statement coverage disclosure: flag active accounts whose latest statement closed before month-end
    cutoff = end_of_month(month)
    stmts_by_acct: dict[str, list[StatementRecord]] = {}
    for stmt in statements:
        stmts_by_acct.setdefault(stmt.account_id, []).append(stmt)

    coverage_notes: list[str] = []
    for acct in sorted(config.accounts.accounts, key=lambda a: a.account_id):
        if not acct.active or _scope_weight(acct.ownership, scope) == Decimal("0"):
            continue
        acct_stmts = stmts_by_acct.get(acct.account_id)
        if not acct_stmts:
            continue
        latest_end = max(s.period_end for s in acct_stmts)
        if latest_end < cutoff:
            coverage_notes.append(f"{acct.name} (through {latest_end.isoformat()})")

    return CashFlowSummary(
        current=current_point,
        trend=trend_points,
        categories=tuple(cat_rows),
        coverage_notes=tuple(coverage_notes),
    )


def compute_credit_card_payments(
    month: str | None,
    scope: str,
    config: WorkspaceConfig,
    statements: Sequence[StatementRecord],
    transactions: Sequence[TransactionRecord],
    payment_links: Sequence[StatementPaymentLinkRecord],
) -> tuple[CreditCardPaymentRow, ...]:
    """Compute credit-card statement-to-payment settlement rows up to end_of_month(month) (or all if month is None)."""
    _validate_scope(scope, config)
    cutoff = end_of_month(month) if month is not None else date.today()
    accounts_by_id = {a.account_id: a for a in config.accounts.accounts}
    txns_by_id = {t.txn_id: t for t in transactions}

    links_by_stmt: dict[str, list[StatementPaymentLinkRecord]] = {}
    for link in payment_links:
        links_by_stmt.setdefault(link.statement_id, []).append(link)

    rows: list[CreditCardPaymentRow] = []
    for stmt in sorted(statements, key=lambda s: (s.period_end, s.statement_id), reverse=True):
        acct = accounts_by_id.get(stmt.account_id)
        if acct is None or acct.type != AccountType.CREDIT_CARD:
            continue
        if _scope_weight(acct.ownership, scope) == Decimal("0"):
            continue
        if month is not None and stmt.period_end > cutoff:
            continue
        if stmt.closing_balance is None:
            continue

        due = abs(stmt.closing_balance) if stmt.closing_balance < Decimal("0") else Decimal("0")
        stmt_links = links_by_stmt.get(stmt.statement_id, [])
        linked_txns: list[TransactionRecord] = []
        source: StatementPaymentLinkSource | None = None
        note_text: str | None = None
        for link in stmt_links:
            txn_opt = txns_by_id.get(link.txn_id)
            if txn_opt is not None:
                linked_txns.append(txn_opt)
                source = link.source
                if link.notes:
                    note_text = link.notes

        paid = Decimal("0")
        for txn in linked_txns:
            if txn.currency == stmt.currency:
                paid += abs(txn.amount)
            else:
                txn_usd = abs(
                    convert_to_usd(
                        txn.amount,
                        txn.currency,
                        txn.posted_date,
                        config.fx_rates.fx_rates,
                        settled_usd_amount=txn.settled_usd_amount,
                    )
                )
                stmt_rate = get_fx_rate_to_usd(stmt.currency, stmt.period_end, config.fx_rates.fx_rates)
                paid += txn_usd / stmt_rate

        delta = due - paid
        if due == Decimal("0"):
            status = StatementPaymentStatus.NOT_DUE
        elif linked_txns:
            if abs(delta) <= BANK_RECON_TOLERANCE:
                status = StatementPaymentStatus.PAID_IN_FULL
            elif delta > BANK_RECON_TOLERANCE:
                max_pay_date = max(t.posted_date for t in linked_txns)
                for linked_t in linked_txns:
                    if linked_t.transfer_pair_id is not None:
                        paired_t = txns_by_id.get(linked_t.transfer_pair_id)
                        if paired_t is not None and paired_t.posted_date > max_pay_date:
                            max_pay_date = paired_t.posted_date
                excluded_ids = frozenset(t.txn_id for t in linked_txns)
                credit_adj = find_post_close_credit_adjustment(
                    stmt,
                    max_pay_date,
                    delta,
                    transactions,
                    excluded_txn_ids=excluded_ids,
                )
                if credit_adj is not None:
                    status = StatementPaymentStatus.PAID_IN_FULL
                    delta = Decimal("0.00")
                    if not note_text:
                        note_text = (
                            f"Adjusted for {credit_adj[0]:.2f} {stmt.currency} ({credit_adj[1]} post-close credit(s))"
                        )
                else:
                    status = StatementPaymentStatus.PARTIAL
            else:
                status = StatementPaymentStatus.OVERPAID
        else:
            age_days = (cutoff - stmt.period_end).days
            status = (
                StatementPaymentStatus.UNPAID_OVERDUE
                if age_days > CC_PAYMENT_WINDOW_DAYS
                else StatementPaymentStatus.PENDING
            )

        linked_txns.sort(key=lambda t: (t.posted_date, t.txn_id))
        rows.append(
            CreditCardPaymentRow(
                statement_id=stmt.statement_id,
                account_name=acct.name,
                period_end=stmt.period_end,
                currency=stmt.currency,
                statement_balance=due,
                linked_paid_amount=paid,
                delta=delta,
                status=status,
                link_source=source,
                linked_txn_ids=tuple(t.txn_id for t in linked_txns),
                notes=note_text,
            )
        )

    return tuple(rows)


def compute_needs_attention(
    month: str,
    config: WorkspaceConfig,
    statements: Sequence[StatementRecord],
    transactions: Sequence[TransactionRecord],
    cc_payments: Sequence[CreditCardPaymentRow] = (),
    *,
    payment_links: Sequence[StatementPaymentLinkRecord] = (),
    scope: str = "everyone",
) -> NeedsAttentionSummary:
    """Compute stateless Needs Attention items directly from current ledger state."""
    _validate_scope(scope, config)
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)
    accounts_by_id = {a.account_id: a for a in config.accounts.accounts}
    txns_by_id = {t.txn_id: t for t in transactions}
    cc_accounts = tuple(
        sorted(
            (a for a in config.accounts.accounts if a.type == AccountType.CREDIT_CARD),
            key=lambda a: a.account_id,
        )
    )

    linked_txn_ids: set[str] = set()
    for link in payment_links:
        linked_txn_ids.add(link.txn_id)
        linked_txn = txns_by_id.get(link.txn_id)
        if linked_txn is not None and linked_txn.transfer_pair_id is not None:
            linked_txn_ids.add(linked_txn.transfer_pair_id)

    unverified = tuple(s for s in statements if s.reconciliation_status != ReconciliationStatus.VERIFIED)
    low_conf: list[CategoryEvidenceItem] = []
    uncategorized: list[CategoryEvidenceItem] = []
    unlinked_cc: list[UnlinkedCreditCardPaymentItem] = []

    for txn in transactions:
        if txn.posted_date.strftime("%Y-%m") != month:
            continue
        acct = accounts_by_id[txn.account_id]
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        usd_amt = convert_to_usd(
            txn.amount,
            txn.currency,
            txn.posted_date,
            config.fx_rates.fx_rates,
            settled_usd_amount=txn.settled_usd_amount,
        )

        # Check funding-account outflows for likely credit card payments missing a matching statement
        # (intentionally includes outflows ruled/overridden as Internal Transfer so missing statements aren't hidden).
        is_explicit_non_transfer = (
            eff.origin in (ClassificationOrigin.OVERRIDE, ClassificationOrigin.RULE)
            and eff.category_id != "internal_transfer"
        )
        if (
            acct.type in FUNDING_ACCOUNT_TYPES
            and txn.amount < Decimal("0")
            and _scope_weight(acct.ownership, scope) > Decimal("0")
            and txn.txn_id not in linked_txn_ids
            and not is_explicit_non_transfer
        ):
            paired_acct = None
            if txn.transfer_pair_id is not None:
                paired_txn = txns_by_id.get(txn.transfer_pair_id)
                if paired_txn is not None:
                    paired_acct = accounts_by_id.get(paired_txn.account_id)
            is_likely, suspected_cards = detect_likely_cc_payment_targets(txn, cc_accounts, paired_acct)
            if is_likely:
                unlinked_cc.append(
                    UnlinkedCreditCardPaymentItem(
                        txn_id=txn.txn_id,
                        posted_date=txn.posted_date,
                        funding_account_name=acct.name,
                        merchant=txn.normalized_merchant,
                        native_amount=txn.amount,
                        currency=txn.currency,
                        usd_amount=usd_amt,
                        suspected_cards=suspected_cards,
                    )
                )

        if eff.is_internal_transfer:
            continue
        item = CategoryEvidenceItem(
            txn_id=txn.txn_id,
            posted_date=txn.posted_date,
            merchant=txn.normalized_merchant,
            account_name=acct.name,
            native_amount=txn.amount,
            currency=txn.currency,
            usd_amount=usd_amt,
            origin=eff.origin,
            ai_confidence=txn.ai_confidence,
        )
        if eff.category_id == "uncategorized":
            uncategorized.append(item)
        elif (
            eff.origin == ClassificationOrigin.AI
            and txn.ai_confidence is not None
            and txn.ai_confidence < LOW_CONFIDENCE_THRESHOLD
        ):
            low_conf.append(item)

    unlinked_cc.sort(key=lambda x: (x.posted_date, x.txn_id))
    unmatched_cc = tuple(
        row
        for row in cc_payments
        if row.status
        in (
            StatementPaymentStatus.UNPAID_OVERDUE,
            StatementPaymentStatus.PARTIAL,
            StatementPaymentStatus.OVERPAID,
        )
    )

    return NeedsAttentionSummary(
        unverified_statements=unverified,
        low_confidence_txns=tuple(low_conf),
        uncategorized_txns=tuple(uncategorized),
        unmatched_cc_payments=unmatched_cc,
        unlinked_cc_payments=tuple(unlinked_cc),
    )


def _validate_scope(scope: str, config: WorkspaceConfig) -> None:
    if scope in ("everyone", "shared"):
        return
    valid_ids = {m.member_id for m in config.household.members}
    if scope not in valid_ids:
        raise CasparError(
            f"Unknown member scope {scope!r}. Use 'everyone', 'shared', or one of: {', '.join(sorted(valid_ids))}."
        )
