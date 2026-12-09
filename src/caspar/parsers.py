"""Deterministic profile-driven CSV statement parser, inspector, and CSV+PDF pair discovery."""

from __future__ import annotations

import csv
import fnmatch
import io
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from caspar.models import (
    Account,
    AssetClass,
    CasparError,
    CsvProfile,
    CsvProfileKind,
    ParsedHolding,
    ParsedStatement,
    ParsedTransaction,
    SourceFormat,
    WorkspaceConfig,
)
from caspar.reconcile import compute_file_sha256, normalize_merchant

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_SCHWAB_AS_OF_RE: Final[re.Pattern[str]] = re.compile(r"\s+as\s+of\s+.*$", re.IGNORECASE)
_PLACEHOLDER_CELLS: Final[frozenset[str]] = frozenset({"", "--", "-", "n/a", "na", "null", "none"})


@dataclass(frozen=True, slots=True)
class DiscoveredStatementPair:
    """Auto-discovered CSV + PDF pair sharing a stem inside a statement directory."""

    source_dir: str
    pdf_path: Path
    csv_path: Path | None = None
    positions_csv_path: Path | None = None
    activity_csv_path: Path | None = None


@dataclass(frozen=True, slots=True)
class StatementTreeDiscovery:
    """Recursive statement file discovery across <statements_dir>/<source_dir>/."""

    misplaced_root_files: tuple[Path, ...]
    pairs: tuple[DiscoveredStatementPair, ...]
    unpaired_csvs: tuple[tuple[str, Path], ...]
    unpaired_pdfs: tuple[tuple[str, Path], ...]


def _clean_optional_money_str(raw: str) -> Decimal | None:
    """Normalize a monetary/numeric CSV cell, returning None for empty/placeholder cells."""
    stripped = raw.strip()
    if stripped.lower() in _PLACEHOLDER_CELLS:
        return None
    cleaned = stripped.replace(",", "").replace("$", "").replace("€", "").replace("£", "").replace(" ", "")
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    elif cleaned.endswith("-"):
        cleaned = "-" + cleaned[:-1]
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if not cleaned or cleaned.lower() in _PLACEHOLDER_CELLS:
        return None
    try:
        val = Decimal(cleaned)
    except InvalidOperation as exc:
        raise CasparError(f"Invalid monetary/numeric value {raw!r}") from exc
    if not val.is_finite():
        raise CasparError(f"Non-finite monetary/numeric value {raw!r}")
    return val


def _clean_money_str(raw: str) -> Decimal:
    val = _clean_optional_money_str(raw)
    return Decimal("0") if val is None else val


def _map_asset_class(raw: str | None, *, is_cash: bool = False) -> AssetClass:
    if is_cash:
        return AssetClass.CASH
    if not raw:
        return AssetClass.OTHER
    low = raw.strip().lower()
    if "cash" in low or "money market" in low or "sweep" in low:
        return AssetClass.CASH
    if "etf" in low or "exchange traded" in low:
        return AssetClass.ETF
    if "mutual" in low or "index fund" in low:
        return AssetClass.MUTUAL_FUND
    if "bond" in low or "fixed income" in low or "treasury" in low:
        return AssetClass.BOND
    if "stock" in low or "equity" in low or "equities" in low or "common" in low:
        return AssetClass.EQUITY
    return AssetClass.OTHER


def _section_matches_account(csv_path: Path, profile: CsvProfile, target_account: Account) -> bool:
    """Return True if the profile's table section parses cleanly and contains rows matching target_account."""
    if profile.account_id is not None:
        return profile.account_id == target_account.account_id
    try:
        parsed = parse_csv_statement(csv_path, profile, target_account, allow_empty=False)
    except CasparError:
        return False
    return bool(parsed.holdings or parsed.transactions)


