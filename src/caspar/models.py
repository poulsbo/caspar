"""Strictly typed domain models, config schemas, and AI job contracts for Caspar."""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

USD: Final[str] = "USD"
MIN_FX_RATE: Final[Decimal] = Decimal("0.000001")
MAX_FX_RATE: Final[Decimal] = Decimal("1000000")
LOW_CONFIDENCE_THRESHOLD: Final[Decimal] = Decimal("0.75")
HIGH_CONFIDENCE_THRESHOLD: Final[Decimal] = Decimal("0.85")
STALE_STATEMENT_DAYS: Final[int] = 45
STALE_VALUATION_DAYS: Final[int] = 90
CC_PAYMENT_WINDOW_DAYS: Final[int] = 35
CC_PAYMENT_MAX_SUBSET: Final[int] = 3
RESERVED_MEMBER_IDS: Final[frozenset[str]] = frozenset({"everyone", "shared"})
RESERVED_ACCOUNT_IDS: Final[frozenset[str]] = frozenset({"assets", "liabilities"})
CURRENCY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Z]{3}$")
MONTH_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
SLUG_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class CasparError(Exception):
    """Base error raised for domain, validation, or reconciliation failures (exit code 1)."""


class CasparUsageError(CasparError):
    """Error raised for CLI usage or missing/invalid user configuration (exit code 2)."""


def utc_now() -> datetime:
    """Return current UTC timestamp truncated to seconds."""
    return datetime.now(tz=UTC).replace(microsecond=0)


def _parse_exact_decimal(value: object) -> Decimal:
    """Parse exact finite Decimal from Decimal, int, str, or finite float (rejecting bool/NaN/Inf)."""
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid decimal value")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Decimal must be finite")
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Float value must be finite")
        return Decimal(str(value))
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Empty string is not a valid decimal")
        try:
            parsed = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal string: {value!r}") from exc
        if not parsed.is_finite():
            raise ValueError("Decimal must be finite")
        return parsed
    raise ValueError(f"Unsupported decimal input type: {type(value).__name__}")


