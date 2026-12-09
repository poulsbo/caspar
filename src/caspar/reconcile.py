"""Deterministic FX conversion, statement reconciliation, diagnostics, transfers, and precedence."""

from __future__ import annotations

import hashlib
import itertools
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Literal, assert_never, assert_type

from caspar.models import (
    CC_PAYMENT_MAX_SUBSET,
    CC_PAYMENT_WINDOW_DAYS,
    USD,
    Account,
    AccountType,
    AssetClass,
    BalanceSource,
    CasparError,
    ClassificationOrigin,
    FxRate,
    MemoryRule,
    ParsedHolding,
    ParsedStatement,
    ParsedTransaction,
    PriceSource,
    ReconciliationStatus,
    RuleType,
    StatementPaymentLinkRecord,
    StatementPaymentLinkSource,
    TransactionOverride,
    TransactionRecord,
    WorkspaceConfig,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from caspar.models import StatementRecord

BANK_RECON_TOLERANCE: Final[Decimal] = Decimal("0.01")
BROKERAGE_RECON_TOLERANCE: Final[Decimal] = Decimal("0.05")
BROKERAGE_CASH_TOLERANCE: Final[Decimal] = Decimal("0.01")
HOLDING_VALUE_ABS_TOLERANCE: Final[Decimal] = Decimal("0.05")
HOLDING_VALUE_REL_TOLERANCE: Final[Decimal] = Decimal("0.001")
TRANSFER_MAX_DAYS: Final[int] = 5


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    status: ReconciliationStatus
    delta: Decimal
    diagnostics: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EffectiveClassification:
    category_id: str
    member_ids: Literal["shared"] | tuple[str, ...]
    origin: ClassificationOrigin
    is_one_off: bool
    is_internal_transfer: bool


def normalize_merchant(raw_description: str) -> str:
    """Normalize a raw statement description into a clean merchant key."""
    cleaned = re.sub(r"\s+", " ", raw_description.strip())
    cleaned = re.sub(r"\s+#\d+\b", "", cleaned)
    cleaned = re.sub(r"\s+\*{2,}\d+\b", "", cleaned)
    return cleaned.strip() or raw_description.strip()


def compute_file_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def make_statement_id(
    account_id: str,
    file_sha256: str,
    period_end: date,
    companion_shas: Sequence[str] = (),
) -> str:
    """Derive deterministic statement_id from account, SHA-256 digests, and period_end."""
    joined_comp = ",".join(sorted(companion_shas))
    raw = f"{account_id}|{file_sha256}|{period_end.isoformat()}|{joined_comp}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"stmt-{period_end.strftime('%Y%m')}-{digest[:10]}"


def make_txn_id(account_id: str, dedup_fingerprint: str) -> str:
    """Derive deterministic txn_id from account_id and dedup_fingerprint."""
    raw = f"{account_id}|{dedup_fingerprint}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"txn-{digest[:12]}"


def make_snapshot_id(
    account_id: str,
    statement_id: str | None,
    as_of_date: date,
    source: BalanceSource,
) -> str:
    """Derive deterministic balance snapshot_id."""
    raw = f"{account_id}|{statement_id or ''}|{as_of_date.isoformat()}|{source.value}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"bal-{digest[:12]}"


def make_holding_id(
    account_id: str,
    statement_id: str | None,
    as_of_date: date,
    symbol: str,
    occurrence: int = 1,
) -> str:
    """Derive deterministic holding_id."""
    raw = f"{account_id}|{statement_id or ''}|{as_of_date.isoformat()}|{symbol.upper()}|{occurrence}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"hold-{digest[:12]}"


def build_dedup_fingerprints(
    account_id: str,
    txns: Sequence[ParsedTransaction],
) -> list[str]:
    """Build deterministic per-transaction fingerprints with occurrence index within a statement."""
    occurrence_counts: dict[tuple[str, str, str, str], int] = {}
    fingerprints: list[str] = []
    for txn in txns:
        merchant = normalize_merchant(txn.normalized_merchant or txn.raw_description).lower()
        amt_str = format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0"
        key = (account_id, txn.posted_date.isoformat(), amt_str, merchant)
        occ = occurrence_counts.get(key, 0) + 1
        occurrence_counts[key] = occ
        raw = f"{key[0]}|{key[1]}|{key[2]}|{key[3]}|{occ}"
        fingerprints.append(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24])
    return fingerprints


def get_fx_rate_to_usd(
    currency: str,
    as_of_date: date,
    fx_rates: Sequence[FxRate],
) -> Decimal:
    """Resolve exact Decimal rate for 1 <currency> -> USD on or before as_of_date."""
    code = currency.upper()
    if code == USD:
        return Decimal("1")

    direct_candidates = [
        r for r in fx_rates if r.from_currency == code and r.to_currency == USD and r.rate_date <= as_of_date
    ]
    if direct_candidates:
        best = max(direct_candidates, key=lambda r: r.rate_date)
        return assert_type(best.rate, Decimal)

    inverse_candidates = [
        r for r in fx_rates if r.from_currency == USD and r.to_currency == code and r.rate_date <= as_of_date
    ]
    if inverse_candidates:
        best_inv = max(inverse_candidates, key=lambda r: r.rate_date)
        return Decimal("1") / best_inv.rate

    raise CasparError(
        f"Missing cached FX rate for {code} -> USD on or before {as_of_date.isoformat()}. "
        f"Add one via `caspar fx set --from {code} --to USD --date {as_of_date.isoformat()} --rate <rate>`."
    )