def match_csv_profile(
    csv_path: Path,
    profiles: Sequence[CsvProfile],
    explicit_profile_id: str | None = None,
    *,
    required_kind: CsvProfileKind | None = None,
    target_account: Account | None = None,
    file_source_dir: str | None = None,
    accounts: Sequence[Account] | None = None,
) -> CsvProfile:
    """Match a CSV file to exactly one profile; fail loudly on zero or multiple matches."""
    if explicit_profile_id is not None:
        for prof in profiles:
            if prof.profile_id == explicit_profile_id:
                if required_kind is not None and prof.kind != required_kind:
                    raise CasparError(
                        f"CSV profile {prof.profile_id!r} has kind={prof.kind.value!r}, "
                        f"expected {required_kind.value!r}"
                    )
                if file_source_dir is not None and prof.source_dir is not None and prof.source_dir != file_source_dir:
                    raise CasparError(
                        f"CSV profile {prof.profile_id!r} is scoped to source_dir {prof.source_dir!r}, "
                        f"which conflicts with file source_dir {file_source_dir!r}"
                    )
                return prof
        raise CasparError(f"Unknown CSV profile: {explicit_profile_id!r}")

    acct_dir_by_id = {a.account_id: a.resolved_source_dir() for a in accounts} if accounts is not None else {}
    candidates: list[CsvProfile] = []
    for prof in profiles:
        if required_kind is not None and prof.kind != required_kind:
            continue
        if file_source_dir is not None:
            if prof.source_dir is not None and prof.source_dir != file_source_dir:
                continue
            if (
                prof.account_id is not None
                and prof.account_id in acct_dir_by_id
                and acct_dir_by_id[prof.account_id] != file_source_dir
            ):
                continue
        candidates.append(prof)

    filename = csv_path.name
    matched: list[CsvProfile] = []
    for prof in candidates:
        for pattern in prof.filename_patterns:
            if fnmatch.fnmatch(filename, pattern) or _regex_matches(pattern, filename):
                matched.append(prof)
                break

    if len(matched) > 1 and target_account is not None:
        compatible = [p for p in matched if p.account_id is None or p.account_id == target_account.account_id]
        if len(compatible) == 1:
            return compatible[0]
        if (
            len(compatible) > 1
            and all(p.table_section is not None for p in compatible)
            and len({p.table_section for p in compatible}) == len(compatible)
        ):
            scoped = [p for p in compatible if _section_matches_account(csv_path, p, target_account)]
            if len(scoped) == 1:
                return scoped[0]

    if len(matched) > 1 and file_source_dir is not None:
        explicit_scoped = [p for p in matched if p.source_dir == file_source_dir]
        if len(explicit_scoped) == 1:
            matched = explicit_scoped

    if not matched:
        kind_note = f" (kind={required_kind.value})" if required_kind is not None else ""
        dir_note = f" in source_dir {file_source_dir!r}" if file_source_dir is not None else ""
        raise CasparError(
            f"No CSV profile{kind_note} matched {filename!r}{dir_note}. Add a profile under config/csv_profiles/ "
            "or pass --profile <profile_id>."
        )
    if len(matched) > 1:
        ids = ", ".join(p.profile_id for p in matched)
        raise CasparError(
            f"Ambiguous CSV profile match for {filename!r}: matched multiple profiles ({ids}). "
            "Pass --profile <profile_id>, --account <account_id>, or tighten filename_patterns in config/csv_profiles/."
        )
    return matched[0]


def match_dual_table_profiles(
    csv_path: Path,
    profiles: Sequence[CsvProfile],
    *,
    positions_profile_id: str | None = None,
    activity_profile_id: str | None = None,
    target_account: Account | None = None,
    file_source_dir: str | None = None,
    accounts: Sequence[Account] | None = None,
) -> tuple[CsvProfile, CsvProfile] | None:
    """Detect a stacked dual-table CSV matching both a holdings and a transactions table_section profile."""
    try:
        dual_pos = match_csv_profile(
            csv_path,
            profiles,
            positions_profile_id,
            required_kind=CsvProfileKind.HOLDINGS,
            target_account=target_account,
            file_source_dir=file_source_dir,
            accounts=accounts,
        )
        dual_act = match_csv_profile(
            csv_path,
            profiles,
            activity_profile_id,
            required_kind=CsvProfileKind.TRANSACTIONS,
            target_account=target_account,
            file_source_dir=file_source_dir,
            accounts=accounts,
        )
    except CasparError:
        return None

    if dual_pos.table_section is None or dual_act.table_section is None:
        return None
    if dual_pos.table_section == dual_act.table_section:
        return None
    if (
        dual_pos.account_id is not None
        and dual_act.account_id is not None
        and dual_pos.account_id != dual_act.account_id
    ):
        return None
    return dual_pos, dual_act


