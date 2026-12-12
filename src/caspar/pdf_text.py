"""Isolated local digital PDF text-layer extraction, probing, and verbatim grounding."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Final

import pdfplumber

from caspar.models import CasparError
from caspar.reconcile import compute_file_sha256

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

MIN_DIGITAL_TEXT_CHARS: Final[int] = 20

_MONEY_TOKEN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\([ \t]*)?(?:[+\-\u2212][ \t]*)?(?:[\$€£][ \t]*)?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,6})?(?:[ \t]*\))?-?"
)

_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_SLASH_DATE_RE: Final[re.Pattern[str]] = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_TEXT_MDY_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.?\s+(\d{1,2})(?:,\s*|\s+)(\d{4})\b",
    re.IGNORECASE,
)
_TEXT_DMY_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(\d{1,2})\s+"
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.?,?\s+(\d{4})\b",
    re.IGNORECASE,
)
_HYPHEN_MDY_RE: Final[re.Pattern[str]] = re.compile(r"\b(\d{1,2})-(\d{1,2})-(\d{4})\b")
_COLUMN_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r" {4,}")
_SUMMARY_MONEY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:[\$€£][ \t]*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,6})?|\b(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2,6}\b)"
)
_SUMMARY_KEYWORD_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:401\(k\)|403\(b\))(?!\w)|"
    r"\b(?:"
    r"balance|beginning|previous|opening|ending|closing|total|subtotal|summary|overview|snapshot|"
    r"net|change|value|"
    r"credits?|debits?|deposits?|withdrawals?|payments?|purchases?|charges?|refunds?|fees?|"
    r"interest|dividends?|gains?|losses?|income|distributions?|contributions?|transfers?|activity|cash|"
    r"statement|period|billing|as\s+of|through|"
    r"account|portfolio|checking|savings|brokerage|credit|card|loan|mortgage|"
    r"ira|roth|401k|403b|529|hsa|retirement|plan|"
    r"holdings|positions|securities|shares|market|equity|equities|etf|bonds?|funds?|"
    r"currency|usd|eur|gbp|cad"
    r")\b",
    re.IGNORECASE,
)

_MONTH_MAP: Final[dict[str, int]] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


@dataclass(frozen=True, slots=True)
class PdfTextExtraction:
    """Strictly typed result of local digital PDF text-layer extraction."""

    page_count: int
    summary_pages_used: int
    summary_text: str
    grounding_numbers: tuple[str, ...]
    grounding_dates: tuple[str, ...]
    summary_lines_kept: int = 0
    summary_lines_total: int = 0


def _normalize_decimal_key(value: Decimal) -> str:
    """Return canonical unsigned string form for verbatim numeric grounding."""
    mag = abs(value)
    if mag == Decimal("0"):
        return "0"
    return format(mag.normalize(), "f")


def _extract_grounding_numbers(text: str) -> tuple[str, ...]:
    """Index all numeric magnitudes appearing verbatim in extracted PDF text."""
    keys: set[str] = set()
    for match in _MONEY_TOKEN_RE.finditer(text):
        raw = match.group(0).strip()
        cleaned = (
            raw.replace("$", "")
            .replace("€", "")
            .replace("£", "")
            .replace(",", "")
            .replace("(", "")
            .replace(")", "")
            .replace("\u2212", "-")
            .replace(" ", "")
            .replace("\t", "")
        )
        if cleaned.endswith("-"):
            cleaned = "-" + cleaned[:-1]
        if not cleaned or cleaned in ("-", "+"):
            continue
        try:
            val = Decimal(cleaned)
        except InvalidOperation:
            continue
        if not val.is_finite():
            continue
        keys.add(_normalize_decimal_key(val))
        keys.add(f"{abs(val):.2f}")
    return tuple(sorted(keys))


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _extract_grounding_dates(text: str) -> tuple[str, ...]:
    """Index all calendar dates appearing verbatim in extracted PDF text as ISO YYYY-MM-DD."""
    found: set[str] = set()

    for match in _ISO_DATE_RE.finditer(text):
        parsed = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if parsed is not None:
            found.add(parsed.isoformat())

    for match in _SLASH_DATE_RE.finditer(text):
        p1, p2, y_raw = int(match.group(1)), int(match.group(2)), int(match.group(3))
        year = 2000 + y_raw if y_raw < 100 else y_raw
        # Support US MM/DD/YYYY and DD/MM/YYYY if unambiguous/valid
        d_us = _safe_date(year, p1, p2)
        if d_us is not None:
            found.add(d_us.isoformat())
        d_eu = _safe_date(year, p2, p1)
        if d_eu is not None:
            found.add(d_eu.isoformat())

    for match in _TEXT_MDY_RE.finditer(text):
        mon = _MONTH_MAP.get(match.group(1).lower())
        if mon is not None:
            parsed = _safe_date(int(match.group(3)), mon, int(match.group(2)))
            if parsed is not None:
                found.add(parsed.isoformat())

    for match in _TEXT_DMY_RE.finditer(text):
        mon = _MONTH_MAP.get(match.group(2).lower())
        if mon is not None:
            parsed = _safe_date(int(match.group(3)), mon, int(match.group(1)))
            if parsed is not None:
                found.add(parsed.isoformat())

    # Also catch hyphenated MM-DD-YYYY
    for match in _HYPHEN_MDY_RE.finditer(text):
        try:
            d = datetime.strptime(match.group(0), "%m-%d-%Y").date()
            found.add(d.isoformat())
        except ValueError:
            pass

    return tuple(sorted(found))


def _has_calendar_date(text: str) -> bool:
    """Return True if text contains a recognized calendar date."""
    return bool(
        _ISO_DATE_RE.search(text)
        or _SLASH_DATE_RE.search(text)
        or _TEXT_MDY_RE.search(text)
        or _TEXT_DMY_RE.search(text)
        or _HYPHEN_MDY_RE.search(text)
    )


def _is_financial_summary_segment(segment: str) -> bool:
    """Allowlist check for a horizontal text segment on a PDF summary page."""
    return bool(_SUMMARY_MONEY_RE.search(segment) or _has_calendar_date(segment) or _SUMMARY_KEYWORD_RE.search(segment))


def _filter_summary_text(page_text: str) -> tuple[str, int, int]:
    """Filter a PDF page's layout text through the financial-summary allowlist before redaction."""
    kept_lines: list[str] = []
    total_lines = 0
    for raw_line in page_text.splitlines():
        if not raw_line.strip():
            continue
        total_lines += 1
        segments = [seg.strip() for seg in _COLUMN_SPLIT_RE.split(raw_line) if seg.strip()]
        kept_segments = [seg for seg in segments if _is_financial_summary_segment(seg)]
        if kept_segments:
            kept_lines.append("    ".join(kept_segments))
    return "\n".join(kept_lines), len(kept_lines), total_lines


