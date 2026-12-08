"""Single-file GitHub-Flavored Markdown report generator and concise terminal summary."""

from __future__ import annotations

import calendar
from decimal import ROUND_HALF_EVEN, Decimal
from typing import TYPE_CHECKING, assert_never

from caspar.analytics import (
    CashFlowSummary,
    CreditCardPaymentRow,
    HoldingsRollupSummary,
    NeedsAttentionSummary,
    NetWorthSummary,
    compute_cash_flow,
    compute_credit_card_payments,
    compute_holdings_rollup,
    compute_needs_attention,
    compute_net_worth,
    resolve_latest_month,
)
from caspar.models import (
    USD,
    BehaviorStatus,
    ReconciliationStatus,
    StatementPaymentStatus,
    StoredMonthlyReview,
    WorkspaceConfig,
)
from caspar.workspace import utc_now

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from caspar.storage import LedgerStore

_MONEY_QUANT = Decimal("0.01")
_CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "CA$",
    "JPY": "¥",
    "CHF": "CHF ",
}


def _fmt_money(amount: Decimal, currency: str = USD, *, signed: bool = False) -> str:
    q = amount.quantize(_MONEY_QUANT, rounding=ROUND_HALF_EVEN)
    sym = _CURRENCY_SYMBOLS.get(currency.upper(), f"{currency.upper()} ")
    abs_str = f"{abs(q):,.2f}"
    if q < Decimal("0"):
        return f"-{sym}{abs_str}"
    if signed and q > Decimal("0"):
        return f"+{sym}{abs_str}"
    return f"{sym}{abs_str}"


def _fmt_month_label(month: str) -> str:
    year_s, mon_s = month.split("-")
    return f"{calendar.month_name[int(mon_s)]} {year_s}"


def _fmt_status(status: BehaviorStatus) -> str:
    match status:
        case BehaviorStatus.ABOVE_BAND:
            return "Above Band"
        case BehaviorStatus.BELOW_BAND:
            return "Below Band"
        case BehaviorStatus.TYPICAL:
            return "Typical"
        case BehaviorStatus.INSUFFICIENT_HISTORY:
            return "Insufficient History"
        case _ as unreachable:
            assert_never(unreachable)


def _scope_display_label(scope: str, config: WorkspaceConfig) -> str:
    if scope == "everyone":
        return "Everyone (Whole Household)"
    if scope == "shared":
        return "Shared Only"
    for member in config.household.members:
        if member.member_id == scope:
            return member.name
    return scope


def _fmt_cc_payment_status(status: StatementPaymentStatus) -> str:
    match status:
        case StatementPaymentStatus.PAID_IN_FULL:
            return "Paid in Full"
        case StatementPaymentStatus.PARTIAL:
            return "Partial"
        case StatementPaymentStatus.OVERPAID:
            return "Overpaid"
        case StatementPaymentStatus.PENDING:
            return "Pending"
        case StatementPaymentStatus.UNPAID_OVERDUE:
            return "Unpaid >35d"
        case StatementPaymentStatus.NOT_DUE:
            return "No Balance Due"
        case _ as unreachable:
            assert_never(unreachable)