def _regex_matches(pattern: str, text: str) -> bool:
    if not (pattern.startswith("^") or pattern.endswith("$")):
        return False
    try:
        return re.search(pattern, text) is not None
    except re.error:
        return False


def _is_blank_csv_row(line: str, delimiter: str = ",") -> bool:
    if not line.strip():
        return True
    try:
        row = next(csv.reader([line], delimiter=delimiter), [])
    except csv.Error:
        return False
    return all(not cell.strip() for cell in row)


def split_csv_sections_with_lines(lines: Sequence[str], delimiter: str = ",") -> list[list[tuple[int, str]]]:
    """Split a CSV file into blank-line-separated non-empty table blocks with 1-based line numbers."""
    sections: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    for line_no, line in enumerate(lines, start=1):
        if _is_blank_csv_row(line, delimiter):
            if current:
                sections.append(current)
                current = []
        else:
            current.append((line_no, line))
    if current:
        sections.append(current)
    return sections


def _split_non_empty_sections(lines: Sequence[str], delimiter: str = ",") -> list[list[str]]:
    """Split a CSV file into blank-line-separated non-empty table blocks (e.g. stacked brokerage CSV)."""
    return [[line for _, line in sec] for sec in split_csv_sections_with_lines(lines, delimiter)]


def _extract_csv_table_lines(text: str, profile: CsvProfile, filename: str) -> list[str]:
    """Slice raw CSV lines according to profile framing (table_section, skip_rows, header/stop patterns)."""
    all_lines = text.splitlines()

    if profile.table_section is not None:
        sections = _split_non_empty_sections(all_lines, profile.delimiter)
        if profile.table_section > len(sections):
            raise CasparError(
                f"CSV {filename!r} has only {len(sections)} non-empty table section(s), "
                f"cannot select table_section={profile.table_section} for profile {profile.profile_id!r}"
            )
        lines = list(sections[profile.table_section - 1])
    else:
        lines = all_lines[profile.skip_rows :] if profile.skip_rows > 0 else list(all_lines)

    if profile.header_row_pattern is not None:
        pat = re.compile(profile.header_row_pattern)
        start_idx: int | None = None
        for idx, line in enumerate(lines):
            if pat.search(line):
                start_idx = idx
                break
        if start_idx is None:
            raise CasparError(
                f"CSV {filename!r} did not match header_row_pattern {profile.header_row_pattern!r} "
                f"for profile {profile.profile_id!r}"
            )
        lines = lines[start_idx:]
    else:
        # Strip leading blank lines so csv.DictReader sees the header row cleanly
        while lines and not lines[0].strip():
            lines.pop(0)

    if not lines:
        return []

    stop_re = re.compile(profile.stop_row_pattern, re.IGNORECASE) if profile.stop_row_pattern is not None else None
    result: list[str] = [lines[0]]
    for line in lines[1:]:
        if profile.stop_at_blank_row and _is_blank_csv_row(line, profile.delimiter):
            break
        if stop_re is not None and stop_re.search(line):
            break
        result.append(line)
    return result


def _parse_csv_date(raw_date: str, profile: CsvProfile, filename: str, row_num: int) -> date:
    cleaned = raw_date.strip()
    if profile.date_extract_regex is not None:
        match = re.search(profile.date_extract_regex, cleaned)
        if match is None:
            raise CasparError(
                f"CSV {filename}:{row_num}: date {raw_date!r} did not match "
                f"date_extract_regex {profile.date_extract_regex!r}"
            )
        cleaned = match.group(1) if match.lastindex else match.group(0)
    else:
        cleaned = _SCHWAB_AS_OF_RE.sub("", cleaned).strip()

    try:
        return datetime.strptime(cleaned, profile.date_format).date()
    except ValueError as exc:
        raise CasparError(
            f"CSV {filename}:{row_num}: date {raw_date!r} (normalized {cleaned!r}) "
            f"does not match {profile.date_format!r}"
        ) from exc


def _normalize_acct_ident(raw: str) -> str:
    return re.sub(r"[\s\-]+", "", raw.strip()).lower()