def convert_to_usd(
    amount: Decimal,
    currency: str,
    as_of_date: date,
    fx_rates: Sequence[FxRate],
    *,
    settled_usd_amount: Decimal | None = None,
) -> Decimal:
    """Convert an exact Decimal amount into USD retaining full precision."""
    if settled_usd_amount is not None:
        return settled_usd_amount
    rate = get_fx_rate_to_usd(currency, as_of_date, fx_rates)
    return amount * rate


def resolve_holding_unit_price(holding: ParsedHolding) -> tuple[Decimal, PriceSource]:
    """Return statement-authoritative unit price or derive market_value / quantity when omitted."""
    if holding.unit_price is not None:
        return holding.unit_price, PriceSource.STATEMENT
    if holding.asset_class == AssetClass.CASH:
        return Decimal("1"), PriceSource.DERIVED_FROM_STATEMENT
    if holding.quantity > Decimal("0"):
        return holding.market_value / holding.quantity, PriceSource.DERIVED_FROM_STATEMENT
    return Decimal("0"), PriceSource.DERIVED_FROM_STATEMENT


def _check_running_balance_chain(
    opening: Decimal,
    transactions: Sequence[ParsedTransaction],
) -> list[str]:
    """Verify per-row running balance chain when printed (supports chronological order)."""
    rows_with_rb = [(idx, t) for idx, t in enumerate(transactions, start=1) if t.running_balance is not None]
    if not rows_with_rb:
        return []
    # Only enforce forward chain if dates are non-decreasing (reverse-chronological CSVs are walked reversed)
    ordered = rows_with_rb
    if len(rows_with_rb) >= 2 and rows_with_rb[0][1].posted_date > rows_with_rb[-1][1].posted_date:
        ordered = list(reversed(rows_with_rb))

    prev_bal = opening
    for row_idx, txn in ordered:
        assert txn.running_balance is not None
        expected = prev_bal + txn.amount
        if abs(expected - txn.running_balance) > BANK_RECON_TOLERANCE:
            return [
                f"Running balance first diverges at row #{row_idx} ({txn.posted_date}, "
                f"{txn.raw_description!r}): expected {expected}, statement printed {txn.running_balance}."
            ]
        prev_bal = txn.running_balance
    return []


def reconcile_statement(
    statement: ParsedStatement,
    *,
    excluded_boundary_txns: Sequence[ParsedTransaction] = (),
    account_type: AccountType | None = None,
) -> ReconciliationResult:
    """Run deterministic statement reconciliation and automated mismatch diagnostics."""
    diagnostics: list[str] = []

    # 1. Brokerage holdings reconciliation when holdings are present
    if statement.holdings:
        holding_errors = _check_holdings_math(statement.holdings)
        diagnostics.extend(holding_errors)

        holdings_sum = sum((h.market_value for h in statement.holdings), Decimal("0"))
        if statement.closing_balance is None:
            status = ReconciliationStatus.MISMATCH if holding_errors else ReconciliationStatus.UNVERIFIED_NO_BALANCE
            return ReconciliationResult(
                status=status,
                delta=Decimal("0"),
                diagnostics=tuple(diagnostics),
            )

        delta = statement.closing_balance - holdings_sum
        has_cash = any(h.asset_class == AssetClass.CASH or h.symbol.upper() == "CASH" for h in statement.holdings)
        tolerance = BROKERAGE_CASH_TOLERANCE if has_cash else BROKERAGE_RECON_TOLERANCE

        if abs(delta) > tolerance:
            diagnostics.append(
                f"Portfolio total mismatch: closing_balance ({statement.closing_balance}) - "
                f"sum(holdings) ({holdings_sum}) = {delta} {statement.currency}."
            )
            if not has_cash and delta > Decimal("0"):
                diagnostics.append(f"Possible omitted cash sweep position equal to {delta} {statement.currency}.")

        is_ok = abs(delta) <= tolerance and not holding_errors
        result = ReconciliationResult(
            status=ReconciliationStatus.VERIFIED if is_ok else ReconciliationStatus.MISMATCH,
            delta=Decimal("0.00") if is_ok else delta,
            diagnostics=tuple(diagnostics),
        )
        return assert_type(result, ReconciliationResult)

    # 1b. Brokerage / retirement statements without holdings (Activity CSV + PDF or coarse PDF-only balance summary)
    # Unrealized market gains/losses move balances without transaction rows, so banking cash math does not apply.
    if account_type in (AccountType.BROKERAGE, AccountType.RETIREMENT):
        if statement.closing_balance is not None:
            return ReconciliationResult(
                status=ReconciliationStatus.VERIFIED,
                delta=Decimal("0.00"),
                diagnostics=(),
            )
        return ReconciliationResult(
            status=ReconciliationStatus.UNVERIFIED_NO_BALANCE,
            delta=Decimal("0.00"),
            diagnostics=(),
        )

    # 2. Banking / credit card reconciliation when opening & closing balances exist
    if statement.opening_balance is None or statement.closing_balance is None:
        return ReconciliationResult(
            status=ReconciliationStatus.UNVERIFIED_NO_BALANCE,
            delta=Decimal("0.00"),
            diagnostics=(),
        )

    txn_sum = sum((t.amount for t in statement.transactions), Decimal("0"))
    expected_closing = statement.opening_balance + txn_sum
    delta = statement.closing_balance - expected_closing

    # Optional printed total_credits / total_debits cross-check (catches offsetting errors)
    summary_total_errors: list[str] = []
    if statement.total_credits is not None:
        actual_credits = sum((t.amount for t in statement.transactions if t.amount > Decimal("0")), Decimal("0"))
        if abs(actual_credits - abs(statement.total_credits)) > BANK_RECON_TOLERANCE:
            summary_total_errors.append(
                f"Total credits mismatch: sum(positive txns)={actual_credits} vs "
                f"printed total_credits={abs(statement.total_credits)} {statement.currency}."
            )
    if statement.total_debits is not None:
        actual_debits = sum((abs(t.amount) for t in statement.transactions if t.amount < Decimal("0")), Decimal("0"))
        if abs(actual_debits - abs(statement.total_debits)) > BANK_RECON_TOLERANCE:
            summary_total_errors.append(
                f"Total debits mismatch: sum(|negative txns|)={actual_debits} vs "
                f"printed total_debits={abs(statement.total_debits)} {statement.currency}."
            )

    rb_errors = _check_running_balance_chain(statement.opening_balance, statement.transactions)

    if abs(delta) <= BANK_RECON_TOLERANCE and not summary_total_errors and not rb_errors:
        return ReconciliationResult(
            status=ReconciliationStatus.VERIFIED,
            delta=Decimal("0.00"),
            diagnostics=(),
        )

    if abs(delta) > BANK_RECON_TOLERANCE:
        diagnostics.extend(
            _diagnose_bank_mismatch(
                statement,
                statement.opening_balance,
                statement.closing_balance,
                delta,
                txn_sum,
                excluded_boundary_txns,
            )
        )
    diagnostics.extend(summary_total_errors)
    diagnostics.extend(rb_errors)
    return ReconciliationResult(
        status=ReconciliationStatus.MISMATCH,
        delta=delta,
        diagnostics=tuple(diagnostics),
    )


