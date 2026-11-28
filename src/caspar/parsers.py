"""Deterministic CSV (profile-driven) and OFX/QFX (SGML 1.x + XML 2.x) statement parsers."""

from __future__ import annotations

import csv
import fnmatch
import io
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

from caspar.models import (
    Account,
    AssetClass,
    CasparError,
    CsvProfile,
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


def _clean_money_str(raw: str) -> Decimal:
    cleaned = raw.strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "")
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    if not cleaned:
        return Decimal("0")
    try:
        val = Decimal(cleaned)
    except InvalidOperation as exc:
        raise CasparError(f"Invalid monetary amount {raw!r}") from exc
    if not val.is_finite():
        raise CasparError(f"Non-finite monetary amount {raw!r}")
    return val


def match_csv_profile(
    csv_path: Path,
    profiles: Sequence[CsvProfile],
    explicit_profile_id: str | None = None,
) -> CsvProfile:
    """Match a CSV file to exactly one profile; fail loudly on zero or multiple matches."""
    if explicit_profile_id is not None:
        for prof in profiles:
            if prof.profile_id == explicit_profile_id:
                return prof
        raise CasparError(f"Unknown CSV profile: {explicit_profile_id!r}")

    filename = csv_path.name
    matched: list[CsvProfile] = []
    for prof in profiles:
        for pattern in prof.filename_patterns:
            if fnmatch.fnmatch(filename, pattern) or _regex_matches(pattern, filename):
                matched.append(prof)
                break

    if not matched:
        raise CasparError(
            f"No CSV profile matched {filename!r}. Add a profile under config/csv_profiles/ "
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


def parse_csv_statement(
    csv_path: Path,
    profile: CsvProfile,
    account: Account,
) -> ParsedStatement:
    """Parse a bank or credit-card CSV statement using a declarative CsvProfile."""
    raw_bytes = csv_path.read_bytes()
    sha256 = compute_file_sha256(raw_bytes)
    text = raw_bytes.decode("utf-8-sig")
    lines = text.splitlines()
    if profile.skip_rows > 0:
        lines = lines[profile.skip_rows :]

    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=profile.delimiter)
    if reader.fieldnames is None:
        raise CasparError(f"CSV file {csv_path.name!r} has no header row")

    required_cols = [profile.date_column, profile.description_column]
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

    txns: list[ParsedTransaction] = []
    opening_bal: Decimal | None = None
    closing_bal: Decimal | None = None
    last_running_bal: Decimal | None = None

    for row_num, row in enumerate(reader, start=profile.skip_rows + 2):
        joined = " ".join(v or "" for v in row.values())
        if not joined.strip():
            continue
        if any(re.search(pat, joined, re.IGNORECASE) for pat in profile.ignore_row_patterns):
            continue

        raw_date = (row.get(profile.date_column) or "").strip()
        if not raw_date:
            continue
        try:
            posted_date = datetime.strptime(raw_date, profile.date_format).date()
        except ValueError as exc:
            raise CasparError(
                f"CSV {csv_path.name}:{row_num}: date {raw_date!r} does not match {profile.date_format!r}"
            ) from exc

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
            if raw_rb:
                running_bal = _clean_money_str(raw_rb)
                last_running_bal = running_bal

        if profile.opening_balance_column is not None and opening_bal is None:
            raw_ob = (row.get(profile.opening_balance_column) or "").strip()
            if raw_ob:
                opening_bal = _clean_money_str(raw_ob)

        if profile.closing_balance_column is not None:
            raw_cb = (row.get(profile.closing_balance_column) or "").strip()
            if raw_cb:
                closing_bal = _clean_money_str(raw_cb)

        txns.append(
            ParsedTransaction(
                posted_date=posted_date,
                amount=amount,
                currency=currency,
                raw_description=desc,
                normalized_merchant=normalize_merchant(desc),
                card_member_hint=card_hint,
                running_balance=running_bal,
            )
        )

    if not txns:
        raise CasparError(f"CSV file {csv_path.name!r} contained zero parseable transactions")

    if closing_bal is None and last_running_bal is not None:
        closing_bal = last_running_bal

    period_start = min(t.posted_date for t in txns)
    period_end = max(t.posted_date for t in txns)
    return ParsedStatement(
        account_id=account.account_id,
        source_file=csv_path.name,
        source_format=SourceFormat.CSV,
        file_sha256=sha256,
        period_start=period_start,
        period_end=period_end,
        currency=account.currency,
        opening_balance=opening_bal,
        closing_balance=closing_bal,
        transactions=txns,
        holdings=[],
        provenance=f"csv-profile:{profile.profile_id}",
    )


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