def _account_matches_cell(raw_acct: str, account: Account) -> bool:
    cleaned = raw_acct.strip()
    if not cleaned:
        return False
    low = cleaned.lower()
    norm_cell = _normalize_acct_ident(cleaned)
    if account.account_id.lower() == low or account.name.lower() == low:
        return True
    for ident in account.account_identifiers:
        ident_clean = ident.strip()
        if not ident_clean:
            continue
        ident_low = ident_clean.lower()
        if ident_low == low or ident_low in low:
            return True
        ident_norm = _normalize_acct_ident(ident_clean)
        if ident_norm and (ident_norm == norm_cell or ident_norm in norm_cell):
            return True
    return False


def _resolve_account_from_cell(raw_acct: str, config: WorkspaceConfig, filename: str, row_num: int) -> Account:
    cleaned = raw_acct.strip()
    if not cleaned:
        raise CasparError(f"CSV {filename}:{row_num}: empty account_column cell")
    matched = [acct for acct in config.accounts.accounts if _account_matches_cell(cleaned, acct)]
    if not matched:
        raise CasparError(
            f"CSV {filename}:{row_num}: account value {cleaned!r} did not match any configured account "
            "or account_identifiers in config/accounts.yaml"
        )
    if len(matched) > 1:
        ids = ", ".join(a.account_id for a in matched)
        raise CasparError(
            f"CSV {filename}:{row_num}: account value {cleaned!r} ambiguously matched multiple accounts ({ids})"
        )
    return matched[0]


def _parse_csv_transactions_rows(
    reader: csv.DictReader[str],
    csv_path: Path,
    profile: CsvProfile,
    target: Account | WorkspaceConfig,
    sha256: str,
    *,
    allow_empty: bool = False,
    source_rel_path: str | None = None,
) -> list[ParsedStatement]:
    assert profile.date_column is not None
    assert profile.description_column is not None
    if reader.fieldnames is None:
        raise CasparError(f"CSV file {csv_path.name!r} has no header row")

    required_cols = [profile.date_column, profile.description_column]
    if profile.account_column is not None:
        required_cols.append(profile.account_column)
    if profile.amount_column is not None:
        required_cols.append(profile.amount_column)
    if profile.debit_column is not None:
        required_cols.append(profile.debit_column)
    if profile.credit_column is not None:
        required_cols.append(profile.credit_column)
    missing_cols = [col for col in required_cols if col not in reader.fieldnames]
    if missing_cols:
        raise CasparError(
            f"CSV {csv_path.name!r} missing expected columns for profile {profile.profile_id!r}: "
            f"{', '.join(missing_cols)}"
        )

    transfer_res = [re.compile(pat, re.IGNORECASE) for pat in profile.transfer_row_patterns]

    txns_by_acct: dict[str, list[ParsedTransaction]] = {}
    accounts_seen: dict[str, Account] = {}
    opening_by_acct: dict[str, Decimal | None] = {}
    closing_by_acct: dict[str, Decimal | None] = {}
    last_running_by_acct: dict[str, Decimal | None] = {}

    if isinstance(target, Account):
        accounts_seen[target.account_id] = target
        txns_by_acct[target.account_id] = []

    for row_num, row in enumerate(reader, start=profile.skip_rows + 2):
        joined = " ".join(v for v in row.values() if isinstance(v, str))
        if not joined.strip():
            continue
        if any(re.search(pat, joined, re.IGNORECASE) for pat in profile.ignore_row_patterns):
            continue

        raw_date = (row.get(profile.date_column) or "").strip()
        if not raw_date:
            continue

        if isinstance(target, Account):
            if profile.account_column is not None:
                raw_acct_cell = row.get(profile.account_column) or ""
                if not _account_matches_cell(raw_acct_cell, target):
                    continue
            account = target
        else:
            assert profile.account_column is not None
            account = _resolve_account_from_cell(row.get(profile.account_column) or "", target, csv_path.name, row_num)
            accounts_seen[account.account_id] = account
            txns_by_acct.setdefault(account.account_id, [])

        posted_date = _parse_csv_date(raw_date, profile, csv_path.name, row_num)
        desc = (row.get(profile.description_column) or "").strip()

        if profile.amount_column is not None:
            amount = _clean_money_str(row.get(profile.amount_column) or "")
            if profile.negate_amount:
                amount = -amount
        else:
            debit = _clean_money_str(row.get(profile.debit_column or "") or "")
            credit = _clean_money_str(row.get(profile.credit_column or "") or "")
            amount = abs(credit) - abs(debit)

        currency = account.currency
        if profile.currency_column is not None:
            raw_cur = (row.get(profile.currency_column) or "").strip().upper()
            if raw_cur:
                currency = raw_cur

        card_hint = (
            (row.get(profile.card_member_column) or "").strip() or None
            if profile.card_member_column is not None
            else None
        )

        running_bal: Decimal | None = None
        if profile.running_balance_column is not None:
            raw_rb = (row.get(profile.running_balance_column) or "").strip()
            running_bal = _clean_optional_money_str(raw_rb)
            if running_bal is not None:
                last_running_by_acct[account.account_id] = running_bal

        if profile.opening_balance_column is not None and opening_by_acct.get(account.account_id) is None:
            raw_ob = (row.get(profile.opening_balance_column) or "").strip()
            ob_val = _clean_optional_money_str(raw_ob)
            if ob_val is not None:
                opening_by_acct[account.account_id] = ob_val

        if profile.closing_balance_column is not None:
            raw_cb = (row.get(profile.closing_balance_column) or "").strip()
            cb_val = _clean_optional_money_str(raw_cb)
            if cb_val is not None:
                closing_by_acct[account.account_id] = cb_val

        is_profile_transfer = any(rx.search(desc) or rx.search(joined) for rx in transfer_res)

        txns_by_acct[account.account_id].append(
            ParsedTransaction(
                posted_date=posted_date,
                amount=amount,
                currency=currency,
                raw_description=desc,
                normalized_merchant=normalize_merchant(desc),
                card_member_hint=card_hint,
                running_balance=running_bal,
                is_profile_transfer=is_profile_transfer,
            )
        )

    statements: list[ParsedStatement] = []
    source_name = source_rel_path or csv_path.name
    for acct_id in sorted(accounts_seen.keys()):
        account = accounts_seen[acct_id]
        txns = txns_by_acct.get(acct_id, [])
        if not txns and not allow_empty:
            raise CasparError(f"CSV file {csv_path.name!r} contained zero parseable transactions")

        closing_bal = closing_by_acct.get(acct_id)
        if closing_bal is None and last_running_by_acct.get(acct_id) is not None:
            closing_bal = last_running_by_acct[acct_id]

        today_fallback = date.today()
        period_start = min((t.posted_date for t in txns), default=today_fallback)
        period_end = max((t.posted_date for t in txns), default=today_fallback)
        statements.append(
            ParsedStatement(
                account_id=account.account_id,
                source_file=source_name,
                source_format=SourceFormat.CSV,
                file_sha256=sha256,
                period_start=period_start,
                period_end=period_end,
                currency=account.currency,
                opening_balance=opening_by_acct.get(acct_id),
                closing_balance=closing_bal,
                transactions=txns,
                holdings=[],
                provenance=f"csv-profile:{profile.profile_id}",
            )
        )
    return statements