def _check_holdings_math(holdings: Sequence[ParsedHolding]) -> list[str]:
    issues: list[str] = []
    for idx, hold in enumerate(holdings, start=1):
        unit_price, _ = resolve_holding_unit_price(hold)
        if hold.asset_class == AssetClass.CASH:
            if abs(hold.quantity - hold.market_value) > HOLDING_VALUE_ABS_TOLERANCE or (
                hold.unit_price is not None and hold.unit_price != Decimal("1")
            ):
                issues.append(
                    f"Holding #{idx} ({hold.symbol}): CASH holding must have quantity == market_value "
                    f"and unit_price == 1 (got qty={hold.quantity}, price={unit_price}, mv={hold.market_value})."
                )
            continue
        expected_mv = hold.quantity * unit_price
        row_delta = hold.market_value - expected_mv
        tol = max(HOLDING_VALUE_ABS_TOLERANCE, HOLDING_VALUE_REL_TOLERANCE * hold.market_value)
        if abs(row_delta) > tol:
            issues.append(
                f"Holding #{idx} ({hold.symbol}): qty ({hold.quantity}) * unit_price ({unit_price}) = "
                f"{expected_mv:.4f}, differs from market_value ({hold.market_value}) by {row_delta:.4f}."
            )
    return issues


def _diagnose_bank_mismatch(
    statement: ParsedStatement,
    opening: Decimal,
    closing: Decimal,
    delta: Decimal,
    txn_sum: Decimal,
    excluded_boundary_txns: Sequence[ParsedTransaction] = (),
) -> list[str]:
    findings: list[str] = [
        f"Balance mismatch: opening ({opening}) + sum(txns) ({txn_sum}) = "
        f"{opening + txn_sum}, vs closing ({closing}); "
        f"delta = {delta} {statement.currency}."
    ]

    # Diagnostic 1: Global sign inversion
    if abs(closing - (opening - txn_sum)) <= BANK_RECON_TOLERANCE:
        findings.append(
            "Global sign inversion detected: negating ALL transaction amounts reconciles exactly "
            "(check `negate_amount` in CSV profile)."
        )

    # Diagnostic 1b: Single-row sign inversion (capped to keep output readable)
    max_row_findings = 5
    half_delta = delta / Decimal("2")
    sign_matches: list[str] = []
    for idx, txn in enumerate(statement.transactions, start=1):
        if abs(txn.amount + half_delta) <= BANK_RECON_TOLERANCE:
            sign_matches.append(
                f"Single-row sign inversion candidate (row #{idx}, {txn.posted_date}, "
                f"{txn.raw_description!r}, amount={txn.amount}): flipping sign resolves delta."
            )
    findings.extend(sign_matches[:max_row_findings])
    if len(sign_matches) > max_row_findings:
        findings.append(
            f"... and {len(sign_matches) - max_row_findings} more row(s) matching single-row sign inversion."
        )

    # Diagnostic 2: Single missing / duplicate / subtotal row matching |delta| (capped)
    delta_matches: list[str] = []
    for idx, txn in enumerate(statement.transactions, start=1):
        if abs(abs(txn.amount) - abs(delta)) <= BANK_RECON_TOLERANCE:
            delta_matches.append(
                f"Row #{idx} ({txn.posted_date}, {txn.raw_description!r}, amount={txn.amount}) "
                f"matches |delta| ({abs(delta)}) — check for duplicate or spurious subtotal row."
            )
    findings.extend(delta_matches[:max_row_findings])
    if len(delta_matches) > max_row_findings:
        findings.append(f"... and {len(delta_matches) - max_row_findings} more row(s) matching |delta| ({abs(delta)}).")

    # Diagnostic 3: Date-boundary cutoff check (+-3 days around period_start / period_end)
    near_excluded = [
        t
        for t in excluded_boundary_txns
        if (timedelta(days=1) <= (statement.period_start - t.posted_date) <= timedelta(days=3))
        or (timedelta(days=1) <= (t.posted_date - statement.period_end) <= timedelta(days=3))
    ]
    if near_excluded:
        excl_sum = sum((t.amount for t in near_excluded), Decimal("0"))
        if abs(excl_sum - delta) <= BANK_RECON_TOLERANCE:
            findings.append(
                f"Date-boundary cutoff candidate: {len(near_excluded)} excluded CSV row(s) within +/-3 days of "
                f"[{statement.period_start}..{statement.period_end}] sum to {excl_sum}, matching delta {delta} "
                "(check Transaction Date vs Posted Date column)."
            )
        else:
            for txn in near_excluded:
                if abs(txn.amount - delta) <= BANK_RECON_TOLERANCE:
                    findings.append(
                        f"Date-boundary cutoff candidate: excluded CSV row ({txn.posted_date}, "
                        f"{txn.raw_description!r}, amount={txn.amount}) matches delta {delta}."
                    )

    before_start = statement.period_start - timedelta(days=1)
    after_end = statement.period_end + timedelta(days=1)
    boundary_txns = [t for t in statement.transactions if t.posted_date in (before_start, after_end)]
    if boundary_txns:
        boundary_sum = sum((t.amount for t in boundary_txns), Decimal("0"))
        if abs(boundary_sum + delta) <= BANK_RECON_TOLERANCE or abs(boundary_sum - delta) <= BANK_RECON_TOLERANCE:
            findings.append(
                f"Date-boundary cutoff candidate: {len(boundary_txns)} transaction(s) on "
                f"{before_start}/{after_end} sum to {boundary_sum}, matching delta {delta}."
            )

    return findings