def _validate_currency(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Currency must be a 3-letter ISO-4217 string")
    code = value.strip().upper()
    if not CURRENCY_PATTERN.match(code):
        raise ValueError(f"Invalid ISO-4217 currency code: {value!r}")
    return code


def _validate_slug(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Identifier must be a string")
    cleaned = value.strip()
    if not SLUG_PATTERN.match(cleaned):
        raise ValueError(f"Identifier must be a lowercase slug [a-z0-9_-]: {value!r}")
    return cleaned


def slugify_source_dir(name: str) -> str:
    """Derive a normalized lowercase source_dir slug from an institution display name."""
    cleaned = re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")
    return cleaned or "institution"


type ExactDecimal = Annotated[Decimal, BeforeValidator(_parse_exact_decimal)]
type ValidCurrency = Annotated[str, BeforeValidator(_validate_currency)]
type SlugId = Annotated[str, BeforeValidator(_validate_slug)]


def _validate_ownership_map(ownership: dict[str, Decimal]) -> dict[str, Decimal]:
    if not ownership:
        raise ValueError("ownership must contain at least one household member")
    total = Decimal("0")
    for member_id, weight in ownership.items():
        if weight <= Decimal("0") or weight > Decimal("1"):
            raise ValueError(f"ownership weight for {member_id!r} must be in (0, 1], got {weight}")
        total += weight
    if total != Decimal("1"):
        raise ValueError(f"ownership weights must sum to 1.0 exactly, got {total}")
    return ownership


class StrictModel(BaseModel):
    """Immutable strict Pydantic base model forbidding unknown fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Closed Domain Enums ---


class MemberRole(StrEnum):
    ADULT = "adult"
    DEPENDENT = "dependent"


class AccountType(StrEnum):
    CHECKING = "checking"
    SAVINGS = "savings"
    CREDIT_CARD = "credit_card"
    BROKERAGE = "brokerage"
    RETIREMENT = "retirement"
    LOAN = "loan"


class VirtualAssetCategory(StrEnum):
    REAL_ESTATE = "real_estate"
    VEHICLE = "vehicle"
    OTHER = "other"


class VirtualLiabilityCategory(StrEnum):
    MORTGAGE = "mortgage"
    AUTO_LOAN = "auto_loan"
    PERSONAL_LOAN = "personal_loan"
    OTHER = "other"


class ValuationSource(StrEnum):
    MANUAL = "manual"
    LIFE_EVENT = "life_event"


class CategoryKind(StrEnum):
    INCOME = "income"
    EXPENSE = "expense"
    SAVINGS_INVESTMENT = "savings_investment"
    TRANSFER = "transfer"


class SourceFormat(StrEnum):
    CSV = "csv"
    CSV_PDF_PAIR = "csv_pdf_pair"
    PDF_AI = "pdf_ai"


class CsvProfileKind(StrEnum):
    TRANSACTIONS = "transactions"
    HOLDINGS = "holdings"


class ReconciliationStatus(StrEnum):
    VERIFIED = "verified"
    MISMATCH = "mismatch"
    MANUAL = "manual"
    UNVERIFIED_NO_BALANCE = "unverified_no_balance"


class BalanceSource(StrEnum):
    STATEMENT = "statement"
    MANUAL = "manual"


class AssetClass(StrEnum):
    ETF = "etf"
    EQUITY = "equity"
    MUTUAL_FUND = "mutual_fund"
    BOND = "bond"
    CASH = "cash"
    OTHER = "other"


class PriceSource(StrEnum):
    STATEMENT = "statement"
    DERIVED_FROM_STATEMENT = "derived_from_statement"
    MANUAL = "manual"


class RuleType(StrEnum):
    MERCHANT_MAP = "merchant_map"
    CARD_MEMBER_HINT = "card_member_hint"
    ACCOUNT_DEFAULT = "account_default"
    RECURRING_SERIES = "recurring_series"
    GENERAL_FACT = "general_fact"


class RuleSource(StrEnum):
    USER_CREATED = "user_created"
    USER_CONFIRMED = "user_confirmed"
    USER_OVERRIDE = "user_override"


class FxSource(StrEnum):
    STATEMENT = "statement"
    MANUAL = "manual"
    AUTO = "auto"


class LifeEventType(StrEnum):
    HOME_PURCHASE = "home_purchase"
    VEHICLE = "vehicle"
    WINDFALL = "windfall"
    RENOVATION = "renovation"
    OTHER = "other"


class AiJobType(StrEnum):
    ONBOARD_ACCOUNT = "onboard_account"
    EXTRACT_STATEMENT = "extract_statement"
    CATEGORIZE_BATCH = "categorize_batch"
    RECONCILE_STATEMENT = "reconcile_statement"
    MONTHLY_REVIEW = "monthly_review"


class ReconcilePatchOp(StrEnum):
    ADD_TRANSACTION = "add_transaction"
    REMOVE_TRANSACTION = "remove_transaction"
    UPDATE_TRANSACTION = "update_transaction"
    ADD_HOLDING = "add_holding"
    UPDATE_HOLDING = "update_holding"
    REMOVE_HOLDING = "remove_holding"
    UPDATE_STATEMENT_BALANCES = "update_statement_balances"


class BehaviorStatus(StrEnum):
    ABOVE_BAND = "above_band"
    BELOW_BAND = "below_band"
    TYPICAL = "typical"
    INSUFFICIENT_HISTORY = "insufficient_history"


class ClassificationOrigin(StrEnum):
    OVERRIDE = "override"
    RULE = "rule"
    AI = "ai"
    UNCATEGORIZED = "uncategorized"


# --- User Config ---


class UserPointerConfig(StrictModel):
    """Schema for ~/.config/caspar.yaml."""

    data_dir: str = Field(min_length=1)
    statements_dir: str | None = None


# --- Human-Owned Workspace YAML Models ---


class HouseholdMember(StrictModel):
    member_id: SlugId
    name: str = Field(min_length=1)
    role: MemberRole = MemberRole.ADULT

    @field_validator("member_id")
    @classmethod
    def _reject_reserved(cls, value: str) -> str:
        if value in RESERVED_MEMBER_IDS:
            raise ValueError(f"member_id {value!r} is reserved")
        return value


class HouseholdConfig(StrictModel):
    reporting_currency: Literal["USD"] = "USD"
    statements_dir: str = Field(default="statements", min_length=1)
    members: list[HouseholdMember] = Field(min_length=1)


class Account(StrictModel):
    account_id: SlugId
    name: str = Field(min_length=1)
    institution: str = Field(min_length=1)
    source_dir: SlugId | None = None
    type: AccountType
    subtype: str | None = None
    account_identifiers: list[str] = Field(default_factory=list)
    currency: ValidCurrency = USD
    ownership: dict[SlugId, ExactDecimal]
    default_member_attribution: str = "shared"
    active: bool = True

    def resolved_source_dir(self) -> str:
        """Return configured source_dir slug or derive it from institution."""
        return self.source_dir if self.source_dir is not None else slugify_source_dir(self.institution)

    @field_validator("account_id")
    @classmethod
    def _reject_reserved_account(cls, value: str) -> str:
        if value in RESERVED_ACCOUNT_IDS:
            raise ValueError(f"account_id {value!r} is reserved for built-in virtual accounts")
        return value

    @field_validator("ownership")
    @classmethod
    def _check_ownership(cls, value: dict[str, Decimal]) -> dict[str, Decimal]:
        return _validate_ownership_map(value)


class AccountsConfig(StrictModel):
    accounts: list[Account] = Field(default_factory=list)


class ValuationRecord(StrictModel):
    as_of_date: date
    value: ExactDecimal
    source: ValuationSource = ValuationSource.MANUAL
    notes: str | None = None


class VirtualAssetEntry(StrictModel):
    entry_id: SlugId
    name: str = Field(min_length=1)
    category: VirtualAssetCategory = VirtualAssetCategory.OTHER
    currency: ValidCurrency = USD
    ownership: dict[SlugId, ExactDecimal]
    active: bool = True
    life_event_id: str | None = None
    valuations: list[ValuationRecord] = Field(min_length=1)

    @field_validator("ownership")
    @classmethod
    def _check_ownership(cls, value: dict[str, Decimal]) -> dict[str, Decimal]:
        return _validate_ownership_map(value)

    @field_validator("valuations")
    @classmethod
    def _check_non_negative(cls, value: list[ValuationRecord]) -> list[ValuationRecord]:
        for record in value:
            if record.value < Decimal("0"):
                raise ValueError(f"Virtual Assets valuation must be >= 0, got {record.value} on {record.as_of_date}")
        return value


class VirtualLiabilityEntry(StrictModel):
    entry_id: SlugId
    name: str = Field(min_length=1)
    category: VirtualLiabilityCategory = VirtualLiabilityCategory.OTHER
    currency: ValidCurrency = USD
    ownership: dict[SlugId, ExactDecimal]
    active: bool = True
    life_event_id: str | None = None
    valuations: list[ValuationRecord] = Field(min_length=1)

    @field_validator("ownership")
    @classmethod
    def _check_ownership(cls, value: dict[str, Decimal]) -> dict[str, Decimal]:
        return _validate_ownership_map(value)

    @field_validator("valuations")
    @classmethod
    def _check_non_positive(cls, value: list[ValuationRecord]) -> list[ValuationRecord]:
        for record in value:
            if record.value > Decimal("0"):
                raise ValueError(
                    f"Virtual Liabilities valuation must be <= 0, got {record.value} on {record.as_of_date}"
                )
        return value


class AssetsLiabilitiesConfig(StrictModel):
    assets: list[VirtualAssetEntry] = Field(default_factory=list)
    liabilities: list[VirtualLiabilityEntry] = Field(default_factory=list)


class Category(StrictModel):
    category_id: SlugId
    name: str = Field(min_length=1)
    kind: CategoryKind
    is_system_default: bool = False


class CategoriesConfig(StrictModel):
    categories: list[Category] = Field(min_length=2)


class MemoryRule(StrictModel):
    rule_id: str = Field(min_length=1)
    rule_type: RuleType
    pattern: str = Field(min_length=1)
    category_id: str | None = None
    member_ids: Literal["shared"] | list[str] | None = None
    expected_amount_min: ExactDecimal | None = None
    expected_amount_max: ExactDecimal | None = None
    cadence: str | None = None
    active: bool = True
    source: RuleSource = RuleSource.USER_CREATED
    notes: str | None = None
    updated_at: datetime


class RulesConfig(StrictModel):
    rules: list[MemoryRule] = Field(default_factory=list)


class TransactionOverride(StrictModel):
    txn_id: str = Field(min_length=1)
    override_category_id: str | None = None
    override_member_ids: Literal["shared"] | list[str] | None = None
    is_one_off_exception: bool = False
    override_life_event_id: str | None = None
    notes: str | None = None
    updated_at: datetime


class StatementPaymentLinkSource(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class StatementPaymentStatus(StrEnum):
    PAID_IN_FULL = "paid_in_full"
    PARTIAL = "partial"
    OVERPAID = "overpaid"
    PENDING = "pending"
    UNPAID_OVERDUE = "unpaid_overdue"
    NOT_DUE = "not_due"


class ManualStatementPaymentLink(StrictModel):
    statement_id: str = Field(min_length=1)
    txn_ids: list[str] = Field(min_length=1)
    notes: str | None = None
    updated_at: datetime

    @field_validator("txn_ids")
    @classmethod
    def _validate_unique_txns(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip() for v in value if v.strip()]
        if not cleaned:
            raise ValueError("txn_ids must contain at least one transaction ID")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("txn_ids must not contain duplicates")
        return cleaned


class StatementPaymentLinkRecord(StrictModel):
    statement_id: str = Field(min_length=1)
    txn_id: str = Field(min_length=1)
    source: StatementPaymentLinkSource
    notes: str | None = None
    linked_at: datetime


class OverridesConfig(StrictModel):
    overrides: list[TransactionOverride] = Field(default_factory=list)
    statement_payment_links: list[ManualStatementPaymentLink] = Field(default_factory=list)


class LifeEvent(StrictModel):
    event_id: SlugId
    title: str = Field(min_length=1)
    event_date: date
    event_type: LifeEventType
    notes: str | None = None
    virtual_entry_ids: list[str] = Field(default_factory=list)
    account_ids: list[str] = Field(default_factory=list)
    linked_txn_ids: list[str] = Field(default_factory=list)


class LifeEventsConfig(StrictModel):
    life_events: list[LifeEvent] = Field(default_factory=list)


class FxRate(StrictModel):
    from_currency: ValidCurrency
    to_currency: ValidCurrency = USD
    rate_date: date
    rate: ExactDecimal
    source: FxSource = FxSource.MANUAL

    @model_validator(mode="after")
    def _validate_pair_and_bounds(self) -> Self:
        if self.from_currency == self.to_currency:
            raise ValueError("FX rate from_currency and to_currency must differ")
        if self.rate < MIN_FX_RATE or self.rate > MAX_FX_RATE:
            raise ValueError(f"FX rate {self.rate} out of allowed bounds [{MIN_FX_RATE}, {MAX_FX_RATE}]")
        return self


class FxRatesConfig(StrictModel):
    fx_rates: list[FxRate] = Field(default_factory=list)


class PrivacyConfig(StrictModel):
    """Optional personal PII blocklist stored in config/privacy.yaml (never exported raw)."""

    addresses: list[str] = Field(default_factory=list)
    employers: list[str] = Field(default_factory=list)
    contacts: list[str] = Field(default_factory=list)
    sensitive_terms: list[str] = Field(default_factory=list)
    extra_identifiers: list[str] = Field(default_factory=list)

    @field_validator("addresses", "employers", "contacts", "sensitive_terms", "extra_identifiers")
    @classmethod
    def _validate_non_empty_entries(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for entry in value:
            stripped = entry.strip()
            if not stripped:
                raise ValueError("config/privacy.yaml entries must be non-empty strings")
            cleaned.append(stripped)
        return cleaned


def _check_regex_list(patterns: list[str], field_name: str) -> None:
    for pat in patterns:
        try:
            re.compile(pat)
        except re.error as exc:
            raise ValueError(f"Invalid regex in {field_name}: {pat!r} ({exc})") from exc


def _check_optional_regex(pattern: str | None, field_name: str) -> None:
    if pattern is not None:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"Invalid regex in {field_name}: {pattern!r} ({exc})") from exc


class CsvProfile(StrictModel):
    profile_id: SlugId
    kind: CsvProfileKind = CsvProfileKind.TRANSACTIONS
    source_dir: SlugId | None = None
    account_id: SlugId | None = None
    account_column: str | None = None
    filename_patterns: list[str] = Field(min_length=1)
    delimiter: str = ","
    skip_rows: int = Field(default=0, ge=0)
    has_header: bool = True
    header_row_pattern: str | None = None
    stop_at_blank_row: bool = False
    stop_row_pattern: str | None = None
    table_section: int | None = Field(default=None, ge=1)
    ignore_row_patterns: list[str] = Field(default_factory=list)
    # Transaction CSV columns (kind == transactions)
    date_column: str | None = None
    date_format: str = "%Y-%m-%d"
    date_extract_regex: str | None = None
    slice_to_period: bool = True
    description_column: str | None = None
    amount_column: str | None = None
    negate_amount: bool = False
    debit_column: str | None = None
    credit_column: str | None = None
    category_hint_column: str | None = None
    card_member_column: str | None = None
    running_balance_column: str | None = None
    currency_column: str | None = None
    opening_balance_column: str | None = None
    closing_balance_column: str | None = None
    transfer_row_patterns: list[str] = Field(default_factory=list)
    # Brokerage Positions / Holdings CSV columns (kind == holdings)
    symbol_column: str | None = None
    name_column: str | None = None
    quantity_column: str | None = None
    unit_price_column: str | None = None
    market_value_column: str | None = None
    asset_class_column: str | None = None
    cash_row_patterns: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_profile(self) -> Self:
        has_acct_id = self.account_id is not None
        has_acct_col = self.account_column is not None
        if has_acct_id == has_acct_col:
            raise ValueError("CSV profile must specify either account_id OR account_column (not both)")

        _check_optional_regex(self.header_row_pattern, "header_row_pattern")
        _check_optional_regex(self.stop_row_pattern, "stop_row_pattern")
        _check_optional_regex(self.date_extract_regex, "date_extract_regex")
        _check_regex_list(self.ignore_row_patterns, "ignore_row_patterns")
        _check_regex_list(self.transfer_row_patterns, "transfer_row_patterns")
        _check_regex_list(self.cash_row_patterns, "cash_row_patterns")

        if self.kind == CsvProfileKind.TRANSACTIONS:
            if not self.date_column or not self.description_column:
                raise ValueError("Transactions CSV profile must specify date_column and description_column")
            has_single = self.amount_column is not None
            has_split = self.debit_column is not None and self.credit_column is not None
            if has_single == has_split:
                raise ValueError("CSV profile must specify either amount_column OR both debit_column and credit_column")
        else:
            if (
                (not self.symbol_column and not self.name_column)
                or not self.quantity_column
                or not self.market_value_column
            ):
                raise ValueError(
                    "Holdings CSV profile must specify symbol_column or name_column, "
                    "plus quantity_column and market_value_column"
                )
        return self


# --- Ledger Records (Stored in SQLite) ---


class CompanionFile(StrictModel):
    """Archived companion file metadata (e.g., paired PDF or companion Activity CSV)."""

    path: str = Field(min_length=1)
    sha256: str = Field(min_length=64, max_length=64)


class StatementRecord(StrictModel):
    statement_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    source_format: SourceFormat
    file_sha256: str = Field(min_length=64, max_length=64)
    companion_files: list[CompanionFile] = Field(default_factory=list)
    period_start: date
    period_end: date
    currency: ValidCurrency
    opening_balance: ExactDecimal | None = None
    closing_balance: ExactDecimal | None = None
    total_credits: ExactDecimal | None = None
    total_debits: ExactDecimal | None = None
    reconciliation_status: ReconciliationStatus
    reconciliation_delta: ExactDecimal = Decimal("0.00")
    provenance: str = Field(min_length=1)
    ingested_at: datetime

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.period_start > self.period_end:
            raise ValueError("period_start must be <= period_end")
        return self


class BalanceSnapshot(StrictModel):
    snapshot_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    statement_id: str | None = None
    as_of_date: date
    balance: ExactDecimal
    currency: ValidCurrency
    source: BalanceSource
    notes: str | None = None


class HoldingSnapshot(StrictModel):
    holding_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    statement_id: str | None = None
    as_of_date: date
    symbol: str = Field(min_length=1)
    name: str = Field(min_length=1)
    asset_class: AssetClass
    quantity: ExactDecimal = Field(ge=Decimal("0"))
    unit_price: ExactDecimal = Field(ge=Decimal("0"))
    price_source: PriceSource = PriceSource.STATEMENT
    market_value: ExactDecimal = Field(ge=Decimal("0"))
    currency: ValidCurrency


class TransactionRecord(StrictModel):
    txn_id: str = Field(min_length=1)
    account_id: str = Field(min_length=1)
    statement_id: str = Field(min_length=1)
    posted_date: date
    dedup_fingerprint: str = Field(min_length=1)
    amount: ExactDecimal
    currency: ValidCurrency
    settled_usd_amount: ExactDecimal | None = None
    raw_description: str
    normalized_merchant: str
    card_member_hint: str | None = None
    is_internal_transfer: bool = False
    transfer_pair_id: str | None = None
    life_event_id: str | None = None
    rule_id: str | None = None
    auto_category_id: str | None = None
    auto_member_ids: Literal["shared"] | list[str] | None = None
    ai_category_id: str | None = None
    ai_member_ids: Literal["shared"] | list[str] | None = None
    ai_confidence: ExactDecimal | None = None
    ai_job_id: str | None = None

    @field_validator("ai_confidence")
    @classmethod
    def _check_confidence(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and (value < Decimal("0") or value > Decimal("1")):
            raise ValueError(f"ai_confidence must be in [0, 1], got {value}")
        return value


class ParsedTransaction(StrictModel):
    """Canonical transaction parsed from CSV or AI extraction."""

    posted_date: date
    amount: ExactDecimal
    currency: ValidCurrency
    raw_description: str
    normalized_merchant: str | None = None
    settled_usd_amount: ExactDecimal | None = None
    card_member_hint: str | None = None
    running_balance: ExactDecimal | None = None
    is_profile_transfer: bool = False


class ParsedHolding(StrictModel):
    """Canonical holding parsed from Positions CSV or AI extraction."""

    symbol: str = Field(min_length=1)
    name: str = Field(min_length=1)
    asset_class: AssetClass = AssetClass.OTHER
    quantity: ExactDecimal = Field(ge=Decimal("0"))
    unit_price: ExactDecimal | None = None
    market_value: ExactDecimal = Field(ge=Decimal("0"))
    currency: ValidCurrency


class ParsedStatement(StrictModel):
    """Canonical statement contract shared by deterministic parsers and extract_statement AI jobs."""

    account_id: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    source_format: SourceFormat
    file_sha256: str = Field(min_length=64, max_length=64)
    companion_files: list[CompanionFile] = Field(default_factory=list)
    period_start: date
    period_end: date
    currency: ValidCurrency
    opening_balance: ExactDecimal | None = None
    closing_balance: ExactDecimal | None = None
    total_credits: ExactDecimal | None = None
    total_debits: ExactDecimal | None = None
    transactions: list[ParsedTransaction] = Field(default_factory=list)
    holdings: list[ParsedHolding] = Field(default_factory=list)
    provenance: str = Field(min_length=1)


# --- AI Job Result Contracts (Strict Validation + JSON Schema Export) ---


class PdfSummaryAnchor(StrictModel):
    """Authoritative summary values extracted from a digital PDF's summary pages."""

    period_start: date
    period_end: date
    currency: ValidCurrency
    opening_balance: ExactDecimal | None = None
    closing_balance: ExactDecimal | None = None
    total_credits: ExactDecimal | None = None
    total_debits: ExactDecimal | None = None

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.period_start > self.period_end:
            raise ValueError("period_start must be <= period_end")
        return self


class OnboardCsvProfileProposal(StrictModel):
    """AI-proposed declarative CSV profile linked to a sampled CSV alias in onboard_account."""

    csv_alias: str = Field(min_length=1)
    profile_id: SlugId
    kind: CsvProfileKind = CsvProfileKind.TRANSACTIONS
    source_dir: SlugId | None = None
    account_column: str | None = None
    filename_patterns: list[str] = Field(min_length=1)
    delimiter: str = ","
    skip_rows: int = Field(default=0, ge=0)
    has_header: bool = True
    header_row_pattern: str | None = None
    stop_at_blank_row: bool = False
    stop_row_pattern: str | None = None
    table_section: int | None = Field(default=None, ge=1)
    ignore_row_patterns: list[str] = Field(default_factory=list)
    date_column: str | None = None
    date_format: str = "%Y-%m-%d"
    date_extract_regex: str | None = None
    slice_to_period: bool = True
    description_column: str | None = None
    amount_column: str | None = None
    negate_amount: bool = False
    debit_column: str | None = None
    credit_column: str | None = None
    category_hint_column: str | None = None
    card_member_column: str | None = None
    running_balance_column: str | None = None
    currency_column: str | None = None
    opening_balance_column: str | None = None
    closing_balance_column: str | None = None
    transfer_row_patterns: list[str] = Field(default_factory=list)
    symbol_column: str | None = None
    name_column: str | None = None
    quantity_column: str | None = None
    unit_price_column: str | None = None
    market_value_column: str | None = None
    asset_class_column: str | None = None
    cash_row_patterns: list[str] = Field(default_factory=list)


class OnboardAccountResult(StrictModel):
    """Strict result schema returned by AI chat for `caspar onboard finish`."""

    job_id: str = Field(min_length=1)
    job_type: Literal[AiJobType.ONBOARD_ACCOUNT] = AiJobType.ONBOARD_ACCOUNT
    account_token: str = Field(min_length=1)
    csv_profiles: list[OnboardCsvProfileProposal] = Field(min_length=1)
    pdf_summary: PdfSummaryAnchor


class ExtractedStatementItem(StrictModel):
    pair_id: str = Field(min_length=1)
    account_token: str = Field(min_length=1)
    period_start: date
    period_end: date
    currency: ValidCurrency
    opening_balance: ExactDecimal | None = None
    closing_balance: ExactDecimal | None = None
    total_credits: ExactDecimal | None = None
    total_debits: ExactDecimal | None = None

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.period_start > self.period_end:
            raise ValueError("period_start must be <= period_end")
        return self


class ExtractStatementResult(StrictModel):
    job_id: str = Field(min_length=1)
    job_type: Literal[AiJobType.EXTRACT_STATEMENT] = AiJobType.EXTRACT_STATEMENT
    statements: list[ExtractedStatementItem] = Field(min_length=1)


class CategorizeItem(StrictModel):
    txn_token: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    member_tokens: Literal["shared"] | list[str]
    confidence: ExactDecimal
    rationale: str = Field(min_length=1)

    @field_validator("confidence")
    @classmethod
    def _check_conf(cls, value: Decimal) -> Decimal:
        if value < Decimal("0") or value > Decimal("1"):
            raise ValueError("confidence must be in [0, 1]")
        return value


class ProposedRuleItem(StrictModel):
    pattern: str = Field(min_length=1)
    category_id: str = Field(min_length=1)
    member_tokens: Literal["shared"] | list[str]
    rationale: str = Field(min_length=1)


class CategorizeBatchResult(StrictModel):
    job_id: str = Field(min_length=1)
    job_type: Literal[AiJobType.CATEGORIZE_BATCH] = AiJobType.CATEGORIZE_BATCH
    classifications: list[CategorizeItem]
    proposed_rules: list[ProposedRuleItem] = Field(default_factory=list)


class ReconcilePatch(StrictModel):
    op: ReconcilePatchOp
    item_token: str | None = None
    posted_date: date | None = None
    amount: ExactDecimal | None = None
    currency: ValidCurrency | None = None
    raw_description: str | None = None
    normalized_merchant: str | None = None
    symbol: str | None = None
    name: str | None = None
    asset_class: AssetClass | None = None
    quantity: ExactDecimal | None = None
    unit_price: ExactDecimal | None = None
    market_value: ExactDecimal | None = None
    opening_balance: ExactDecimal | None = None
    closing_balance: ExactDecimal | None = None
    rationale: str = Field(min_length=1)


class ReconcileStatementResult(StrictModel):
    job_id: str = Field(min_length=1)
    job_type: Literal[AiJobType.RECONCILE_STATEMENT] = AiJobType.RECONCILE_STATEMENT
    statement_token: str = Field(min_length=1)
    diagnosis_summary: str = Field(min_length=1)
    patches: list[ReconcilePatch] = Field(default_factory=list)


class ReviewAnomalyItem(StrictModel):
    txn_token: str | None = None
    category_id: str | None = None
    severity: Literal["low", "medium", "high"]
    title: str = Field(min_length=1)
    explanation: str = Field(min_length=1)


class MonthlyReviewResult(StrictModel):
    job_id: str = Field(min_length=1)
    job_type: Literal[AiJobType.MONTHLY_REVIEW] = AiJobType.MONTHLY_REVIEW
    month: str
    digest_markdown: str = Field(min_length=1)
    anomalies: list[ReviewAnomalyItem] = Field(default_factory=list)

    @field_validator("month")
    @classmethod
    def _check_month(cls, value: str) -> str:
        if not MONTH_PATTERN.match(value):
            raise ValueError(f"Invalid YYYY-MM month: {value!r}")
        return value


class StoredMonthlyReview(StrictModel):
    month: str
    job_id: str
    digest_markdown: str
    anomalies: list[ReviewAnomalyItem] = Field(default_factory=list)
    imported_at: datetime


class WorkspaceConfig(StrictModel):
    """Loaded human-owned configuration bundle from config/*.yaml."""

    household: HouseholdConfig
    accounts: AccountsConfig
    assets_liabilities: AssetsLiabilitiesConfig
    categories: CategoriesConfig
    rules: RulesConfig
    overrides: OverridesConfig
    life_events: LifeEventsConfig
    fx_rates: FxRatesConfig
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    csv_profiles: list[CsvProfile] = Field(default_factory=list)


class LoggedInputFile(StrictModel):
    """Input statement or AI result file metadata captured in ops_log.jsonl."""

    role: str = Field(min_length=1)
    path: str = Field(min_length=1)
    sha256: str = Field(min_length=64, max_length=64)


class OperationLogEntry(StrictModel):
    """Append-only durable operation log entry stored in ops_log.jsonl."""

    op_id: str = Field(min_length=1)
    timestamp: datetime
    caspar_version: str = Field(min_length=1)
    git_commit: str | None = None
    command: str = Field(min_length=1)
    argv: list[str]
    inputs: list[LoggedInputFile] = Field(default_factory=list)
    statement_ids: list[str] = Field(default_factory=list)
    job_id: str | None = None
    applied_result_file: str | None = None
    summary: str = Field(min_length=1)