def _parse_csv_holdings_rows(
    reader: csv.DictReader[str],
    csv_path: Path,
    profile: CsvProfile,
    target: Account | WorkspaceConfig,
    sha256: str,
    *,
    as_of_date: date | None = None,
    source_rel_path: str | None = None,
) -> list[ParsedStatement]:
    assert profile.symbol_column is not None or profile.name_column is not None
    assert profile.quantity_column is not None
    assert profile.market_value_column is not None
    if reader.fieldnames is None:
        raise CasparError(f"CSV file {csv_path.name!r} has no header row")

    required_cols = [profile.quantity_column, profile.market_value_column]
    if profile.symbol_column is not None:
        required_cols.append(profile.symbol_column)
    elif profile.name_column is not None:
        required_cols.append(profile.name_column)
    if profile.account_column is not None:
        required_cols.append(profile.account_column)
    missing_cols = [col for col in required_cols if col not in reader.fieldnames]
    if missing_cols:
        raise CasparError(
            f"Holdings CSV {csv_path.name!r} missing expected columns for profile {profile.profile_id!r}: "
            f"{', '.join(missing_cols)}"
        )

    cash_res = [re.compile(pat, re.IGNORECASE) for pat in profile.cash_row_patterns]
    holdings_by_acct: dict[str, list[ParsedHolding]] = {}
    accounts_seen: dict[str, Account] = {}
    if isinstance(target, Account):
        accounts_seen[target.account_id] = target
        holdings_by_acct[target.account_id] = []

    for row_num, row in enumerate(reader, start=profile.skip_rows + 2):
        joined = " ".join(v for v in row.values() if isinstance(v, str))
        if not joined.strip():
            continue
        if any(re.search(pat, joined, re.IGNORECASE) for pat in profile.ignore_row_patterns):
            continue

        raw_sym = (row.get(profile.symbol_column) or "").strip() if profile.symbol_column else ""
        raw_name = (row.get(profile.name_column) or "").strip() if profile.name_column else raw_sym
        raw_mv = (row.get(profile.market_value_column) or "").strip()
        mv = _clean_optional_money_str(raw_mv)
        if mv is None:
            continue

        if isinstance(target, Account):
            if profile.account_column is not None:
                raw_acct_cell = row.get(profile.account_column) or ""
                if not _account_matches_cell(raw_acct_cell, target):
                    continue
            account = target
        else:
            assert profile.account_column is not None
            account = _resolve_account_from_cell(row.get(profile.account_column) or "", target, csv_path.name, row_num)
            accounts_seen[account.account_id] = account
            holdings_by_acct.setdefault(account.account_id, [])

        is_cash = raw_sym.upper() == "CASH" or any(
            rx.search(raw_sym) or rx.search(raw_name) or rx.search(joined) for rx in cash_res
        )

        if is_cash:
            symbol = "CASH"
            name = raw_name or raw_sym or "Cash & Sweep"
            qty_final = mv
            price_final: Decimal | None = Decimal("1")
        else:
            sym_source = raw_sym or raw_name
            if not sym_source:
                continue
            symbol = sym_source.rstrip("*").strip().upper()
            name = raw_name or symbol
            qty = _clean_optional_money_str((row.get(profile.quantity_column) or "").strip())
            if qty is None:
                raise CasparError(
                    f"Holdings CSV {csv_path.name}:{row_num}: missing quantity for non-cash symbol {symbol!r}"
                )
            qty_final = qty
            price_final = (
                _clean_optional_money_str(row.get(profile.unit_price_column) or "")
                if profile.unit_price_column is not None
                else None
            )

        raw_ac = (row.get(profile.asset_class_column) or "").strip() if profile.asset_class_column else None
        asset_class = _map_asset_class(raw_ac, is_cash=is_cash)

        currency = account.currency
        if profile.currency_column is not None:
            raw_cur = (row.get(profile.currency_column) or "").strip().upper()
            if raw_cur:
                currency = raw_cur

        holdings_by_acct[account.account_id].append(
            ParsedHolding(
                symbol=symbol,
                name=name,
                asset_class=asset_class,
                quantity=qty_final,
                unit_price=price_final,
                market_value=mv,
                currency=currency,
            )
        )

    snap_date = as_of_date if as_of_date is not None else date.today()
    statements: list[ParsedStatement] = []
    source_name = source_rel_path or csv_path.name
    for acct_id in sorted(accounts_seen.keys()):
        account = accounts_seen[acct_id]
        holds = holdings_by_acct.get(acct_id, [])
        if not holds:
            raise CasparError(f"Holdings CSV file {csv_path.name!r} contained zero parseable holdings")
        total_mv = sum((h.market_value for h in holds), Decimal("0"))
        statements.append(
            ParsedStatement(
                account_id=account.account_id,
                source_file=source_name,
                source_format=SourceFormat.CSV,
                file_sha256=sha256,
                period_start=snap_date,
                period_end=snap_date,
                currency=account.currency,
                opening_balance=None,
                closing_balance=total_mv,
                transactions=[],
                holdings=holds,
                provenance=f"csv-profile:{profile.profile_id}",
            )
        )
    return statements