def check_continuity_warnings(
    statement: ParsedStatement,
    prior_statements: Sequence[StatementRecord],
) -> list[str]:
    """Emit non-blocking continuity warnings against adjacent committed statements (supports out-of-order loads)."""
    warnings: list[str] = []
    is_point_in_time = statement.opening_balance is None and statement.period_start == statement.period_end

    if statement.opening_balance is not None:
        earlier = [
            s
            for s in prior_statements
            if s.account_id == statement.account_id
            and s.period_end < statement.period_end
            and s.closing_balance is not None
            and not (
                s.opening_balance is None
                and s.period_start == s.period_end
                and statement.period_start <= s.period_end < statement.period_end
            )
        ]
        if earlier:
            prev = max(earlier, key=lambda s: s.period_end)
            assert prev.closing_balance is not None
            diff = statement.opening_balance - prev.closing_balance
            if abs(diff) > BANK_RECON_TOLERANCE:
                warnings.append(
                    f"Continuity warning ({statement.account_id}): opening_balance ({statement.opening_balance}) "
                    f"differs from prior statement {prev.statement_id} closing_balance ({prev.closing_balance}, "
                    f"ended {prev.period_end}) by {diff} {statement.currency}."
                )

    if statement.closing_balance is not None:
        later = [
            s
            for s in prior_statements
            if s.account_id == statement.account_id
            and s.period_end > statement.period_end
            and s.opening_balance is not None
            and not (is_point_in_time and s.period_start <= statement.period_end < s.period_end)
        ]
        if later:
            nxt = min(later, key=lambda s: s.period_end)
            assert nxt.opening_balance is not None
            diff = nxt.opening_balance - statement.closing_balance
            if abs(diff) > BANK_RECON_TOLERANCE:
                warnings.append(
                    f"Continuity warning ({statement.account_id}): closing_balance ({statement.closing_balance}) "
                    f"differs from subsequent statement {nxt.statement_id} opening_balance ({nxt.opening_balance}, "
                    f"ended {nxt.period_end}) by {diff} {statement.currency}."
                )

    return warnings


def match_rule_for_transaction(
    txn: TransactionRecord,
    account: Account,
    rules: Sequence[MemoryRule],
) -> tuple[str | None, str | None, Literal["shared"] | list[str] | None]:
    """Evaluate active deterministic rules in specificity order.

    Returns (rule_id, category_id, member_ids).
    """
    active_rules = [r for r in rules if r.active]
    haystack = f"{txn.normalized_merchant} {txn.raw_description}".lower()

    # 1. merchant_map / recurring_series (longest pattern, then most recently updated)
    merchant_matches: list[MemoryRule] = []
    for rule in active_rules:
        if rule.rule_type in (RuleType.MERCHANT_MAP, RuleType.RECURRING_SERIES) and rule.pattern.lower() in haystack:
            merchant_matches.append(rule)
    best_merchant: MemoryRule | None = None
    if merchant_matches:
        merchant_matches.sort(key=lambda r: (len(r.pattern), r.updated_at), reverse=True)
        best_merchant = merchant_matches[0]

    # 2. card_member_hint (for member attribution)
    best_card: MemoryRule | None = None
    if txn.card_member_hint:
        hint_lower = txn.card_member_hint.lower()
        card_matches = [
            r for r in active_rules if r.rule_type == RuleType.CARD_MEMBER_HINT and r.pattern.lower() in hint_lower
        ]
        if card_matches:
            card_matches.sort(key=lambda r: (len(r.pattern), r.updated_at), reverse=True)
            best_card = card_matches[0]

    # 3. account_default
    acct_matches = [
        r
        for r in active_rules
        if r.rule_type == RuleType.ACCOUNT_DEFAULT and r.pattern.lower() == account.account_id.lower()
    ]
    best_acct: MemoryRule | None = None
    if acct_matches:
        acct_matches.sort(key=lambda r: r.updated_at, reverse=True)
        best_acct = acct_matches[0]

    chosen_rule_id: str | None = None
    category_id: str | None = None
    member_ids: Literal["shared"] | list[str] | None = None

    if best_merchant is not None:
        chosen_rule_id = best_merchant.rule_id
        category_id = best_merchant.category_id
        member_ids = best_merchant.member_ids
    if member_ids is None and best_card is not None:
        member_ids = best_card.member_ids
        if chosen_rule_id is None:
            chosen_rule_id = best_card.rule_id
    if best_acct is not None:
        if category_id is None and best_acct.category_id is not None:
            category_id = best_acct.category_id
            if chosen_rule_id is None:
                chosen_rule_id = best_acct.rule_id
        if member_ids is None and best_acct.member_ids is not None:
            member_ids = best_acct.member_ids
            if chosen_rule_id is None:
                chosen_rule_id = best_acct.rule_id

    return chosen_rule_id, category_id, member_ids