def render_markdown_report(
    month: str,
    scope: str,
    include_one_offs: bool,
    config: WorkspaceConfig,
    nw: NetWorthSummary,
    holdings: HoldingsRollupSummary,
    cf: CashFlowSummary,
    attention: NeedsAttentionSummary,
    monthly_review: StoredMonthlyReview | None,
    statement_status_counts: dict[str, int],
    cc_payments: Sequence[CreditCardPaymentRow] = (),
) -> str:
    """Render the complete 5-section GitHub-Flavored Markdown report."""
    lines: list[str] = []
    now_str = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    scope_label = _scope_display_label(scope, config)
    one_off_label = "Included" if include_one_offs else "Excluded from Operating Baseline"

    # 1. Header & Metadata
    lines.append(f"# Caspar Household Financial Report — {_fmt_month_label(month)}")
    lines.append("")
    lines.append(f"- **Reporting Period:** `{month}`")
    lines.append(f"- **Member Scope:** {scope_label}")
    lines.append(f"- **One-Off Events:** {one_off_label}")
    lines.append("- **Reporting Currency:** `USD`")
    lines.append(f"- **Generated:** `{now_str}`")
    status_parts = [f"{k}: {v}" for k, v in sorted(statement_status_counts.items())]
    stmt_health = ", ".join(status_parts) if status_parts else "none"
    stale_count = sum(1 for a in nw.financial_accounts if a.is_stale) + sum(1 for v in nw.virtual_entries if v.is_stale)
    stale_piece = f" · Stale snapshots: {stale_count}" if stale_count > 0 else ""
    lines.append(
        f"- **Data Health:** Statements ({stmt_health}){stale_piece} · "
        f"Low-confidence AI (<0.75): {len(attention.low_confidence_txns)} · "
        f"Uncategorized ({month}): {len(attention.uncategorized_txns)}"
    )
    lines.append("")

    # 2. Static State: Net Worth & Balance Sheet
    lines.append("## 1. Static State: Net Worth & Balance Sheet")
    lines.append("")
    mom_text = "N/A"
    if nw.mom_delta is not None:
        pct_str = f" ({nw.mom_pct:+.1f}%)" if nw.mom_pct is not None else " (N/A)"
        mom_text = f"{_fmt_money(nw.mom_delta, signed=True)}{pct_str}"

    lines.append("### KPI Summary")
    lines.append("")
    lines.append("| Metric | Value (USD) |")
    lines.append("| :--- | ---: |")
    lines.append(f"| **Household Net Worth** | **{_fmt_money(nw.net_worth)}** |")
    lines.append(f"| Month-over-Month Delta | {mom_text} |")
    lines.append(f"| Liquid Cash | {_fmt_money(nw.liquid_cash)} |")
    lines.append(f"| Invested (Taxable + Retirement) | {_fmt_money(nw.taxable_investments + nw.retirement)} |")
    lines.append(f"| Real & Manual Assets (Virtual `Assets`) | {_fmt_money(nw.real_manual_assets)} |")
    lines.append(f"| Liabilities (Accounts + Virtual `Liabilities`) | {_fmt_money(nw.liabilities)} |")
    lines.append("")

    lines.append("### Asset Mix Breakdown")
    lines.append("")
    lines.append("| Bucket | USD Amount | % of Gross Assets |")
    lines.append("| :--- | ---: | ---: |")
    buckets = (
        ("Liquid Cash", nw.liquid_cash),
        ("Taxable Investments", nw.taxable_investments),
        ("Retirement", nw.retirement),
        ("Real & Manual Assets", nw.real_manual_assets),
    )
    for label, val in buckets:
        pct = f"{(val / nw.gross_assets * Decimal('100')):.1f}%" if nw.gross_assets > Decimal("0") else "0.0%"
        lines.append(f"| {label} | {_fmt_money(val)} | {pct} |")
    lines.append(f"| **Gross Assets** | **{_fmt_money(nw.gross_assets)}** | **100.0%** |")
    lines.append("")

    lines.append("### Financial Accounts")
    lines.append("")
    if nw.financial_accounts:
        lines.append(
            "| Account | Institution | Type | Ownership | Native Balance | USD Balance | As-Of Date | Status |"
        )
        lines.append("| :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- |")
        for acct in nw.financial_accounts:
            as_of_s = acct.as_of_date.isoformat() if acct.as_of_date is not None else "—"
            lines.append(
                f"| {acct.name} | {acct.institution} | `{acct.account_type.value}` | "
                f"{acct.ownership_label} | {_fmt_money(acct.native_balance, acct.currency)} | "
                f"{_fmt_money(acct.usd_balance)} | {as_of_s} | {acct.status_label} |"
            )
    else:
        lines.append("_No active financial accounts attributed to this selection._")
    lines.append("")

    lines.append("### Virtual Accounts (`Assets` & `Liabilities`)")
    lines.append("")
    if nw.virtual_entries:
        lines.append(
            "| Virtual Account | Entry | Category | Ownership | Native Value | USD Value | As-Of Date | Status |"
        )
        lines.append("| :--- | :--- | :--- | :--- | ---: | ---: | :--- | :--- |")
        for vr in nw.virtual_entries:
            status_s = "Stale >90d" if vr.is_stale else "Current"
            lines.append(
                f"| `{vr.virtual_account}` | {vr.name} | `{vr.category}` | {vr.ownership_label} | "
                f"{_fmt_money(vr.native_value, vr.currency)} | {_fmt_money(vr.usd_value)} | "
                f"{vr.as_of_date.isoformat()} | {status_s} |"
            )
        lines.append(
            f"\n- **Virtual `Assets` Subtotal:** {_fmt_money(nw.virtual_assets_total)} · "
            f"**Virtual `Liabilities` Subtotal:** {_fmt_money(nw.virtual_liabilities_total)}"
        )
    else:
        lines.append("_No entries recorded in virtual `Assets` or `Liabilities` for this selection._")
    lines.append("")

    # 3. Cross-Brokerage Holdings Rollup
    lines.append("## 2. Cross-Brokerage Holdings Rollup")
    lines.append("")
    if holdings.rows:
        if holdings.is_historical_mismatch and holdings.latest_as_of_date is not None:
            lines.append(
                f"_Latest available holdings as of {holdings.latest_as_of_date.isoformat()} "
                f"(invested balance as of {month} is {_fmt_money(holdings.invested_balance_usd)})._"
            )
        elif holdings.reconciliation_delta_usd is not None:
            delta_s = _fmt_money(holdings.reconciliation_delta_usd, signed=True)
            lines.append(
                f"_Total rolled-up holdings: {_fmt_money(holdings.total_usd)} · "
                f"Reconciliation delta vs. invested accounts: {delta_s}._"
            )
        lines.append("")
        lines.append("| Symbol | Name | Asset Class | Total Shares | USD Market Value | % of Portfolio | Accounts |")
        lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | :--- |")
        for h in holdings.rows:
            qty_s = f"{h.quantity.normalize():f}" if h.quantity != Decimal("0") else "0"
            lines.append(
                f"| `{h.symbol}` | {h.name} | `{h.asset_class}` | {qty_s} | "
                f"{_fmt_money(h.usd_value)} | {h.portfolio_pct:.1f}% | {', '.join(h.accounts)} |"
            )
    else:
        lines.append("_No holdings attributed to this selection._")
    lines.append("")

    # 4. Cash Flow & Category Behavior
    lines.append("## 3. Cash Flow & Category Behavior")
    lines.append("")
    sr_str = f"{cf.current.savings_rate:.1f}%" if cf.current.savings_rate is not None else "N/A"
    lines.append("### Cash Flow KPIs")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("| :--- | ---: |")
    lines.append(f"| Operating Inflows | {_fmt_money(cf.current.inflows)} |")
    lines.append(f"| Operating Outflows | {_fmt_money(cf.current.outflows)} |")
    lines.append(f"| Savings & Investment Contributions | {_fmt_money(cf.current.savings_contributions)} |")
    lines.append(f"| **Net Cash Flow** | **{_fmt_money(cf.current.net_cash_flow, signed=True)}** |")
    lines.append(f"| Savings Rate | {sr_str} |")
    if cf.current.excluded_one_offs > Decimal("0"):
        lines.append(f"| Excluded One-Offs | {_fmt_money(cf.current.excluded_one_offs)} |")
    lines.append("")
    if cf.coverage_notes:
        notes_str = "; ".join(cf.coverage_notes)
        lines.append(
            f"_Statement coverage note: latest imported statements close before month-end for {notes_str}; "
            f"later {month} activity will backfill when subsequent statements are imported._"
        )
        lines.append("")

    lines.append("### Recent Monthly Cash Flow Trend")
    lines.append("")
    lines.append("| Month | Inflows | Outflows | Net Cash Flow | Savings Rate |")
    lines.append("| :--- | ---: | ---: | ---: | ---: |")
    for pt in cf.trend:
        pt_sr = f"{pt.savings_rate:.1f}%" if pt.savings_rate is not None else "N/A"
        lines.append(
            f"| `{pt.month}` | {_fmt_money(pt.inflows)} | {_fmt_money(pt.outflows)} | "
            f"{_fmt_money(pt.net_cash_flow, signed=True)} | {pt_sr} |"
        )
    lines.append("")

    lines.append("### Category Behavior (Anomalies First, Median ± MAD)")
    lines.append("")
    if cf.categories:
        lines.append("| Category | Current Month (USD) | Typical Band (USD) | Status | Excluded One-Offs |")
        lines.append("| :--- | ---: | ---: | :--- | ---: |")
        for cat in cf.categories:
            band_str = (
                f"{_fmt_money(cat.band_low)} - {_fmt_money(cat.band_high)}"
                if cat.band_low is not None and cat.band_high is not None
                else "—"
            )
            excl_str = _fmt_money(cat.excluded_one_off_total) if cat.excluded_one_off_total > Decimal("0") else "—"
            lines.append(
                f"| {cat.category_name} | {_fmt_money(cat.current_spend)} | {band_str} | "
                f"{_fmt_status(cat.status)} | {excl_str} |"
            )
    else:
        lines.append("_No expense category activity recorded for this selection._")
    lines.append("")

    flagged = [
        c
        for c in cf.categories
        if (c.status == BehaviorStatus.ABOVE_BAND or c.category_id == "uncategorized") and c.evidence
    ]
    if flagged:
        lines.append("### Evidence for Flagged Categories")
        lines.append("")
        for cat in flagged:
            lines.append(f"#### {cat.category_name} ({_fmt_status(cat.status)})")
            lines.append("")
            lines.append("| Date | Merchant | Account | Native Amount | USD Amount | Source |")
            lines.append("| :--- | :--- | :--- | ---: | ---: | :--- |")
            for ev in cat.evidence:
                lines.append(
                    f"| {ev.posted_date.isoformat()} | {ev.merchant} | {ev.account_name} | "
                    f"{_fmt_money(ev.native_amount, ev.currency, signed=True)} | "
                    f"{_fmt_money(ev.usd_amount, signed=True)} | `{ev.origin.value}` |"
                )
            lines.append("")

    # 5. Needs Attention, Household Memory & Notes
    lines.append("## 4. Needs Attention, Household Memory & Notes")
    lines.append("")
    if attention.unverified_statements:
        lines.append("### Non-Verified Statements")
        lines.append("")
        lines.append("| Statement ID | Account | Period | Status | Delta |")
        lines.append("| :--- | :--- | :--- | :--- | ---: |")
        for s in attention.unverified_statements:
            lines.append(
                f"| `{s.statement_id}` | `{s.account_id}` | {s.period_start}..{s.period_end} | "
                f"`{s.reconciliation_status.value}` | {_fmt_money(s.reconciliation_delta, s.currency, signed=True)} |"
            )
        lines.append("")

    attention_txns = [*attention.low_confidence_txns, *attention.uncategorized_txns]
    if attention_txns:
        lines.append("### Uncategorized & Low-Confidence AI Transactions")
        lines.append("")
        lines.append("| Txn ID | Date | Merchant | Account | USD Amount | Origin | Confidence |")
        lines.append("| :--- | :--- | :--- | :--- | ---: | :--- | ---: |")
        for ev in attention_txns:
            conf_s = f"{ev.ai_confidence:.2f}" if ev.ai_confidence is not None else "—"
            lines.append(
                f"| `{ev.txn_id}` | {ev.posted_date.isoformat()} | {ev.merchant} | "
                f"{ev.account_name} | {_fmt_money(ev.usd_amount, signed=True)} | "
                f"`{ev.origin.value}` | {conf_s} |"
            )
        lines.append("")

    if cc_payments:
        lines.append("### Credit Card Statement Payments")
        lines.append("")
        lines.append(
            "| Statement ID | Account | Closed | Statement Due | Linked Paid | "
            "Delta | Source | Status | Payment Txn(s) |"
        )
        lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | :--- | :--- | :--- |")
        for row in cc_payments:
            src_s = f"`{row.link_source.value}`" if row.link_source is not None else "—"
            txns_s = ", ".join(f"`{tid}`" for tid in row.linked_txn_ids) if row.linked_txn_ids else "—"
            status_s = _fmt_cc_payment_status(row.status)
            if row.notes:
                status_s = f"{status_s} ({row.notes})"
            lines.append(
                f"| `{row.statement_id}` | {row.account_name} | {row.period_end.isoformat()} | "
                f"{_fmt_money(row.statement_balance, row.currency)} | "
                f"{_fmt_money(row.linked_paid_amount, row.currency)} | "
                f"{_fmt_money(row.delta, row.currency, signed=True)} | "
                f"{src_s} | {status_s} | {txns_s} |"
            )
        if attention.unmatched_cc_payments:
            lines.append("")
            lines.append(
                "_Link or adjust unmatched/partial credit card statement payments with "
                "`caspar payment-link set <statement_id> --txn <txn_id>`._"
            )
        lines.append("")

    if attention.unlinked_cc_payments:
        lines.append("### Likely Credit Card Payments Missing a Matching Statement")
        lines.append("")
        lines.append("| Txn ID | Date | Funding Account | Merchant | USD Amount | Suspected Card |")
        lines.append("| :--- | :--- | :--- | :--- | ---: | :--- |")
        for item in attention.unlinked_cc_payments:
            suspected_s = ", ".join(item.suspected_cards) if item.suspected_cards else "Unconfigured / Unknown"
            lines.append(
                f"| `{item.txn_id}` | {item.posted_date.isoformat()} | {item.funding_account_name} | "
                f"{item.merchant} | {_fmt_money(item.usd_amount, signed=True)} | {suspected_s} |"
            )
        lines.append("")
        lines.append(
            "_Import the missing credit card statement, link manually with "
            "`caspar payment-link set <statement_id> --txn <txn_id>`, or classify with "
            "`caspar override set <txn_id> --category <category_id>` if not a credit card payment._"
        )
        lines.append("")

    if (
        not attention.unverified_statements
        and not attention_txns
        and not attention.unmatched_cc_payments
        and not attention.unlinked_cc_payments
    ):
        lines.append(
            "_All statements are verified and no low-confidence or uncategorized transactions need attention._"
        )
        lines.append("")

    if monthly_review is not None:
        lines.append("### AI Monthly Review Digest")
        lines.append("")
        lines.append(monthly_review.digest_markdown.strip())
        lines.append("")
        if monthly_review.anomalies:
            lines.append("#### AI-Flagged Anomalies")
            lines.append("")
            for anom in monthly_review.anomalies:
                lines.append(f"- **[{anom.severity.upper()}] {anom.title}:** {anom.explanation}")
            lines.append("")

    lines.append("### FX Snapshot, Active Rules & Life Events")
    lines.append("")
    active_rule_count = sum(1 for r in config.rules.rules if r.active)
    lines.append(f"- **Active Household Memory Rules:** {active_rule_count}")
    if config.fx_rates.fx_rates:
        fx_items = ", ".join(
            f"1 {r.from_currency} → {r.to_currency} = {r.rate} ({r.rate_date}, {r.source.value})"
            for r in sorted(config.fx_rates.fx_rates, key=lambda x: (x.from_currency, x.rate_date))
        )
        lines.append(f"- **Cached FX Rates:** {fx_items}")
    else:
        lines.append("- **Cached FX Rates:** USD-only (no foreign rates cached)")

    month_events = [ev for ev in config.life_events.life_events if ev.event_date.strftime("%Y-%m") == month]
    if month_events:
        ev_str = "; ".join(f"{ev.title} ({ev.event_date}, `{ev.event_type.value}`)" for ev in month_events)
        lines.append(f"- **Life Events in {month}:** {ev_str}")
    lines.append("")

    return "\n".join(lines)