def _open_csv_dict_reader(csv_path: Path, profile: CsvProfile) -> tuple[csv.DictReader[str], str]:
    raw_bytes = csv_path.read_bytes()
    sha256 = compute_file_sha256(raw_bytes)
    text = raw_bytes.decode("utf-8-sig")
    table_lines = _extract_csv_table_lines(text, profile, csv_path.name)
    if not table_lines:
        raise CasparError(f"CSV file {csv_path.name!r} has no readable table rows")
    reader = csv.DictReader(io.StringIO("\n".join(table_lines)), delimiter=profile.delimiter)
    return reader, sha256


def parse_csv_statements(
    csv_path: Path,
    profile: CsvProfile,
    config: WorkspaceConfig,
    *,
    as_of_date: date | None = None,
    source_rel_path: str | None = None,
) -> list[ParsedStatement]:
    """Parse a single-account or multi-account CSV (transactions or holdings) via a declarative CsvProfile."""
    reader, sha256 = _open_csv_dict_reader(csv_path, profile)
    target: Account | WorkspaceConfig = config
    if profile.account_id is not None:
        acct_map = {a.account_id: a for a in config.accounts.accounts}
        if profile.account_id not in acct_map:
            raise CasparError(
                f"CSV profile {profile.profile_id!r} references unknown account_id {profile.account_id!r}"
            )
        target = acct_map[profile.account_id]

    if profile.kind == CsvProfileKind.HOLDINGS:
        return _parse_csv_holdings_rows(
            reader,
            csv_path,
            profile,
            target,
            sha256,
            as_of_date=as_of_date,
            source_rel_path=source_rel_path,
        )
    return _parse_csv_transactions_rows(
        reader,
        csv_path,
        profile,
        target,
        sha256,
        source_rel_path=source_rel_path,
    )