def resolve_effective_classification(
    txn: TransactionRecord,
    config: WorkspaceConfig,
    overrides_by_txn: dict[str, TransactionOverride],
    life_event_by_txn: dict[str, str],
) -> EffectiveClassification:
    """Resolve effective category/member/flags under strict Override > Rule > AI > Fallback order."""
    account_map = {a.account_id: a for a in config.accounts.accounts}
    account = account_map[txn.account_id]
    override = overrides_by_txn.get(txn.txn_id)

    _, rule_cat, rule_members = match_rule_for_transaction(txn, account, config.rules.rules)

    # Category & origin resolution
    if override is not None and override.override_category_id is not None:
        category_id = override.override_category_id
        origin = ClassificationOrigin.OVERRIDE
    elif rule_cat is not None:
        category_id = rule_cat
        origin = ClassificationOrigin.RULE
    elif txn.ai_category_id is not None:
        category_id = txn.ai_category_id
        origin = ClassificationOrigin.AI
    else:
        category_id = "uncategorized"
        origin = ClassificationOrigin.UNCATEGORIZED

    # Member attribution resolution
    resolved_members: Literal["shared"] | tuple[str, ...]
    if override is not None and override.override_member_ids is not None:
        resolved_members = "shared" if override.override_member_ids == "shared" else tuple(override.override_member_ids)
    elif rule_members is not None:
        resolved_members = "shared" if rule_members == "shared" else tuple(rule_members)
    elif txn.ai_member_ids is not None:
        resolved_members = "shared" if txn.ai_member_ids == "shared" else tuple(txn.ai_member_ids)
    elif account.default_member_attribution == "shared":
        resolved_members = "shared"
    else:
        resolved_members = (account.default_member_attribution,)

    life_event_id = (
        override.override_life_event_id
        if override is not None and override.override_life_event_id is not None
        else life_event_by_txn.get(txn.txn_id) or txn.life_event_id
    )
    is_one_off = (override is not None and override.is_one_off_exception) or (life_event_id is not None)
    is_transfer = txn.is_internal_transfer or category_id == "internal_transfer"

    # Exhaustiveness check on ClassificationOrigin
    match origin:
        case (
            ClassificationOrigin.OVERRIDE
            | ClassificationOrigin.RULE
            | ClassificationOrigin.AI
            | ClassificationOrigin.UNCATEGORIZED
        ):
            pass
        case _ as unreachable:
            assert_never(unreachable)

    return EffectiveClassification(
        category_id=category_id,
        member_ids=resolved_members,
        origin=origin,
        is_one_off=is_one_off,
        is_internal_transfer=is_transfer,
    )


def find_transfer_pairs(
    transactions: Sequence[TransactionRecord],
    config: WorkspaceConfig,
) -> list[tuple[str, str]]:
    """Find new internal transfer pairs across different household accounts."""
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)
    category_kinds = {c.category_id: c.kind for c in config.categories.categories}

    unpaired: list[tuple[TransactionRecord, Decimal]] = []
    for txn in transactions:
        if txn.transfer_pair_id is not None:
            continue
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        if eff.origin in (ClassificationOrigin.OVERRIDE, ClassificationOrigin.RULE) and (
            category_kinds.get(eff.category_id) is not None and eff.category_id != "internal_transfer"
        ):
            continue
        usd_amt = convert_to_usd(
            txn.amount,
            txn.currency,
            txn.posted_date,
            config.fx_rates.fx_rates,
            settled_usd_amount=txn.settled_usd_amount,
        )
        unpaired.append((txn, usd_amt))

    paired_ids: set[str] = set()
    pairs: list[tuple[str, str]] = []

    for i, (txn_a, usd_a) in enumerate(unpaired):
        if txn_a.txn_id in paired_ids or usd_a == Decimal("0"):
            continue
        for txn_b, usd_b in unpaired[i + 1 :]:
            if txn_b.txn_id in paired_ids or usd_b == Decimal("0"):
                continue
            if txn_a.account_id == txn_b.account_id:
                continue
            if usd_a * usd_b >= Decimal("0"):
                continue
            day_diff = abs((txn_a.posted_date - txn_b.posted_date).days)
            if day_diff > TRANSFER_MAX_DAYS:
                continue
            same_usd = txn_a.currency == USD and txn_b.currency == USD
            tol = Decimal("0.01") if same_usd else max(Decimal("0.05"), Decimal("0.005") * abs(usd_a))
            if abs(usd_a + usd_b) <= tol:
                paired_ids.add(txn_a.txn_id)
                paired_ids.add(txn_b.txn_id)
                pairs.append((txn_a.txn_id, txn_b.txn_id))
                break

    return pairs


def build_life_event_txn_index(config: WorkspaceConfig) -> dict[str, str]:
    """Map txn_id -> event_id from config/life_events.yaml."""
    mapping: dict[str, str] = {}
    for event in config.life_events.life_events:
        for txn_id in event.linked_txn_ids:
            mapping[txn_id] = event.event_id
    return mapping