def extract_digital_pdf_text(
    pdf_path: Path,
    *,
    summary_pages: int = 2,
) -> PdfTextExtraction:
    """Probe and extract layout-preserved text from a born-digital PDF locally."""
    if not pdf_path.exists():
        raise CasparError(f"PDF file not found: {pdf_path}")
    if summary_pages < 1:
        raise CasparError(f"summary_pages must be >= 1, got {summary_pages}")

    if b"/Encrypt" in pdf_path.read_bytes():
        raise CasparError(
            f"PDF {pdf_path.name!r} is password-protected/encrypted. "
            f"Decrypt locally first (never upload locked PDFs): qpdf --decrypt {pdf_path.name} unlocked.pdf"
        )

    page_texts: list[str] = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            for page in pdf.pages:
                chars = page.chars
                target_page = (
                    page.filter(lambda obj: obj.get("object_type") != "char" or bool(obj.get("upright", True)))
                    if any(bool(ch.get("upright", True)) for ch in chars)
                    else page
                )
                extracted = target_page.extract_text(layout=True)
                if not extracted or not extracted.strip():
                    extracted = target_page.extract_text()
                page_texts.append(str(extracted) if extracted else "")
    except Exception as exc:
        msg = str(exc).lower()
        exc_name = type(exc).__name__.lower()
        if "password" in msg or "encrypt" in msg or "password" in exc_name:
            raise CasparError(
                f"PDF {pdf_path.name!r} is password-protected/encrypted. "
                f"Decrypt locally first (never upload locked PDFs): qpdf --decrypt {pdf_path.name} unlocked.pdf"
            ) from exc
        raise CasparError(f"Failed to read digital PDF {pdf_path.name!r}: {exc}") from exc

    if not page_texts:
        raise CasparError(f"PDF {pdf_path.name!r} contains zero pages.")

    non_ws_chars = sum(len(re.sub(r"\s+", "", txt)) for txt in page_texts)
    if non_ws_chars < MIN_DIGITAL_TEXT_CHARS:
        raise CasparError(
            f"PDF {pdf_path.name!r} appears to be scanned / image-only (embedded text layer has "
            f"{non_ws_chars} non-whitespace chars). Run local OCR first: "
            f"ocrmypdf --skip-text --deskew --rotate-pages --oversample 300 {pdf_path.name} ocr_{pdf_path.name}"
        )

    formatted_pages = [f"--- PAGE {idx} ---\n{txt.rstrip()}" for idx, txt in enumerate(page_texts, start=1)]
    used = min(summary_pages, len(formatted_pages))
    summary_chunks: list[str] = []
    lines_kept_total = 0
    lines_total = 0
    for idx, txt in enumerate(page_texts[:used], start=1):
        filtered, kept_n, total_n = _filter_summary_text(txt)
        lines_kept_total += kept_n
        lines_total += total_n
        if filtered:
            summary_chunks.append(f"--- PAGE {idx} ---\n{filtered}")
    summary_text = "\n\n".join(summary_chunks)
    full_text = "\n\n".join(formatted_pages)

    return PdfTextExtraction(
        page_count=len(page_texts),
        summary_pages_used=used,
        summary_text=summary_text,
        grounding_numbers=_extract_grounding_numbers(full_text),
        grounding_dates=_extract_grounding_dates(full_text),
        summary_lines_kept=lines_kept_total,
        summary_lines_total=lines_total,
    )