def parse_csv_statement(
    csv_path: Path,
    profile: CsvProfile,
    account: Account,
    *,
    allow_empty: bool = False,
    as_of_date: date | None = None,
    source_rel_path: str | None = None,
) -> ParsedStatement:
    """Parse a single-account CSV statement (transactions or holdings) using a declarative CsvProfile."""
    reader, sha256 = _open_csv_dict_reader(csv_path, profile)
    if profile.kind == CsvProfileKind.HOLDINGS:
        results = _parse_csv_holdings_rows(
            reader,
            csv_path,
            profile,
            account,
            sha256,
            as_of_date=as_of_date,
            source_rel_path=source_rel_path,
        )
    else:
        results = _parse_csv_transactions_rows(
            reader,
            csv_path,
            profile,
            account,
            sha256,
            allow_empty=allow_empty,
            source_rel_path=source_rel_path,
        )
    return results[0]


def find_unconfigured_accounts_in_csv(
    csv_path: Path,
    profile: CsvProfile,
    config: WorkspaceConfig,
) -> list[str]:
    """Return sorted unique account_column identifiers in csv_path that match no configured account."""
    if profile.account_column is None:
        return []
    reader, _ = _open_csv_dict_reader(csv_path, profile)
    if reader.fieldnames is None or profile.account_column not in reader.fieldnames:
        return []

    has_date_col = profile.date_column is not None and profile.date_column in reader.fieldnames
    has_mv_col = profile.market_value_column is not None and profile.market_value_column in reader.fieldnames

    unmatched: set[str] = set()
    for row in reader:
        joined = " ".join(v for v in row.values() if isinstance(v, str))
        if not joined.strip():
            continue
        if any(re.search(pat, joined, re.IGNORECASE) for pat in profile.ignore_row_patterns):
            continue
        if profile.kind == CsvProfileKind.TRANSACTIONS and has_date_col:
            assert profile.date_column is not None
            if not (row.get(profile.date_column) or "").strip():
                continue
        if profile.kind == CsvProfileKind.HOLDINGS and has_mv_col:
            assert profile.market_value_column is not None
            raw_mv = (row.get(profile.market_value_column) or "").strip()
            if _clean_optional_money_str(raw_mv) is None:
                continue

        raw_cell = (row.get(profile.account_column) or "").strip()
        if not raw_cell:
            continue
        if not any(_account_matches_cell(raw_cell, acct) for acct in config.accounts.accounts):
            unmatched.add(raw_cell)
    return sorted(unmatched)