def generate_report(
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    month: str | None = None,
    member_scope: str = "everyone",
    include_one_offs: bool = False,
    output_path: Path | None = None,
) -> tuple[Path, str]:
    """Compute all report sections, write the single-file Markdown report, and return (path, terminal_summary)."""
    balances = store.get_balances()
    statements = store.get_statements()
    holdings = store.get_holdings()
    transactions = store.get_transactions()
    payment_links = store.get_statement_payment_links()

    target_month = month if month is not None else resolve_latest_month(config, balances, transactions)
    nw = compute_net_worth(target_month, member_scope, config, balances, statements)
    h_rollup = compute_holdings_rollup(target_month, member_scope, config, holdings, nw)
    cf = compute_cash_flow(target_month, member_scope, include_one_offs, config, transactions, statements=statements)
    cc_payments = compute_credit_card_payments(
        target_month, member_scope, config, statements, transactions, payment_links
    )
    attention = compute_needs_attention(
        target_month,
        config,
        statements,
        transactions,
        cc_payments=cc_payments,
        payment_links=payment_links,
        scope=member_scope,
    )
    monthly_review = store.get_monthly_review(target_month)

    status_counts: dict[str, int] = {}
    for stmt in statements:
        key = stmt.reconciliation_status.value
        status_counts[key] = status_counts.get(key, 0) + 1

    markdown = render_markdown_report(
        target_month,
        member_scope,
        include_one_offs,
        config,
        nw,
        h_rollup,
        cf,
        attention,
        monthly_review,
        status_counts,
        cc_payments=cc_payments,
    )

    if output_path is not None:
        dest = output_path.expanduser().resolve()
    else:
        suffix = "" if member_scope == "everyone" else f"_{member_scope}"
        dest = data_dir / "reports" / f"report_{target_month}{suffix}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(markdown, encoding="utf-8")
    tmp.replace(dest)

    above_count = sum(1 for c in cf.categories if c.status == BehaviorStatus.ABOVE_BAND)
    unverified_count = sum(1 for s in statements if s.reconciliation_status != ReconciliationStatus.VERIFIED)
    mom_piece = f" (MoM {_fmt_money(nw.mom_delta, signed=True)})" if nw.mom_delta is not None else ""
    cc_piece = (
        f", {len(attention.unmatched_cc_payments)} unmatched CC payment(s)" if attention.unmatched_cc_payments else ""
    )
    unlinked_cc_piece = (
        f", {len(attention.unlinked_cc_payments)} unlinked likely CC payment(s)"
        if attention.unlinked_cc_payments
        else ""
    )
    summary = (
        f"Caspar Report — {target_month} [{member_scope}]\n"
        f"  Net Worth:       {_fmt_money(nw.net_worth)}{mom_piece}\n"
        f"  Cash Flow:       {_fmt_money(cf.current.net_cash_flow, signed=True)} "
        f"(in {_fmt_money(cf.current.inflows)}, out {_fmt_money(cf.current.outflows)})\n"
        f"  Needs Attention: {above_count} above-band categories, "
        f"{len(attention.uncategorized_txns)} uncategorized, "
        f"{len(attention.low_confidence_txns)} low-confidence AI, "
        f"{unverified_count} non-verified statements{cc_piece}{unlinked_cc_piece}\n"
        f"  Report Written:  {dest}"
    )
    return dest, summary