def inspect_pdf_file(pdf_path: Path, *, summary_pages: int = 2) -> str:
    """Read-only local inspection of a digital PDF's allowlist-filtered summary text and grounding index."""
    extract = extract_digital_pdf_text(pdf_path, summary_pages=summary_pages)
    sha256 = compute_file_sha256(pdf_path.read_bytes())
    kept = extract.summary_lines_kept
    total = extract.summary_lines_total
    ratio_pct = (kept / total * 100.0) if total > 0 else 0.0
    is_sparse = kept < 3 or (total > 0 and (kept / total) < 0.05)

    out: list[str] = [
        f"PDF Inspection: {pdf_path.name}",
        f"  SHA-256: {sha256}",
        f"  Pages: {extract.page_count} (summary pages inspected: {extract.summary_pages_used})",
        f"  Allowlist line retention (pdf_lines_kept / pdf_lines_total): {kept} / {total} ({ratio_pct:.1f}%)",
    ]
    if is_sparse:
        out.append(
            "  Warning [PDF_SPARSE_SUMMARY_YIELD]: allowlist retained fewer than 3 lines or < 5% of lines; "
            "try increasing --summary-pages if balances appear on later pages."
        )

    out.append("\n--- Upright Allowlist-Filtered Summary Text ---")
    out.append(extract.summary_text if extract.summary_text else "(none)")

    out.append(f"\n--- Indexed Grounding Dates ({len(extract.grounding_dates)}) ---")
    out.append(", ".join(extract.grounding_dates) if extract.grounding_dates else "(none)")

    out.append(f"\n--- Indexed Grounding Numbers ({len(extract.grounding_numbers)}) ---")
    out.append(", ".join(extract.grounding_numbers) if extract.grounding_numbers else "(none)")
    return "\n".join(out)


def verify_verbatim_grounding(
    grounding_numbers: Sequence[str],
    grounding_dates: Sequence[str],
    *,
    amounts: Sequence[tuple[str, Decimal | None]],
    dates: Sequence[tuple[str, date | None]],
    source_label: str,
) -> None:
    """Verify every AI-extracted PDF balance, total, and date appears verbatim in the PDF text layer."""
    num_set = set(grounding_numbers)
    date_set = set(grounding_dates)
    failures: list[str] = []

    for label, val in amounts:
        if val is None:
            continue
        norm_key = _normalize_decimal_key(val)
        fixed_2dp = f"{abs(val):.2f}"
        if norm_key not in num_set and fixed_2dp not in num_set:
            failures.append(f"{label}={val} not found in PDF text layer")

    for label, dt in dates:
        if dt is None:
            continue
        iso = dt.isoformat()
        if iso in date_set:
            continue
        if label == "period_start" and (dt - timedelta(days=1)).isoformat() in date_set:
            continue
        failures.append(f"{label}={iso} not found in PDF text layer")

    if failures:
        joined = "; ".join(failures)
        raise CasparError(
            f"Verbatim PDF text-layer grounding failed for {source_label}: {joined}. "
            "Every AI-extracted balance, total, and date must appear verbatim in the source PDF "
            "(cannot be bypassed with --accept-mismatch)."
        )