_CC_PAYMENT_KEYWORDS: Final[tuple[str, ...]] = (
    "payment",
    "autopay",
    "auto pay",
    "epay",
    "credit card",
    "card pay",
    "bill pay",
    "billpay",
    "pmt",
)
_CC_EXPLICIT_PHRASES: Final[tuple[str, ...]] = (
    "credit card",
    "credit crd",
    "crcard",
    "storecrd",
    "cardmember",
    "card pay",
    "card pmt",
    "card services",
    "card svcs",
    "citicards",
    "barclaycard",
    "applecard",
)
_CC_KNOWN_ISSUER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:amex|american express|discover|capital one|apple card|applecard|chase|citi|barclay|synchrony|elan|"
    r"sapphire|freedom|visa|mastercard|target card|alliant)\b"
)
_ACH_WORD_PATTERN: Final[re.Pattern[str]] = re.compile(r"\bach\b")
_BROKERAGE_SETTLEMENT_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"\s*\((?:cash|margin)\)\s*$")
_CC_HINT_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "bank",
        "card",
        "credit",
        "account",
        "joint",
        "reserve",
        "checking",
        "savings",
        "personal",
        "business",
        "cash",
        "cashback",
        "double",
        "rewards",
        "gold",
        "platinum",
        "preferred",
        "unlimited",
        "select",
        "plus",
        "blue",
        "everyday",
        "margin",
        "payment",
        "autopay",
        "store",
        "visa",
        "mastercard",
    }
)
FUNDING_ACCOUNT_TYPES: Final[frozenset[AccountType]] = frozenset(
    {AccountType.CHECKING, AccountType.SAVINGS, AccountType.BROKERAGE}
)
_FUNDING_ACCOUNT_TYPES: Final[frozenset[AccountType]] = FUNDING_ACCOUNT_TYPES


def _clean_cc_haystack(text: str) -> str:
    return _BROKERAGE_SETTLEMENT_TAG_PATTERN.sub("", text.strip().lower())


def _matches_cc_account(haystack: str, cc_account: Account) -> bool:
    """Return True if haystack references cc_account by institution/name token or identifier."""
    clean_haystack = _clean_cc_haystack(haystack)
    acct_tokens = re.findall(r"[a-z0-9]{4,}", f"{cc_account.institution} {cc_account.name}".lower())
    for tok in acct_tokens:
        if tok in _CC_HINT_STOPWORDS:
            continue
        if re.search(rf"\b{re.escape(tok)}\b", clean_haystack):
            return True
    norm_haystack = re.sub(r"[^a-z0-9]", "", clean_haystack)
    for ident in cc_account.account_identifiers:
        norm_ident = re.sub(r"[^a-z0-9]", "", ident.lower())
        if len(norm_ident) >= 4 and norm_ident in norm_haystack:
            return True
    return False


def _has_cc_payment_hint(txn: TransactionRecord, cc_account: Account) -> bool:
    """Return True if a transaction looks like a payment toward cc_account."""
    if txn.is_internal_transfer or txn.auto_category_id == "internal_transfer":
        return True
    haystack = f"{_clean_cc_haystack(txn.normalized_merchant)} {_clean_cc_haystack(txn.raw_description)}"
    if any(kw in haystack for kw in _CC_PAYMENT_KEYWORDS):
        return True
    return _matches_cc_account(haystack, cc_account)


def detect_likely_cc_payment_targets(
    txn: TransactionRecord,
    cc_accounts: Sequence[Account],
    paired_account: Account | None,
) -> tuple[bool, tuple[str, ...]]:
    """Detect whether an unlinked funding outflow looks like a credit card payment.

    Returns (is_likely_cc_payment, suspected_card_names).
    """
    if paired_account is not None:
        if paired_account.type == AccountType.CREDIT_CARD:
            return True, (paired_account.name,)
        return False, ()

    haystack = f"{_clean_cc_haystack(txn.normalized_merchant)} {_clean_cc_haystack(txn.raw_description)}"
    matched_cards = tuple(cc.name for cc in cc_accounts if _matches_cc_account(haystack, cc))
    has_explicit_phrase = any(phrase in haystack for phrase in _CC_EXPLICIT_PHRASES)
    has_payment_kw = any(kw in haystack for kw in _CC_PAYMENT_KEYWORDS) or bool(_ACH_WORD_PATTERN.search(haystack))
    has_known_issuer = bool(_CC_KNOWN_ISSUER_PATTERN.search(haystack))

    if has_explicit_phrase or (has_payment_kw and (bool(matched_cards) or has_known_issuer)):
        return True, matched_cards
    return False, ()


def find_post_close_credit_adjustment(
    stmt: StatementRecord,
    max_payment_date: date,
    target_adjustment: Decimal,
    transactions: Sequence[TransactionRecord],
    *,
    excluded_txn_ids: frozenset[str] = frozenset(),
    tolerance: Decimal = BANK_RECON_TOLERANCE,
) -> tuple[Decimal, int] | None:
    """Match post-close non-payment credit/refund inflows on a credit card summing to target_adjustment.

    Supports single or multiple refunds, testing:
    1. All non-payment credits in (period_end, max_payment_date],
    2. All non-payment credits in (period_end, max_payment_date - 1 day] (issuer AutoPay cutoff timing),
    3. A unique non-empty subset when <= 8 candidate credits exist.
    Returns (credit_sum, credit_count) on a unique match, else None.
    """
    if target_adjustment <= tolerance:
        return None
    credits = [
        t
        for t in transactions
        if t.account_id == stmt.account_id
        and t.statement_id != stmt.statement_id
        and t.txn_id not in excluded_txn_ids
        and t.amount > Decimal("0")
        and t.currency == stmt.currency
        and t.transfer_pair_id is None
        and not t.is_internal_transfer
        and stmt.period_end < t.posted_date <= max_payment_date
        and not any(
            kw in f"{t.normalized_merchant} {t.raw_description}".lower()
            for kw in ("autopay", "payment", "pmt", "epay", "bill pay", "pay off")
        )
    ]
    if not credits:
        return None

    all_sum = sum((c.amount for c in credits), Decimal("0"))
    if abs(all_sum - target_adjustment) <= tolerance:
        return all_sum, len(credits)

    cutoff_day = max_payment_date - timedelta(days=1)
    prior_credits = [c for c in credits if c.posted_date <= cutoff_day]
    if prior_credits and len(prior_credits) < len(credits):
        prior_sum = sum((c.amount for c in prior_credits), Decimal("0"))
        if abs(prior_sum - target_adjustment) <= tolerance:
            return prior_sum, len(prior_credits)

    if len(credits) <= 8:
        subset_matches: list[tuple[Decimal, int]] = []
        for k in range(1, len(credits) + 1):
            for combo in itertools.combinations(credits, k):
                combo_sum = sum((c.amount for c in combo), Decimal("0"))
                if abs(combo_sum - target_adjustment) <= tolerance:
                    subset_matches.append((combo_sum, k))
                    if len(subset_matches) > 1:
                        return None
        if len(subset_matches) == 1:
            return subset_matches[0]
    return None


