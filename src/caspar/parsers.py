"""Deterministic CSV (profile-driven) and OFX/QFX (SGML 1.x + XML 2.x) statement parsers."""

from __future__ import annotations

import csv
import fnmatch
import io
import re
import xml.etree.ElementTree as ET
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

_OFX_DATE_RE: Final[re.Pattern[str]] = re.compile(r"^(\d{4})(\d{2})(\d{2})")
_SGML_LEAF_RE: Final[re.Pattern[str]] = re.compile(r"<([A-Za-z0-9_.]+)>([^<\r\n]+)(?=\r?\n|\s*<|$)")
_SCHWAB_AS_OF_RE: Final[re.Pattern[str]] = re.compile(r"\s+as\s+of\s+.*$", re.IGNORECASE)
_PLACEHOLDER_CELLS: Final[frozenset[str]] = frozenset({"", "--", "-", "n/a", "na", "null", "none"})


@dataclass(frozen=True, slots=True)
class DiscoveredMode1Pair:
    """Auto-discovered Mode 1 CSV + PDF pair sharing a stem in inbox/."""

    stem: str
    pdf_path: Path
    csv_path: Path | None = None
    positions_csv_path: Path | None = None
    activity_csv_path: Path | None = None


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


def match_csv_profile(
    csv_path: Path,
    profiles: Sequence[CsvProfile],
    explicit_profile_id: str | None = None,
    *,
    required_kind: CsvProfileKind | None = None,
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
                return prof
        raise CasparError(f"Unknown CSV profile: {explicit_profile_id!r}")

    candidates = [p for p in profiles if required_kind is None or p.kind == required_kind]
    filename = csv_path.name
    matched: list[CsvProfile] = []
    for prof in candidates:
        for pattern in prof.filename_patterns:
            if fnmatch.fnmatch(filename, pattern) or _regex_matches(pattern, filename):
                matched.append(prof)
                break

    if not matched:
        kind_note = f" (kind={required_kind.value})" if required_kind is not None else ""
        raise CasparError(
            f"No CSV profile{kind_note} matched {filename!r}. Add a profile under config/csv_profiles/ "
            "or pass --profile <profile_id>."
        )
    if len(matched) > 1:
        ids = ", ".join(p.profile_id for p in matched)
        raise CasparError(
            f"Ambiguous CSV profile match for {filename!r}: matched multiple profiles ({ids}). "
            "Pass --profile <profile_id> or tighten filename_patterns in config/csv_profiles/."
        )
    return matched[0]


def _regex_matches(pattern: str, text: str) -> bool:
    if not (pattern.startswith("^") or pattern.endswith("$")):
        return False
    try:
        return re.search(pattern, text) is not None
    except re.error:
        return False


def _split_non_empty_sections(lines: Sequence[str]) -> list[list[str]]:
    """Split a CSV file into blank-line-separated non-empty table blocks (e.g. Vanguard dual-table CSV)."""
    sections: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if not line.strip() or not line.replace(",", "").strip():
            if current:
                sections.append(current)
                current = []
        else:
            current.append(line)
    if current:
        sections.append(current)
    return sections


def _extract_csv_table_lines(text: str, profile: CsvProfile, filename: str) -> list[str]:
    """Slice raw CSV lines according to profile framing (table_section, skip_rows, header/stop patterns)."""
    all_lines = text.splitlines()

    if profile.table_section is not None:
        sections = _split_non_empty_sections(all_lines)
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
        is_blank = not line.strip() or not line.replace(profile.delimiter, "").strip()
        if profile.stop_at_blank_row and is_blank:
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


def _resolve_account_from_cell(raw_acct: str, config: WorkspaceConfig, filename: str, row_num: int) -> Account:
    cleaned = raw_acct.strip()
    if not cleaned:
        raise CasparError(f"CSV {filename}:{row_num}: empty account_column cell")
    low = cleaned.lower()
    matched: list[Account] = []
    for acct in config.accounts.accounts:
        if acct.account_id.lower() == low or acct.name.lower() == low:
            matched.append(acct)
            continue
        for ident in acct.account_identifiers:
            if ident.strip() and (ident.strip().lower() == low or ident.strip().lower() in low):
                matched.append(acct)
                break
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
    fixed_account: Account | None,
    config: WorkspaceConfig | None,
    sha256: str,
    *,
    allow_empty: bool = False,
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

    if fixed_account is not None:
        accounts_seen[fixed_account.account_id] = fixed_account
        txns_by_acct[fixed_account.account_id] = []

    for row_num, row in enumerate(reader, start=profile.skip_rows + 2):
        joined = " ".join(v or "" for v in row.values() if isinstance(v, str))
        if not joined.strip():
            continue
        if any(re.search(pat, joined, re.IGNORECASE) for pat in profile.ignore_row_patterns):
            continue

        raw_date = (row.get(profile.date_column) or "").strip()
        if not raw_date:
            continue

        if fixed_account is not None:
            account = fixed_account
        else:
            if config is None or profile.account_column is None:
                raise CasparError(f"Multi-account CSV profile {profile.profile_id!r} requires workspace config")
            account = _resolve_account_from_cell(row.get(profile.account_column) or "", config, csv_path.name, row_num)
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
                source_file=csv_path.name,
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
    fixed_account: Account | None,
    config: WorkspaceConfig | None,
    sha256: str,
    *,
    as_of_date: date | None = None,
) -> list[ParsedStatement]:
    assert profile.symbol_column is not None
    assert profile.quantity_column is not None
    assert profile.market_value_column is not None
    if reader.fieldnames is None:
        raise CasparError(f"CSV file {csv_path.name!r} has no header row")

    required_cols = [profile.symbol_column, profile.quantity_column, profile.market_value_column]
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
    if fixed_account is not None:
        accounts_seen[fixed_account.account_id] = fixed_account
        holdings_by_acct[fixed_account.account_id] = []

    for row_num, row in enumerate(reader, start=profile.skip_rows + 2):
        joined = " ".join(v or "" for v in row.values() if isinstance(v, str))
        if not joined.strip():
            continue
        if any(re.search(pat, joined, re.IGNORECASE) for pat in profile.ignore_row_patterns):
            continue

        raw_sym = (row.get(profile.symbol_column) or "").strip()
        raw_name = (row.get(profile.name_column) or "").strip() if profile.name_column else raw_sym
        raw_mv = (row.get(profile.market_value_column) or "").strip()
        mv = _clean_optional_money_str(raw_mv)
        if mv is None:
            continue

        if fixed_account is not None:
            account = fixed_account
        else:
            if config is None or profile.account_column is None:
                raise CasparError(f"Multi-account holdings CSV profile {profile.profile_id!r} requires config")
            account = _resolve_account_from_cell(row.get(profile.account_column) or "", config, csv_path.name, row_num)
            accounts_seen[account.account_id] = account
            holdings_by_acct.setdefault(account.account_id, [])

        is_cash = raw_sym.upper() == "CASH" or any(
            rx.search(raw_sym) or rx.search(raw_name) or rx.search(joined) for rx in cash_res
        )
        raw_qty = (row.get(profile.quantity_column) or "").strip()
        qty = _clean_optional_money_str(raw_qty)
        unit_price = (
            _clean_optional_money_str(row.get(profile.unit_price_column) or "")
            if profile.unit_price_column is not None
            else None
        )

        if is_cash:
            symbol = "CASH"
            name = raw_name or raw_sym or "Cash & Sweep"
            qty_final = mv if qty is None or qty == Decimal("0") else qty
            if qty_final != mv:
                qty_final = mv
            price_final: Decimal | None = Decimal("1")
        else:
            if not raw_sym:
                continue
            symbol = raw_sym.rstrip("*").strip().upper()
            name = raw_name or symbol
            if qty is None:
                raise CasparError(
                    f"Holdings CSV {csv_path.name}:{row_num}: missing quantity for non-cash symbol {symbol!r}"
                )
            qty_final = qty
            price_final = unit_price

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
    for acct_id in sorted(accounts_seen.keys()):
        account = accounts_seen[acct_id]
        holds = holdings_by_acct.get(acct_id, [])
        if not holds:
            raise CasparError(f"Holdings CSV file {csv_path.name!r} contained zero parseable holdings")
        total_mv = sum((h.market_value for h in holds), Decimal("0"))
        statements.append(
            ParsedStatement(
                account_id=account.account_id,
                source_file=csv_path.name,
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


def parse_csv_statements(
    csv_path: Path,
    profile: CsvProfile,
    config: WorkspaceConfig,
    *,
    allow_empty: bool = False,
    as_of_date: date | None = None,
) -> list[ParsedStatement]:
    """Parse a single-account or multi-account CSV (transactions or holdings) via a declarative CsvProfile."""
    raw_bytes = csv_path.read_bytes()
    sha256 = compute_file_sha256(raw_bytes)
    text = raw_bytes.decode("utf-8-sig")
    table_lines = _extract_csv_table_lines(text, profile, csv_path.name)
    if not table_lines:
        raise CasparError(f"CSV file {csv_path.name!r} has no readable table rows")

    fixed_account: Account | None = None
    if profile.account_id is not None:
        acct_map = {a.account_id: a for a in config.accounts.accounts}
        if profile.account_id not in acct_map:
            raise CasparError(
                f"CSV profile {profile.profile_id!r} references unknown account_id {profile.account_id!r}"
            )
        fixed_account = acct_map[profile.account_id]

    reader = csv.DictReader(io.StringIO("\n".join(table_lines)), delimiter=profile.delimiter)
    if profile.kind == CsvProfileKind.HOLDINGS:
        return _parse_csv_holdings_rows(reader, csv_path, profile, fixed_account, config, sha256, as_of_date=as_of_date)
    return _parse_csv_transactions_rows(
        reader, csv_path, profile, fixed_account, config, sha256, allow_empty=allow_empty
    )


def parse_csv_statement(
    csv_path: Path,
    profile: CsvProfile,
    account: Account,
    *,
    allow_empty: bool = False,
    as_of_date: date | None = None,
) -> ParsedStatement:
    """Parse a single-account CSV statement (transactions or holdings) using a declarative CsvProfile."""
    raw_bytes = csv_path.read_bytes()
    sha256 = compute_file_sha256(raw_bytes)
    text = raw_bytes.decode("utf-8-sig")
    table_lines = _extract_csv_table_lines(text, profile, csv_path.name)
    if not table_lines:
        raise CasparError(f"CSV file {csv_path.name!r} has no readable table rows")

    reader = csv.DictReader(io.StringIO("\n".join(table_lines)), delimiter=profile.delimiter)
    if profile.kind == CsvProfileKind.HOLDINGS:
        results = _parse_csv_holdings_rows(reader, csv_path, profile, account, None, sha256, as_of_date=as_of_date)
    else:
        results = _parse_csv_transactions_rows(
            reader, csv_path, profile, account, None, sha256, allow_empty=allow_empty
        )
    return results[0]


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


def discover_inbox_pairs(
    inbox_dir: Path,
) -> tuple[list[DiscoveredMode1Pair], list[Path], list[Path]]:
    """Auto-discover Mode 1 CSV+PDF stem pairs, remaining non-PDF files, and unpaired PDFs in inbox/."""
    files = sorted(p for p in inbox_dir.iterdir() if p.is_file() and not p.name.startswith("."))
    pdfs = {p.stem: p for p in files if p.suffix.lower() == ".pdf"}
    csvs = {p.stem: p for p in files if p.suffix.lower() == ".csv"}

    pairs: list[DiscoveredMode1Pair] = []
    used_files: set[Path] = set()

    for stem in sorted(pdfs.keys()):
        pdf_p = pdfs[stem]
        pos_p = csvs.get(f"{stem}_positions")
        act_p = csvs.get(f"{stem}_activity")
        exact_csv = csvs.get(stem)

        if pos_p is not None:
            pairs.append(
                DiscoveredMode1Pair(
                    stem=stem,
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
            pairs.append(DiscoveredMode1Pair(stem=stem, pdf_path=pdf_p, csv_path=exact_csv))
            used_files.add(pdf_p)
            used_files.add(exact_csv)

    unpaired_other = [p for p in files if p not in used_files and p.suffix.lower() != ".pdf"]
    unpaired_pdfs = [p for p in files if p not in used_files and p.suffix.lower() == ".pdf"]
    return pairs, unpaired_other, unpaired_pdfs


def _ofx_sgml_to_xml(raw_text: str) -> str:
    """Convert OFX 1.x SGML (unclosed leaf tags) or OFX 2.x XML into valid XML."""
    idx = raw_text.upper().find("<OFX")
    if idx < 0:
        raise CasparError("Invalid OFX/QFX file: missing <OFX> root element")
    body = raw_text[idx:].strip()

    def _close_leaf(match: re.Match[str]) -> str:
        tag = match.group(1)
        val = match.group(2).strip()
        tail = body[match.end() :].lstrip()
        already_closed = tail.upper().startswith(f"</{tag.upper()}>")
        escaped = val.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if already_closed:
            return f"<{tag}>{escaped}"
        return f"<{tag}>{escaped}</{tag}>"

    return _SGML_LEAF_RE.sub(_close_leaf, body)


def _parse_ofx_date(raw: str | None) -> date | None:
    if not raw:
        return None
    match = _OFX_DATE_RE.match(raw.strip())
    if match is None:
        return None
    return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _find_text(elem: ET.Element, path: str) -> str | None:
    found = elem.find(path)
    if found is None or found.text is None:
        return None
    val = found.text.strip()
    return val if val else None


def _match_ofx_account(
    acct_id_hint: str | None,
    config: WorkspaceConfig,
    explicit_account_id: str | None,
) -> Account:
    if explicit_account_id is not None:
        for acct in config.accounts.accounts:
            if acct.account_id == explicit_account_id:
                return acct
        raise CasparError(f"Unknown account_id: {explicit_account_id!r}")

    if not acct_id_hint:
        raise CasparError("OFX/QFX file does not specify ACCTID; pass --account <account_id> explicitly.")

    matched = [
        acct
        for acct in config.accounts.accounts
        if acct_id_hint == acct.account_id
        or any(ident == acct_id_hint or acct_id_hint.endswith(ident) for ident in acct.account_identifiers)
    ]
    if not matched:
        raise CasparError(
            f"No configured account matched OFX ACCTID {acct_id_hint!r}. "
            "Add it to account_identifiers in config/accounts.yaml or pass --account <account_id>."
        )
    if len(matched) > 1:
        ids = ", ".join(a.account_id for a in matched)
        raise CasparError(
            f"Ambiguous OFX account match for ACCTID {acct_id_hint!r} ({ids}); pass --account <account_id>."
        )
    return matched[0]


def parse_ofx_statement(
    ofx_path: Path,
    config: WorkspaceConfig,
    explicit_account_id: str | None = None,
) -> ParsedStatement:
    """Parse an OFX or QFX (banking, credit card, or brokerage) statement."""
    raw_bytes = ofx_path.read_bytes()
    sha256 = compute_file_sha256(raw_bytes)
    raw_text = raw_bytes.decode("utf-8-sig", errors="replace")
    xml_body = _ofx_sgml_to_xml(raw_text)

    try:
        root = ET.fromstring(xml_body)
    except ET.ParseError as exc:
        raise CasparError(f"Failed parsing OFX/QFX XML in {ofx_path.name!r}: {exc}") from exc

    source_format = SourceFormat.QFX if ofx_path.suffix.lower() == ".qfx" else SourceFormat.OFX

    # Extract security info map for brokerage statements
    sec_info: dict[str, tuple[str, str]] = {}
    for sec in root.findall(".//SECINFO"):
        uid = _find_text(sec, "SECID/UNIQUEID")
        ticker = _find_text(sec, "TICKER") or uid or "UNKNOWN"
        sec_name = _find_text(sec, "SECNAME") or ticker
        if uid:
            sec_info[uid] = (ticker.upper(), sec_name)

    inv_stmt = root.find(".//INVSTMTRS")
    if inv_stmt is not None:
        return _parse_ofx_investment(inv_stmt, sec_info, ofx_path, sha256, source_format, config, explicit_account_id)

    stmt_rs = root.find(".//STMTRS") or root.find(".//CCSTMTRS")
    if stmt_rs is None:
        raise CasparError(f"OFX/QFX {ofx_path.name!r} contains no STMTRS, CCSTMTRS, or INVSTMTRS")

    acct_hint = _find_text(stmt_rs, ".//ACCTID")
    account = _match_ofx_account(acct_hint, config, explicit_account_id)
    currency = (_find_text(stmt_rs, "CURDEF") or account.currency).upper()

    txns: list[ParsedTransaction] = []
    for st in stmt_rs.findall(".//STMTTRN"):
        dt_posted = _parse_ofx_date(_find_text(st, "DTPOSTED"))
        raw_amt = _find_text(st, "TRNAMT")
        if dt_posted is None or raw_amt is None:
            continue
        amount = _clean_money_str(raw_amt)
        name = _find_text(st, "NAME") or ""
        memo = _find_text(st, "MEMO") or ""
        desc = f"{name} {memo}".strip() if memo and memo not in name else (name or memo)
        txns.append(
            ParsedTransaction(
                posted_date=dt_posted,
                amount=amount,
                currency=currency,
                raw_description=desc,
                normalized_merchant=normalize_merchant(name or desc),
            )
        )

    dt_start = _parse_ofx_date(_find_text(stmt_rs, ".//DTSTART"))
    dt_end = _parse_ofx_date(_find_text(stmt_rs, ".//DTEND"))
    bal_dt = _parse_ofx_date(_find_text(stmt_rs, ".//LEDGERBAL/DTASOF"))
    closing_raw = _find_text(stmt_rs, ".//LEDGERBAL/BALAMT")
    closing_bal = _clean_money_str(closing_raw) if closing_raw is not None else None

    if txns:
        period_start = dt_start or min(t.posted_date for t in txns)
        period_end = dt_end or bal_dt or max(t.posted_date for t in txns)
    elif bal_dt is not None:
        period_start = dt_start or bal_dt
        period_end = dt_end or bal_dt
    else:
        raise CasparError(f"OFX/QFX {ofx_path.name!r} has neither transactions nor balance date")

    return ParsedStatement(
        account_id=account.account_id,
        source_file=ofx_path.name,
        source_format=source_format,
        file_sha256=sha256,
        period_start=period_start,
        period_end=period_end,
        currency=currency,
        opening_balance=None,
        closing_balance=closing_bal,
        transactions=txns,
        holdings=[],
        provenance=f"{source_format.value}-parser",
    )


def _parse_ofx_investment(
    inv_stmt: ET.Element,
    sec_info: dict[str, tuple[str, str]],
    ofx_path: Path,
    sha256: str,
    source_format: SourceFormat,
    config: WorkspaceConfig,
    explicit_account_id: str | None,
) -> ParsedStatement:
    acct_hint = _find_text(inv_stmt, ".//ACCTID")
    account = _match_ofx_account(acct_hint, config, explicit_account_id)
    currency = (_find_text(inv_stmt, "CURDEF") or account.currency).upper()
    as_of = _parse_ofx_date(_find_text(inv_stmt, "DTASOF"))
    if as_of is None:
        raise CasparError(f"Investment OFX/QFX {ofx_path.name!r} missing DTASOF")

    holdings: list[ParsedHolding] = []
    pos_tags = (
        ("POSSTOCK", AssetClass.EQUITY),
        ("POSMF", AssetClass.MUTUAL_FUND),
        ("POSDEBT", AssetClass.BOND),
        ("POSOTHER", AssetClass.ETF),
    )
    for tag, asset_class in pos_tags:
        for pos in inv_stmt.findall(f".//{tag}"):
            uid = _find_text(pos, ".//SECID/UNIQUEID") or "UNKNOWN"
            symbol, name = sec_info.get(uid, (uid.upper(), uid))
            units = _clean_money_str(_find_text(pos, ".//UNITS") or "0")
            unit_price_raw = _find_text(pos, ".//UNITPRICE")
            unit_price = _clean_money_str(unit_price_raw) if unit_price_raw else None
            mkt_val = _clean_money_str(_find_text(pos, ".//MKTVAL") or "0")
            holdings.append(
                ParsedHolding(
                    symbol=symbol,
                    name=name,
                    asset_class=asset_class,
                    quantity=units,
                    unit_price=unit_price,
                    market_value=mkt_val,
                    currency=currency,
                )
            )

    cash_raw = _find_text(inv_stmt, ".//INVBAL/AVAILCASH")
    if cash_raw is not None:
        cash_val = _clean_money_str(cash_raw)
        if cash_val > Decimal("0"):
            holdings.append(
                ParsedHolding(
                    symbol="CASH",
                    name="Cash Sweep",
                    asset_class=AssetClass.CASH,
                    quantity=cash_val,
                    unit_price=Decimal("1"),
                    market_value=cash_val,
                    currency=currency,
                )
            )

    closing_bal = sum((h.market_value for h in holdings), Decimal("0"))
    return ParsedStatement(
        account_id=account.account_id,
        source_file=ofx_path.name,
        source_format=source_format,
        file_sha256=sha256,
        period_start=as_of,
        period_end=as_of,
        currency=currency,
        opening_balance=None,
        closing_balance=closing_bal,
        transactions=[],
        holdings=holdings,
        provenance=f"{source_format.value}-parser",
    )