def inspect_csv_file(csv_path: Path) -> str:
    """Inspect a CSV file's framing, blank-line table sections, header candidates, and head/tail rows."""
    if not csv_path.exists():
        raise CasparError(f"CSV file not found: {csv_path}")
    text = csv_path.read_bytes().decode("utf-8-sig")
    lines = text.splitlines()
    sections = _split_non_empty_sections(lines)

    out: list[str] = [
        f"CSV Inspection: {csv_path.name}",
        f"  Total lines: {len(lines)}",
        f"  Non-empty table sections (blank-line separated): {len(sections)}",
    ]
    for idx, sec in enumerate(sections, start=1):
        first = sec[0]
        parsed_cols = next(csv.reader([first]), [])
        out.append(f"  Section {idx}: {len(sec)} line(s) | first row ({len(parsed_cols)} col(s)): {parsed_cols}")

    out.append("\n--- Head (first 15 lines) ---")
    for idx, line in enumerate(lines[:15], start=1):
        out.append(f"{idx:>4}: {line}")

    if len(lines) > 15:
        out.append("\n--- Tail (last 10 lines) ---")
        tail_start = max(16, len(lines) - 9)
        for idx, line in enumerate(lines[tail_start - 1 :], start=tail_start):
            out.append(f"{idx:>4}: {line}")
    return "\n".join(out)


def discover_statement_files(scan_root: Path, statements_dir: Path) -> StatementTreeDiscovery:
    """Recursively discover stem-paired CSV+PDFs, unpaired CSVs/PDFs, and misplaced root files."""
    root_dir = statements_dir.expanduser().resolve()
    target_dir = scan_root.expanduser().resolve()

    misplaced_root: list[Path] = []
    files_by_dir: dict[Path, list[tuple[str, Path]]] = {}

    if target_dir.is_dir():
        for path in sorted(target_dir.rglob("*")):
            if not path.is_file():
                continue
            resolved_path = path.resolve()
            if not resolved_path.is_relative_to(root_dir):
                continue
            rel = resolved_path.relative_to(root_dir)
            if any(part.startswith(".") for part in rel.parts):
                continue
            suffix = resolved_path.suffix.lower()
            if suffix not in (".csv", ".pdf"):
                continue
            if len(rel.parts) == 1:
                misplaced_root.append(resolved_path)
                continue
            source_dir = rel.parts[0]
            files_by_dir.setdefault(resolved_path.parent, []).append((source_dir, resolved_path))

    misplaced_root.sort(key=lambda p: p.relative_to(root_dir).as_posix())
    pairs: list[DiscoveredStatementPair] = []
    unpaired_csvs: list[tuple[str, Path]] = []
    unpaired_pdfs: list[tuple[str, Path]] = []

    for parent_dir in sorted(files_by_dir.keys(), key=lambda d: d.relative_to(root_dir).as_posix()):
        dir_entries = files_by_dir[parent_dir]
        source_dir = dir_entries[0][0]
        pdfs = {p.stem: p for _, p in dir_entries if p.suffix.lower() == ".pdf"}
        csvs = {p.stem: p for _, p in dir_entries if p.suffix.lower() == ".csv"}
        used_files: set[Path] = set()

        for stem in sorted(pdfs.keys()):
            pdf_p = pdfs[stem]
            pos_p = csvs.get(f"{stem}_positions")
            act_p = csvs.get(f"{stem}_activity")
            exact_csv = csvs.get(stem)

            if pos_p is not None:
                pairs.append(
                    DiscoveredStatementPair(
                        source_dir=source_dir,
                        pdf_path=pdf_p,
                        positions_csv_path=pos_p,
                        activity_csv_path=act_p,
                    )
                )
                used_files.add(pdf_p)
                used_files.add(pos_p)
                if act_p is not None:
                    used_files.add(act_p)
            elif exact_csv is not None:
                pairs.append(
                    DiscoveredStatementPair(
                        source_dir=source_dir,
                        pdf_path=pdf_p,
                        csv_path=exact_csv,
                    )
                )
                used_files.add(pdf_p)
                used_files.add(exact_csv)

        for sdir, p in sorted(dir_entries, key=lambda item: item[1].relative_to(root_dir).as_posix()):
            if p in used_files:
                continue
            if p.suffix.lower() == ".csv":
                unpaired_csvs.append((sdir, p))
            else:
                unpaired_pdfs.append((sdir, p))

    pairs.sort(key=lambda pair: pair.pdf_path.relative_to(root_dir).as_posix())
    unpaired_csvs.sort(key=lambda item: item[1].relative_to(root_dir).as_posix())
    unpaired_pdfs.sort(key=lambda item: item[1].relative_to(root_dir).as_posix())
    return StatementTreeDiscovery(
        misplaced_root_files=tuple(misplaced_root),
        pairs=tuple(pairs),
        unpaired_csvs=tuple(unpaired_csvs),
        unpaired_pdfs=tuple(unpaired_pdfs),
    )