def _find_unique_exact_subset(
    candidates: Sequence[tuple[TransactionRecord, Decimal]],
    target: Decimal,
    tol: Decimal,
) -> list[TransactionRecord] | None:
    """Find a unique subset of 1..CC_PAYMENT_MAX_SUBSET candidates summing to target within tol."""
    bounded = candidates[:24]
    max_k = min(CC_PAYMENT_MAX_SUBSET, len(bounded))
    for k in range(1, max_k + 1):
        matches: list[list[TransactionRecord]] = []
        for combo in itertools.combinations(bounded, k):
            total = sum((amt for _, amt in combo), Decimal("0"))
            if abs(total - target) <= tol:
                matches.append([t for t, _ in combo])
                if len(matches) > 1:
                    break
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None  # Ambiguous — never guess; let user manually link
    return None


def reconcile_credit_card_payments(
    statements: Sequence[StatementRecord],
    transactions: Sequence[TransactionRecord],
    config: WorkspaceConfig,
    now: datetime,
) -> tuple[list[StatementPaymentLinkRecord], set[str]]:
    """Match credit card statement closing balances to bank/brokerage (or card-side) payment events.

    Precedence: authoritative manual links in config/overrides.yaml ALWAYS win over automatic matching.
    Returns (all_links_to_persist, txn_ids_to_mark_internal_transfer).
    """
    account_map = {a.account_id: a for a in config.accounts.accounts}
    stmt_map = {s.statement_id: s for s in statements}
    txn_map = {t.txn_id: t for t in transactions}
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)

    def _can_mark_transfer(txn: TransactionRecord) -> bool:
        ov = overrides_by_txn.get(txn.txn_id)
        return not (
            ov is not None and ov.override_category_id is not None and ov.override_category_id != "internal_transfer"
        )

    def _has_explicit_non_transfer_classification(txn: TransactionRecord) -> bool:
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        return eff.origin in (ClassificationOrigin.OVERRIDE, ClassificationOrigin.RULE) and (
            eff.category_id != "internal_transfer"
        )

    links: list[StatementPaymentLinkRecord] = []
    transfer_txn_ids: set[str] = set()
    manual_statement_ids: set[str] = set()
    used_txn_ids: set[str] = set()

    # 1. Apply authoritative manual links from config/overrides.yaml
    for manual in config.overrides.statement_payment_links:
        if manual.statement_id not in stmt_map:
            continue
        manual_statement_ids.add(manual.statement_id)
        for tid in manual.txn_ids:
            txn_opt = txn_map.get(tid)
            if txn_opt is None:
                continue
            links.append(
                StatementPaymentLinkRecord(
                    statement_id=manual.statement_id,
                    txn_id=tid,
                    source=StatementPaymentLinkSource.MANUAL,
                    notes=manual.notes,
                    linked_at=manual.updated_at,
                )
            )
            used_txn_ids.add(tid)
            if _can_mark_transfer(txn_opt):
                transfer_txn_ids.add(tid)
            if txn_opt.transfer_pair_id is not None:
                used_txn_ids.add(txn_opt.transfer_pair_id)
                paired = txn_map.get(txn_opt.transfer_pair_id)
                if paired is not None and _can_mark_transfer(paired):
                    transfer_txn_ids.add(paired.txn_id)

    # 2. Conservative deterministic auto-matching for unlinked credit-card statements with balance due (< 0)
    cc_statements = [
        s
        for s in statements
        if s.statement_id not in manual_statement_ids
        and s.account_id in account_map
        and account_map[s.account_id].type == AccountType.CREDIT_CARD
        and s.closing_balance is not None
        and s.closing_balance < Decimal("0")
    ]
    cc_statements.sort(key=lambda s: (s.period_end, s.statement_id))

    def _txn_amount_for_stmt(txn: TransactionRecord, target_stmt: StatementRecord) -> Decimal:
        if txn.currency == target_stmt.currency:
            return abs(txn.amount)
        return abs(
            convert_to_usd(
                txn.amount,
                txn.currency,
                txn.posted_date,
                config.fx_rates.fx_rates,
                settled_usd_amount=txn.settled_usd_amount,
            )
        )

    for stmt in cc_statements:
        assert stmt.closing_balance is not None
        cc_account = account_map[stmt.account_id]
        due_native = abs(stmt.closing_balance)
        due_usd = abs(
            convert_to_usd(
                stmt.closing_balance,
                stmt.currency,
                stmt.period_end,
                config.fx_rates.fx_rates,
            )
        )
        win_start = stmt.period_end
        win_end = stmt.period_end + timedelta(days=CC_PAYMENT_WINDOW_DAYS)

        # Tier 1: Transfer-paired funding-account outflows whose paired leg is a post-close inflow on this card
        tier1_native: list[tuple[TransactionRecord, Decimal]] = []
        tier1_usd: list[tuple[TransactionRecord, Decimal]] = []
        tier1_cc_dates: dict[str, date] = {}
        for txn in transactions:
            if txn.txn_id in used_txn_ids or txn.amount >= Decimal("0"):
                continue
            acct = account_map.get(txn.account_id)
            if acct is None or acct.type not in _FUNDING_ACCOUNT_TYPES:
                continue
            if txn.transfer_pair_id is None:
                continue
            cc_leg = txn_map.get(txn.transfer_pair_id)
            if (
                cc_leg is None
                or cc_leg.txn_id in used_txn_ids
                or cc_leg.account_id != stmt.account_id
                or cc_leg.statement_id == stmt.statement_id
                or cc_leg.amount <= Decimal("0")
            ):
                continue
            in_window = (win_start <= cc_leg.posted_date <= win_end) or (win_start <= txn.posted_date <= win_end)
            if not in_window:
                continue
            amt = _txn_amount_for_stmt(txn, stmt)
            tier1_cc_dates[txn.txn_id] = max(cc_leg.posted_date, txn.posted_date)
            if txn.currency == stmt.currency:
                tier1_native.append((txn, amt))
            else:
                tier1_usd.append((txn, amt))

        matched: list[TransactionRecord] | None = None
        auto_notes: str | None = None
        if tier1_native:
            matched = _find_unique_exact_subset(tier1_native, due_native, BANK_RECON_TOLERANCE)
        if matched is None and tier1_usd:
            matched = _find_unique_exact_subset(tier1_usd, due_usd, max(Decimal("0.05"), Decimal("0.005") * due_usd))

        # Tier 1b: Refund-adjusted AutoPay (unique Tier 1 transfer-paired payment + post-close card credits == due)
        if matched is None and tier1_native:
            refund_candidates: list[tuple[TransactionRecord, Decimal, int]] = []
            for txn, amt in tier1_native:
                shortfall = due_native - amt
                if shortfall <= BANK_RECON_TOLERANCE:
                    continue
                adj = find_post_close_credit_adjustment(
                    stmt,
                    tier1_cc_dates[txn.txn_id],
                    shortfall,
                    transactions,
                    excluded_txn_ids=frozenset(used_txn_ids),
                )
                if adj is not None:
                    refund_candidates.append((txn, adj[0], adj[1]))
            if len(refund_candidates) == 1:
                best_txn, adj_sum, adj_cnt = refund_candidates[0]
                matched = [best_txn]
                auto_notes = f"AutoPay reduced by {adj_sum:.2f} {stmt.currency} ({adj_cnt} post-close credit(s))"

        # Tier 2: Hinted unpaired funding-account outflows (e.g. next card statement not yet imported)
        if matched is None:
            tier2_native: list[tuple[TransactionRecord, Decimal]] = []
            tier2_usd: list[tuple[TransactionRecord, Decimal]] = []
            for txn in transactions:
                if txn.txn_id in used_txn_ids or txn.amount >= Decimal("0"):
                    continue
                acct = account_map.get(txn.account_id)
                if acct is None or acct.type not in _FUNDING_ACCOUNT_TYPES:
                    continue
                if not (win_start <= txn.posted_date <= win_end):
                    continue
                if txn.transfer_pair_id is not None:
                    paired = txn_map.get(txn.transfer_pair_id)
                    if paired is not None and paired.account_id != stmt.account_id:
                        continue
                if _has_explicit_non_transfer_classification(txn):
                    continue
                if not _has_cc_payment_hint(txn, cc_account):
                    continue
                amt = _txn_amount_for_stmt(txn, stmt)
                if txn.currency == stmt.currency:
                    tier2_native.append((txn, amt))
                else:
                    tier2_usd.append((txn, amt))

            if tier2_native:
                matched = _find_unique_exact_subset(tier2_native, due_native, BANK_RECON_TOLERANCE)
            if matched is None and tier2_usd:
                matched = _find_unique_exact_subset(
                    tier2_usd, due_usd, max(Decimal("0.05"), Decimal("0.005") * due_usd)
                )

        # Tier 3: Card-side positive payment inflows (when funding bank account is untracked)
        if matched is None:
            tier3_native: list[tuple[TransactionRecord, Decimal]] = []
            for txn in transactions:
                if txn.txn_id in used_txn_ids or txn.amount <= Decimal("0"):
                    continue
                if txn.account_id != stmt.account_id or txn.statement_id == stmt.statement_id:
                    continue
                if txn.transfer_pair_id is not None:
                    continue
                if not (win_start < txn.posted_date <= win_end):
                    continue
                if _has_explicit_non_transfer_classification(txn):
                    continue
                if not _has_cc_payment_hint(txn, cc_account):
                    continue
                tier3_native.append((txn, abs(txn.amount)))

            if tier3_native:
                matched = _find_unique_exact_subset(tier3_native, due_native, BANK_RECON_TOLERANCE)

        if matched is not None:
            for txn in matched:
                links.append(
                    StatementPaymentLinkRecord(
                        statement_id=stmt.statement_id,
                        txn_id=txn.txn_id,
                        source=StatementPaymentLinkSource.AUTO,
                        notes=auto_notes,
                        linked_at=now,
                    )
                )
                used_txn_ids.add(txn.txn_id)
                if _can_mark_transfer(txn):
                    transfer_txn_ids.add(txn.txn_id)
                if txn.transfer_pair_id is not None:
                    used_txn_ids.add(txn.transfer_pair_id)
                    paired = txn_map.get(txn.transfer_pair_id)
                    if paired is not None and _can_mark_transfer(paired):
                        transfer_txn_ids.add(paired.txn_id)

    links.sort(key=lambda item: (item.statement_id, item.txn_id))
    return links, transfer_txn_ids
