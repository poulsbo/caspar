"""Offline Batch AI Job exporter & importer (extract, categorize, reconcile, review)."""

from __future__ import annotations

import json
import re
import uuid
import zipfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, assert_never, assert_type

from pydantic import ValidationError as PydanticValidationError

from caspar.analytics import (
    compute_cash_flow,
    compute_holdings_rollup,
    compute_net_worth,
    resolve_latest_month,
)
from caspar.ingest import commit_parsed_statement
from caspar.models import (
    HIGH_CONFIDENCE_THRESHOLD,
    AiJobType,
    AssetClass,
    BalanceSnapshot,
    BalanceSource,
    CasparError,
    CategorizeBatchResult,
    ClassificationOrigin,
    ExtractStatementResult,
    HoldingSnapshot,
    MonthlyReviewResult,
    ParsedHolding,
    ParsedStatement,
    ParsedTransaction,
    ReconcilePatchOp,
    ReconcileStatementResult,
    ReconciliationStatus,
    ReviewAnomalyItem,
    SourceFormat,
    StoredMonthlyReview,
    TransactionRecord,
    WorkspaceConfig,
)
from caspar.reconcile import (
    build_dedup_fingerprints,
    build_life_event_txn_index,
    compute_file_sha256,
    find_transfer_pairs,
    match_rule_for_transaction,
    normalize_merchant,
    reconcile_statement,
    resolve_effective_classification,
    resolve_holding_unit_price,
)
from caspar.redaction import (
    JobRedactor,
    RedactionMap,
    detokenize_markdown,
    load_redaction_map,
    resolve_member_tokens,
    save_redaction_map,
)
from caspar.workspace import utc_now

if TYPE_CHECKING:
    from collections.abc import Sequence

    from caspar.storage import LedgerStore

SCHEMA_VERSION: Final[str] = "1.0"
DEFAULT_FEW_SHOT_LIMIT: Final[int] = 50
_JSON_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ExportedJobInfo:
    job_id: str
    job_type: AiJobType
    output_path: Path | None
    item_count: int
    pdf_warning: bool


@dataclass(frozen=True, slots=True)
class ImportedJobSummary:
    job_id: str
    job_type: AiJobType
    details: tuple[str, ...]
    proposed_rules_text: tuple[str, ...] = ()


def _new_job_id(prefix: str, month_tag: str | None = None) -> str:
    tag = month_tag if month_tag is not None else utc_now().strftime("%Y-%m")
    return f"{tag}_{prefix}_{uuid.uuid4().hex[:8]}"


def _write_bundle(
    out_path: Path,
    bundle_format: Literal["zip", "md"],
    prompt_md: str,
    schema_obj: dict[str, object],
    payload_obj: dict[str, object],
    attachments: Sequence[tuple[str, Path]] = (),
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    schema_text = json.dumps(schema_obj, indent=2, sort_keys=True)
    payload_text = json.dumps(payload_obj, indent=2, sort_keys=True)

    if bundle_format == "md":
        if attachments:
            raise CasparError(
                "Markdown export format is not supported when PDF attachments are included; use --format zip."
            )
        combined = (
            f"{prompt_md.rstrip()}\n\n"
            "---\n\n"
            "## Expected Output JSON Schema\n\n"
            f"```json\n{schema_text}\n```\n\n"
            "---\n\n"
            "## Redacted Input Payload\n\n"
            f"```json\n{payload_text}\n```\n"
        )
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(combined, encoding="utf-8")
        tmp.replace(out_path)
        return out_path

    tmp_zip = out_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("PROMPT.md", prompt_md)
        zf.writestr("schema.json", schema_text)
        zf.writestr("payload.json", payload_text)
        for att_name, att_path in attachments:
            zf.write(att_path, arcname=f"attachments/{att_name}")
    tmp_zip.replace(out_path)
    return out_path


def _extract_result_json(result_path: Path) -> dict[str, object]:
    if not result_path.exists():
        raise CasparError(f"AI result file not found: {result_path}")
    suffix = result_path.suffix.lower()
    raw_text: str
    if suffix == ".zip":
        with zipfile.ZipFile(result_path, "r") as zf:
            candidates = [n for n in zf.namelist() if n.endswith("result.json")]
            if not candidates:
                candidates = [n for n in zf.namelist() if n.endswith(".json")]
            if not candidates:
                raise CasparError(f"No JSON result found inside zip: {result_path}")
            raw_text = zf.read(candidates[0]).decode("utf-8")
    else:
        content = result_path.read_text(encoding="utf-8").strip()
        if suffix in (".md", ".txt") and not content.startswith("{"):
            match = _JSON_FENCE_RE.search(content)
            if match is None:
                raise CasparError(
                    f"No fenced ```json code block found in {result_path}. "
                    "Ensure the AI output contains a valid JSON object."
                )
            raw_text = match.group(1).strip()
        else:
            raw_text = content

    try:
        parsed: object = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CasparError(f"Malformed JSON in {result_path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CasparError(f"Expected top-level JSON object in {result_path}")
    return {str(k): v for k, v in parsed.items()}


def _build_few_shot_examples(
    config: WorkspaceConfig,
    transactions: Sequence[TransactionRecord],
    redactor: JobRedactor,
    limit: int = DEFAULT_FEW_SHOT_LIMIT,
) -> list[dict[str, object]]:
    """Select curated, post-override, PII-redacted few-shot examples balanced across categories."""
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)

    # Priority tiers: 0 = override, 1 = rule, 2 = high-confidence AI
    candidates: list[tuple[int, str, str, dict[str, object]]] = []
    for txn in transactions:
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        if eff.is_internal_transfer or eff.category_id == "uncategorized":
            continue
        if eff.origin == ClassificationOrigin.OVERRIDE:
            tier = 0
            origin_str = "override"
        elif eff.origin == ClassificationOrigin.RULE:
            tier = 1
            origin_str = "rule"
        elif (
            eff.origin == ClassificationOrigin.AI
            and txn.ai_confidence is not None
            and txn.ai_confidence >= HIGH_CONFIDENCE_THRESHOLD
        ):
            tier = 2
            origin_str = "ai_confirmed"
        else:
            continue

        member_tokens: str | list[str]
        if eff.member_ids == "shared":
            member_tokens = "shared"
        else:
            member_tokens = [redactor.member_token(mid) for mid in eff.member_ids]

        norm_merchant = redactor.redact_text(txn.normalized_merchant)
        dedup_key = f"{norm_merchant.lower()}|{eff.category_id}|{member_tokens}"
        example: dict[str, object] = {
            "normalized_merchant": norm_merchant,
            "raw_description": redactor.redact_text(txn.raw_description),
            "account_token": redactor.account_token(txn.account_id),
            "amount": format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0",
            "currency": txn.currency,
            "effective_category_id": eff.category_id,
            "effective_member_tokens": member_tokens,
            "origin": origin_str,
        }
        candidates.append((tier, txn.posted_date.isoformat(), dedup_key, example))

    # Sort by priority tier ascending, then most recent date descending
    candidates.sort(key=lambda item: (item[0], -int(item[1].replace("-", ""))))

    # Deduplicate and round-robin across categories for balanced representation
    seen_keys: set[str] = set()
    by_category: dict[str, list[dict[str, object]]] = {}
    for _, _, dedup_key, example in candidates:
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        cat_id = str(example["effective_category_id"])
        by_category.setdefault(cat_id, []).append(example)

    selected: list[dict[str, object]] = []
    cat_keys = sorted(by_category.keys())
    idx = 0
    while len(selected) < limit and cat_keys:
        next_keys: list[str] = []
        for cat_id in cat_keys:
            bucket = by_category[cat_id]
            if idx < len(bucket) and len(selected) < limit:
                selected.append(bucket[idx])
                if idx + 1 < len(bucket):
                    next_keys.append(cat_id)
        cat_keys = next_keys
        idx += 1

    return selected


def export_extract_job(
    data_dir: Path,
    config: WorkspaceConfig,
    *,
    pdf_files: Sequence[Path] | None = None,
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export an extract_statement AI job bundle (.zip) for pending PDFs."""
    pdfs = [p.expanduser().resolve() for p in pdf_files] if pdf_files else sorted((data_dir / "inbox").glob("*.pdf"))
    if not pdfs:
        raise CasparError("No PDF statements found in inbox/ (or --file) for extract job.")

    job_id = _new_job_id("extract")
    redactor = JobRedactor(job_id, AiJobType.EXTRACT_STATEMENT.value, config)

    attachments: list[tuple[str, Path]] = []
    attached_names: list[str] = []
    for idx, pdf_path in enumerate(pdfs, start=1):
        if not pdf_path.exists():
            raise CasparError(f"PDF file not found: {pdf_path}")
        safe_name = f"statement_{idx:02d}.pdf"
        redactor.register_source_file(safe_name, str(pdf_path))
        attachments.append((safe_name, pdf_path))
        attached_names.append(safe_name)

    accounts_payload: list[dict[str, object]] = []
    for acct in sorted(config.accounts.accounts, key=lambda a: a.account_id):
        if not acct.active:
            continue
        accounts_payload.append(
            {
                "account_token": redactor.account_token(acct.account_id),
                "type": acct.type.value,
                "currency": acct.currency,
            }
        )

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.EXTRACT_STATEMENT.value,
        "schema_version": SCHEMA_VERSION,
        "attached_files": attached_names,
        "accounts": accounts_payload,
    }
    schema: dict[str, object] = dict(ExtractStatementResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Extract Statement\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Extract structured statement metadata, opening/closing balances, brokerage holdings "
        "(if any), and transactions from each attached PDF.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json` (no extra properties).\n"
        "  2. Use exact `account_token` values from `payload.json` and exact `source_file` names "
        "from `attached_files`.\n"
        "  3. Preserve exact signs: outflows negative (`-`), inflows positive (`+`); "
        "liability balances negative (`-`), asset balances positive (`+`).\n"
        "  4. Ensure arithmetic consistency: `opening_balance + sum(transactions) == closing_balance` "
        "(or `sum(holdings.market_value) == closing_balance`).\n"
        "  5. **Privacy Note:** Caspar redacted all exported metadata; note that raw bank PDFs "
        "may still visually contain printed names/account numbers on the PDF pages.\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}.zip")
    written = _write_bundle(dest, "zip", prompt, schema, payload, attachments=attachments)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.EXTRACT_STATEMENT,
        output_path=written,
        item_count=len(pdfs),
        pdf_warning=True,
    )


def export_categorize_job(
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    month: str | None = None,
    bundle_format: Literal["zip", "md"] = "zip",
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a categorize_batch AI job with redacted unmatched txns and post-override few-shot examples."""
    all_txns = store.get_transactions()
    overrides_by_txn = {o.txn_id: o for o in config.overrides.overrides}
    life_event_by_txn = build_life_event_txn_index(config)

    unmatched: list[TransactionRecord] = []
    for txn in all_txns:
        if month is not None and txn.posted_date.strftime("%Y-%m") != month:
            continue
        eff = resolve_effective_classification(txn, config, overrides_by_txn, life_event_by_txn)
        if eff.is_internal_transfer:
            continue
        if eff.origin in (ClassificationOrigin.OVERRIDE, ClassificationOrigin.RULE):
            continue
        if eff.category_id != "uncategorized":
            continue
        unmatched.append(txn)

    job_id = _new_job_id("categorize", month)
    if not unmatched:
        return ExportedJobInfo(
            job_id=job_id,
            job_type=AiJobType.CATEGORIZE_BATCH,
            output_path=None,
            item_count=0,
            pdf_warning=False,
        )

    redactor = JobRedactor(job_id, AiJobType.CATEGORIZE_BATCH.value, config)

    txns_payload: list[dict[str, object]] = []
    for txn in unmatched:
        txns_payload.append(
            {
                "txn_token": redactor.register_transaction(txn.txn_id),
                "account_token": redactor.account_token(txn.account_id),
                "posted_date": txn.posted_date.isoformat(),
                "amount": format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0",
                "currency": txn.currency,
                "raw_description": redactor.redact_text(txn.raw_description),
                "normalized_merchant": redactor.redact_text(txn.normalized_merchant),
                "card_member_hint": (
                    redactor.redact_text(txn.card_member_hint) if txn.card_member_hint is not None else None
                ),
            }
        )

    active_rules_payload: list[dict[str, object]] = []
    for rule in config.rules.rules:
        if not rule.active:
            continue
        m_tokens: str | list[str] | None
        if rule.member_ids is None:
            m_tokens = None
        elif rule.member_ids == "shared":
            m_tokens = "shared"
        else:
            m_tokens = [redactor.member_token(mid) for mid in rule.member_ids]
        active_rules_payload.append(
            {
                "rule_token": redactor.rule_token(rule.rule_id),
                "rule_type": rule.rule_type.value,
                "pattern": redactor.redact_text(rule.pattern),
                "category_id": rule.category_id,
                "member_tokens": m_tokens,
            }
        )

    members_payload = [
        {"member_token": redactor.member_token(m.member_id), "role": m.role.value}
        for m in sorted(config.household.members, key=lambda m: m.member_id)
    ]
    categories_payload = [
        {"category_id": c.category_id, "name": c.name, "kind": c.kind.value} for c in config.categories.categories
    ]
    few_shot = _build_few_shot_examples(config, all_txns, redactor)

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.CATEGORIZE_BATCH.value,
        "schema_version": SCHEMA_VERSION,
        "members": members_payload,
        "categories": categories_payload,
        "active_rules": active_rules_payload,
        "few_shot_examples": few_shot,
        "transactions": txns_payload,
    }
    schema: dict[str, object] = dict(CategorizeBatchResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Categorize Unmatched Transactions\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Classify every transaction in `payload.json.transactions` into a valid `category_id` "
        'and `member_tokens` (`"shared"` or list of `MEMBER_XX` tokens), using `active_rules` and '
        "`few_shot_examples` (which reflect authoritative human overrides) as guidance.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json`.\n"
        "  2. Reference ONLY exact `txn_token` and `MEMBER_XX` tokens from `payload.json`.\n"
        "  3. Negative outflows MUST NOT be assigned an `income` category.\n"
        "  4. Provide honest `confidence` in `[0, 1]` (`< 0.75` will be flagged for human review).\n"
        "  5. Optionally include `proposed_rules[]` for recurring merchants (never auto-activated).\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = _write_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.CATEGORIZE_BATCH,
        output_path=written,
        item_count=len(unmatched),
        pdf_warning=False,
    )


def export_reconcile_job(
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    statement_id: str,
    bundle_format: Literal["zip", "md"] = "zip",
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a reconcile_statement AI job for a committed statement with mismatch/manual status."""
    stmt = store.get_statement(statement_id)
    if stmt is None:
        raise CasparError(f"Statement not found in ledger: {statement_id!r}")

    stmt_txns = store.get_transactions_for_statement(statement_id)
    stmt_holdings = store.get_holdings_for_statement(statement_id)
    parsed = ParsedStatement(
        account_id=stmt.account_id,
        source_file=Path(stmt.source_file).name,
        source_format=stmt.source_format,
        file_sha256=stmt.file_sha256,
        period_start=stmt.period_start,
        period_end=stmt.period_end,
        currency=stmt.currency,
        opening_balance=stmt.opening_balance,
        closing_balance=stmt.closing_balance,
        transactions=[
            ParsedTransaction(
                posted_date=t.posted_date,
                amount=t.amount,
                currency=t.currency,
                raw_description=t.raw_description,
                normalized_merchant=t.normalized_merchant,
                settled_usd_amount=t.settled_usd_amount,
                card_member_hint=t.card_member_hint,
            )
            for t in stmt_txns
        ],
        holdings=[
            ParsedHolding(
                symbol=h.symbol,
                name=h.name,
                asset_class=h.asset_class,
                quantity=h.quantity,
                unit_price=h.unit_price,
                market_value=h.market_value,
                currency=h.currency,
            )
            for h in stmt_holdings
        ],
        provenance=stmt.provenance,
    )
    recon = reconcile_statement(parsed)

    job_id = _new_job_id("reconcile", stmt.period_end.strftime("%Y-%m"))
    redactor = JobRedactor(job_id, AiJobType.RECONCILE_STATEMENT.value, config)
    stmt_tok = redactor.register_statement(stmt.statement_id)

    txns_payload: list[dict[str, object]] = []
    for idx, txn in enumerate(stmt_txns, start=1):
        line_tok = f"LINE_{idx:04d}"
        redactor.register_reconcile_item(line_tok, txn.txn_id)
        txns_payload.append(
            {
                "item_token": line_tok,
                "posted_date": txn.posted_date.isoformat(),
                "amount": format(txn.amount.normalize(), "f") if txn.amount != Decimal("0") else "0",
                "currency": txn.currency,
                "raw_description": redactor.redact_text(txn.raw_description),
                "normalized_merchant": redactor.redact_text(txn.normalized_merchant),
            }
        )

    holdings_payload: list[dict[str, object]] = []
    for idx, hold in enumerate(stmt_holdings, start=1):
        hold_tok = f"HOLD_{idx:04d}"
        redactor.register_reconcile_item(hold_tok, hold.holding_id)
        holdings_payload.append(
            {
                "item_token": hold_tok,
                "symbol": hold.symbol,
                "name": redactor.redact_text(hold.name),
                "asset_class": hold.asset_class.value,
                "quantity": format(hold.quantity.normalize(), "f"),
                "unit_price": format(hold.unit_price.normalize(), "f"),
                "market_value": format(hold.market_value.normalize(), "f"),
                "currency": hold.currency,
            }
        )

    attachments: list[tuple[str, Path]] = []
    archived_pdf = data_dir / stmt.source_file
    has_pdf = stmt.source_format == SourceFormat.PDF_AI and archived_pdf.exists()
    if has_pdf:
        attachments.append(("statement.pdf", archived_pdf))

    actual_format: Literal["zip", "md"] = "zip" if attachments else bundle_format
    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.RECONCILE_STATEMENT.value,
        "schema_version": SCHEMA_VERSION,
        "statement_token": stmt_tok,
        "account_token": redactor.account_token(stmt.account_id),
        "period_start": stmt.period_start.isoformat(),
        "period_end": stmt.period_end.isoformat(),
        "currency": stmt.currency,
        "opening_balance": (
            format(stmt.opening_balance.normalize(), "f") if stmt.opening_balance is not None else None
        ),
        "closing_balance": (
            format(stmt.closing_balance.normalize(), "f") if stmt.closing_balance is not None else None
        ),
        "reconciliation_delta": format(recon.delta.normalize(), "f"),
        "deterministic_diagnostics": [redactor.redact_text(d) for d in recon.diagnostics],
        "transactions": txns_payload,
        "holdings": holdings_payload,
    }
    schema: dict[str, object] = dict(ReconcileStatementResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Reconcile Statement Mismatch\n\n"
        f"- **Job ID:** `{job_id}`\n"
        "- **Task:** Diagnose why this statement fails mathematical reconciliation and propose exact atomic "
        "`patches[]` (`add_transaction`, `remove_transaction`, `update_transaction`, `add_holding`, "
        "`update_holding`, `remove_holding`, `update_statement_balances`) so deterministic reconciliation passes.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json`.\n"
        "  2. Reference existing rows ONLY by their exact `item_token` (`LINE_XXXX` / `HOLD_XXXX`).\n"
        "  3. Caspar will apply your patches in memory and re-verify exact math before committing.\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if actual_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = _write_bundle(dest, actual_format, prompt, schema, payload, attachments=attachments)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.RECONCILE_STATEMENT,
        output_path=written,
        item_count=len(stmt_txns) + len(stmt_holdings),
        pdf_warning=has_pdf,
    )


def export_review_job(
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    month: str | None = None,
    bundle_format: Literal["zip", "md"] = "zip",
    output_path: Path | None = None,
) -> ExportedJobInfo:
    """Export a monthly_review AI job with pre-computed deterministic metrics and PII redaction."""
    balances = store.get_balances()
    statements = store.get_statements()
    holdings = store.get_holdings()
    transactions = store.get_transactions()
    target_month = month if month is not None else resolve_latest_month(config, balances, transactions)

    nw = compute_net_worth(target_month, "everyone", config, balances, statements)
    h_rollup = compute_holdings_rollup(target_month, "everyone", config, holdings, nw)
    cf = compute_cash_flow(target_month, "everyone", False, config, transactions)

    job_id = _new_job_id("review", target_month)
    redactor = JobRedactor(job_id, AiJobType.MONTHLY_REVIEW.value, config)

    flagged_cats: list[dict[str, object]] = []
    for cat in cf.categories:
        ev_items: list[dict[str, object]] = []
        if cat.status.value == "above_band" or cat.category_id == "uncategorized":
            for ev in cat.evidence:
                ev_items.append(
                    {
                        "txn_token": redactor.register_transaction(ev.txn_id),
                        "posted_date": ev.posted_date.isoformat(),
                        "merchant": redactor.redact_text(ev.merchant),
                        "usd_amount": f"{ev.usd_amount:.2f}",
                    }
                )
        flagged_cats.append(
            {
                "category_id": cat.category_id,
                "category_name": cat.category_name,
                "current_spend_usd": f"{cat.current_spend:.2f}",
                "band_low_usd": f"{cat.band_low:.2f}" if cat.band_low is not None else None,
                "band_high_usd": f"{cat.band_high:.2f}" if cat.band_high is not None else None,
                "status": cat.status.value,
                "evidence": ev_items,
            }
        )

    events_payload = [
        {
            "event_token": redactor.event_token(ev.event_id),
            "event_type": ev.event_type.value,
            "event_date": ev.event_date.isoformat(),
            "title": redactor.redact_text(ev.title),
        }
        for ev in config.life_events.life_events
    ]

    virtual_payload: list[dict[str, object]] = []
    for vr in nw.virtual_entries:
        tok = (
            redactor.asset_token(vr.entry_id)
            if vr.virtual_account == "Assets"
            else redactor.liability_token(vr.entry_id)
        )
        virtual_payload.append(
            {
                "virtual_account": vr.virtual_account,
                "entry_token": tok,
                "category": vr.category,
                "usd_value": f"{vr.usd_value:.2f}",
                "is_stale": vr.is_stale,
            }
        )

    payload: dict[str, object] = {
        "job_id": job_id,
        "job_type": AiJobType.MONTHLY_REVIEW.value,
        "schema_version": SCHEMA_VERSION,
        "month": target_month,
        "net_worth_usd": f"{nw.net_worth:.2f}",
        "mom_delta_usd": f"{nw.mom_delta:.2f}" if nw.mom_delta is not None else None,
        "liquid_cash_usd": f"{nw.liquid_cash:.2f}",
        "invested_usd": f"{(nw.taxable_investments + nw.retirement):.2f}",
        "real_manual_assets_usd": f"{nw.real_manual_assets:.2f}",
        "liabilities_usd": f"{nw.liabilities:.2f}",
        "virtual_entries": virtual_payload,
        "top_holdings": [
            {
                "symbol": h.symbol,
                "usd_value": f"{h.usd_value:.2f}",
                "portfolio_pct": f"{h.portfolio_pct:.1f}",
            }
            for h in h_rollup.rows[:15]
        ],
        "cash_flow": {
            "inflows_usd": f"{cf.current.inflows:.2f}",
            "outflows_usd": f"{cf.current.outflows:.2f}",
            "net_cash_flow_usd": f"{cf.current.net_cash_flow:.2f}",
            "savings_rate_pct": (f"{cf.current.savings_rate:.1f}" if cf.current.savings_rate is not None else None),
            "excluded_one_offs_usd": f"{cf.current.excluded_one_offs:.2f}",
        },
        "category_behavior": flagged_cats,
        "life_events": events_payload,
    }
    schema: dict[str, object] = dict(MonthlyReviewResult.model_json_schema())
    prompt = (
        "# Caspar Offline AI Job — Monthly Financial Review\n\n"
        f"- **Job ID:** `{job_id}`\n"
        f"- **Month:** `{target_month}`\n"
        "- **Task:** Write a calm, concise Markdown digest summarizing the household's financial state "
        "and flag any genuine semantic anomalies based ONLY on the pre-computed deterministic figures.\n"
        "- **Rules:**\n"
        "  1. Output ONLY valid JSON conforming strictly to `schema.json`.\n"
        "  2. Do NOT invent or recalculate numbers; cite figures from `payload.json`.\n"
        "  3. Reference entities ONLY using their opaque tokens (`TXN_*`, `ACCT_*`, `ASSET_*`, `EVENT_*`).\n"
    )

    save_redaction_map(data_dir, redactor.build_map())
    ext = ".md" if bundle_format == "md" else ".zip"
    dest = output_path if output_path is not None else (data_dir / "ai_jobs" / "outbox" / f"{job_id}{ext}")
    written = _write_bundle(dest, bundle_format, prompt, schema, payload)
    return ExportedJobInfo(
        job_id=job_id,
        job_type=AiJobType.MONTHLY_REVIEW,
        output_path=written,
        item_count=len(flagged_cats),
        pdf_warning=False,
    )


def import_ai_job(
    result_path: Path,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool = False,
    dry_run: bool = False,
) -> ImportedJobSummary:
    """Strictly validate, de-tokenize, reconcile, and atomically import an offline AI job result."""
    raw_obj = _extract_result_json(result_path)
    raw_job_id = raw_obj.get("job_id")
    raw_job_type = raw_obj.get("job_type")
    if not isinstance(raw_job_id, str) or not raw_job_id.strip():
        raise CasparError("AI result JSON missing string `job_id`.")
    if not isinstance(raw_job_type, str):
        raise CasparError("AI result JSON missing string `job_type`.")

    try:
        job_type = AiJobType(raw_job_type)
    except ValueError as exc:
        raise CasparError(f"Unsupported AI job_type: {raw_job_type!r}") from exc

    if store.is_ai_job_committed(raw_job_id):
        raise CasparError(f"AI job {raw_job_id!r} has already been committed; refusing duplicate import.")

    rmap = load_redaction_map(data_dir, raw_job_id)
    if rmap.job_type != job_type.value:
        raise CasparError(
            f"Redaction map job_type ({rmap.job_type!r}) does not match result job_type ({job_type.value!r})."
        )

    match job_type:
        case AiJobType.EXTRACT_STATEMENT:
            return _import_extract(
                raw_obj,
                rmap,
                data_dir,
                config,
                store,
                accept_mismatch=accept_mismatch,
                dry_run=dry_run,
            )
        case AiJobType.CATEGORIZE_BATCH:
            return _import_categorize(raw_obj, rmap, config, store, dry_run=dry_run)
        case AiJobType.RECONCILE_STATEMENT:
            return _import_reconcile(raw_obj, rmap, config, store, accept_mismatch=accept_mismatch, dry_run=dry_run)
        case AiJobType.MONTHLY_REVIEW:
            return _import_review(raw_obj, rmap, config, store, dry_run=dry_run)
        case _ as unreachable:
            assert_never(unreachable)


def _import_extract(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    data_dir: Path,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = ExtractStatementResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid extract_statement JSON:\n{exc}") from exc
    assert_type(result, ExtractStatementResult)

    details: list[str] = []
    # Validate all tokens and source files upfront before committing anything
    staged: list[tuple[ParsedStatement, Path | None]] = []
    for item in result.statements:
        if item.account_token not in rmap.accounts:
            raise CasparError(f"Unrecognized account_token {item.account_token!r} in extract result")
        account_id = rmap.accounts[item.account_token]
        if item.source_file not in rmap.source_files:
            raise CasparError(f"Unrecognized source_file {item.source_file!r} in extract result")
        orig_path = Path(rmap.source_files[item.source_file])
        if orig_path.exists():
            sha = compute_file_sha256(orig_path.read_bytes())
            display_name = orig_path.name
        else:
            sha = compute_file_sha256(f"{result.job_id}|{item.source_file}|{account_id}|{item.period_end}".encode())
            display_name = item.source_file

        parsed = ParsedStatement(
            account_id=account_id,
            source_file=display_name,
            source_format=SourceFormat.PDF_AI,
            file_sha256=sha,
            period_start=item.period_start,
            period_end=item.period_end,
            currency=item.currency,
            opening_balance=item.opening_balance,
            closing_balance=item.closing_balance,
            transactions=[
                ParsedTransaction(
                    posted_date=t.posted_date,
                    amount=t.amount,
                    currency=t.currency,
                    raw_description=detokenize_markdown(t.raw_description, rmap),
                    normalized_merchant=(
                        detokenize_markdown(t.normalized_merchant, rmap) if t.normalized_merchant is not None else None
                    ),
                    settled_usd_amount=t.settled_usd_amount,
                    card_member_hint=t.card_member_hint,
                )
                for t in item.transactions
            ],
            holdings=[
                ParsedHolding(
                    symbol=h.symbol,
                    name=h.name,
                    asset_class=h.asset_class,
                    quantity=h.quantity,
                    unit_price=h.unit_price,
                    market_value=h.market_value,
                    currency=h.currency,
                )
                for h in item.holdings
            ],
            provenance=f"ai-extract:{result.job_id}",
        )
        staged.append((parsed, orig_path if orig_path.exists() else None))

    # Pre-check every statement's reconciliation before writing any statement so multi-PDF imports are atomic
    for parsed, _ in staged:
        if store.has_statement_sha256(parsed.file_sha256):
            raise CasparError(f"Duplicate statement rejected: {parsed.source_file!r} was already ingested.")
        recon = reconcile_statement(parsed)
        if recon.status == ReconciliationStatus.MISMATCH and not accept_mismatch:
            diag = "\n".join(f"  - {d}" for d in recon.diagnostics)
            raise CasparError(
                f"PDF extraction reconciliation mismatch on {parsed.source_file!r} "
                f"(delta={recon.delta} {parsed.currency}):\n{diag}\n"
                "Paste this mismatch back into your AI chat to correct result.json, "
                "or pass --accept-mismatch and follow up with `caspar export-ai reconcile`."
            )

    for idx, (parsed, src_path) in enumerate(staged):
        is_last = idx == len(staged) - 1
        summary = commit_parsed_statement(
            parsed,
            src_path,
            data_dir,
            config,
            store,
            accept_mismatch=accept_mismatch,
            dry_run=dry_run,
            ai_job_id_to_commit=result.job_id if is_last else None,
            ai_job_type=AiJobType.EXTRACT_STATEMENT.value if is_last else None,
        )
        details.append(
            f"Committed {summary.source_file} ({summary.statement_id}, {summary.reconciliation_status.value}): "
            f"+{summary.transactions_added} txns, +{summary.holdings_added} holdings"
        )

    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.EXTRACT_STATEMENT,
        details=tuple(details),
    )


def _import_categorize(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = CategorizeBatchResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid categorize_batch JSON:\n{exc}") from exc
    assert_type(result, CategorizeBatchResult)

    category_map = {c.category_id: c for c in config.categories.categories}
    txns_by_id = {t.txn_id: t for t in store.get_transactions()}

    updates: list[tuple[str, str, Literal["shared"] | list[str], Decimal]] = []
    for item in result.classifications:
        if item.txn_token not in rmap.transactions:
            raise CasparError(f"Unrecognized txn_token {item.txn_token!r} (not part of job {result.job_id!r})")
        txn_id = rmap.transactions[item.txn_token]
        txn = txns_by_id.get(txn_id)
        if txn is None:
            raise CasparError(f"Transaction {txn_id!r} no longer exists in ledger/caspar.db")
        cat = category_map.get(item.category_id)
        if cat is None:
            raise CasparError(f"Unknown category_id {item.category_id!r} in classification")
        if txn.amount < Decimal("0") and cat.kind.value == "income":
            raise CasparError(
                f"Invalid classification for {item.txn_token}: negative outflow cannot be "
                f"assigned income category {item.category_id!r}"
            )
        resolved_members = resolve_member_tokens(item.member_tokens, rmap)
        typed_members: Literal["shared"] | list[str] = (
            "shared" if resolved_members == "shared" else list(resolved_members)
        )
        updates.append((txn_id, item.category_id, typed_members, item.confidence))

    proposed_lines: list[str] = []
    for prop in result.proposed_rules:
        if prop.category_id not in category_map:
            raise CasparError(f"Unknown category_id {prop.category_id!r} in proposed_rules")
        resolved_m = resolve_member_tokens(prop.member_tokens, rmap)
        member_flag = "shared" if resolved_m == "shared" else ",".join(resolved_m)
        clean_pattern = detokenize_markdown(prop.pattern, rmap)
        proposed_lines.append(
            f'caspar rule add --type merchant_map --pattern "{clean_pattern}" '
            f"--category {prop.category_id} --member {member_flag}  # {prop.rationale}"
        )

    if not dry_run:
        now = utc_now()
        with store.transaction() as conn:
            for txn_id, cat_id, mems, conf in updates:
                store.update_transaction_ai(conn, txn_id, cat_id, mems, conf, result.job_id)
            store.record_committed_ai_job(conn, result.job_id, AiJobType.CATEGORIZE_BATCH.value, now)

    low_conf_count = sum(1 for _, _, _, conf in updates if conf < Decimal("0.75"))
    details = (
        f"Applied AI classifications to {len(updates)} transaction(s) ({low_conf_count} flagged < 0.75 confidence).",
        "Human overrides in config/overrides.yaml were untouched.",
    )
    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.CATEGORIZE_BATCH,
        details=details,
        proposed_rules_text=tuple(proposed_lines),
    )


def _import_reconcile(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    accept_mismatch: bool,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = ReconcileStatementResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid reconcile_statement JSON:\n{exc}") from exc
    assert_type(result, ReconcileStatementResult)

    if result.statement_token not in rmap.statements:
        raise CasparError(f"Unrecognized statement_token {result.statement_token!r}")
    statement_id = rmap.statements[result.statement_token]
    stmt = store.get_statement(statement_id)
    if stmt is None:
        raise CasparError(f"Statement {statement_id!r} not found in ledger/caspar.db")

    account_map = {a.account_id: a for a in config.accounts.accounts}
    account = account_map[stmt.account_id]

    staged_txns = list(store.get_transactions_for_statement(statement_id))
    staged_holdings = list(store.get_holdings_for_statement(statement_id))
    opening_bal = stmt.opening_balance
    closing_bal = stmt.closing_balance

    for patch in result.patches:
        match patch.op:
            case ReconcilePatchOp.ADD_TRANSACTION:
                if patch.posted_date is None or patch.amount is None or patch.raw_description is None:
                    raise CasparError("add_transaction patch requires posted_date, amount, and raw_description")
                cur = patch.currency or stmt.currency
                desc = detokenize_markdown(patch.raw_description, rmap)
                merchant = normalize_merchant(
                    detokenize_markdown(patch.normalized_merchant, rmap) if patch.normalized_merchant else desc
                )
                staged_txns.append(
                    TransactionRecord(
                        txn_id=f"txn-{uuid.uuid4().hex[:10]}",
                        account_id=stmt.account_id,
                        statement_id=statement_id,
                        posted_date=patch.posted_date,
                        dedup_fingerprint=f"reconcile-{uuid.uuid4().hex[:16]}",
                        amount=patch.amount,
                        currency=cur,
                        raw_description=desc,
                        normalized_merchant=merchant,
                    )
                )
            case ReconcilePatchOp.REMOVE_TRANSACTION:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for remove_transaction: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                staged_txns = [t for t in staged_txns if t.txn_id != target_id]
            case ReconcilePatchOp.UPDATE_TRANSACTION:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for update_transaction: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                updated_txns: list[TransactionRecord] = []
                for t in staged_txns:
                    if t.txn_id == target_id:
                        updates_dict: dict[str, object] = {}
                        if patch.posted_date is not None:
                            updates_dict["posted_date"] = patch.posted_date
                        if patch.amount is not None:
                            updates_dict["amount"] = patch.amount
                        if patch.raw_description is not None:
                            new_desc = detokenize_markdown(patch.raw_description, rmap)
                            updates_dict["raw_description"] = new_desc
                            updates_dict["normalized_merchant"] = normalize_merchant(new_desc)
                        updated_txns.append(t.model_copy(update=updates_dict))
                    else:
                        updated_txns.append(t)
                staged_txns = updated_txns
            case ReconcilePatchOp.ADD_HOLDING:
                if patch.symbol is None or patch.quantity is None or patch.market_value is None:
                    raise CasparError("add_holding patch requires symbol, quantity, and market_value")
                cur = patch.currency or stmt.currency
                ph = ParsedHolding(
                    symbol=patch.symbol.upper(),
                    name=patch.name or patch.symbol.upper(),
                    asset_class=patch.asset_class or AssetClass.OTHER,
                    quantity=patch.quantity,
                    unit_price=patch.unit_price,
                    market_value=patch.market_value,
                    currency=cur,
                )
                u_price, p_src = resolve_holding_unit_price(ph)
                staged_holdings.append(
                    HoldingSnapshot(
                        holding_id=f"hold-{uuid.uuid4().hex[:10]}",
                        account_id=stmt.account_id,
                        statement_id=statement_id,
                        as_of_date=stmt.period_end,
                        symbol=ph.symbol,
                        name=ph.name,
                        asset_class=ph.asset_class,
                        quantity=ph.quantity,
                        unit_price=u_price,
                        price_source=p_src,
                        market_value=ph.market_value,
                        currency=ph.currency,
                    )
                )
            case ReconcilePatchOp.REMOVE_HOLDING:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for remove_holding: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                staged_holdings = [h for h in staged_holdings if h.holding_id != target_id]
            case ReconcilePatchOp.UPDATE_HOLDING:
                if patch.item_token is None or patch.item_token not in rmap.reconcile_items:
                    raise CasparError(f"Unknown item_token for update_holding: {patch.item_token!r}")
                target_id = rmap.reconcile_items[patch.item_token]
                updated_holds: list[HoldingSnapshot] = []
                for h in staged_holdings:
                    if h.holding_id == target_id:
                        h_updates: dict[str, object] = {}
                        if patch.quantity is not None:
                            h_updates["quantity"] = patch.quantity
                        if patch.unit_price is not None:
                            h_updates["unit_price"] = patch.unit_price
                        if patch.market_value is not None:
                            h_updates["market_value"] = patch.market_value
                        updated_holds.append(h.model_copy(update=h_updates))
                    else:
                        updated_holds.append(h)
                staged_holdings = updated_holds
            case ReconcilePatchOp.UPDATE_STATEMENT_BALANCES:
                if patch.opening_balance is not None:
                    opening_bal = patch.opening_balance
                if patch.closing_balance is not None:
                    closing_bal = patch.closing_balance
            case _ as unreachable:
                assert_never(unreachable)

    # Mandatory deterministic re-verification on staged copy
    staged_parsed = ParsedStatement(
        account_id=stmt.account_id,
        source_file=Path(stmt.source_file).name,
        source_format=stmt.source_format,
        file_sha256=stmt.file_sha256,
        period_start=stmt.period_start,
        period_end=stmt.period_end,
        currency=stmt.currency,
        opening_balance=opening_bal,
        closing_balance=closing_bal,
        transactions=[
            ParsedTransaction(
                posted_date=t.posted_date,
                amount=t.amount,
                currency=t.currency,
                raw_description=t.raw_description,
                normalized_merchant=t.normalized_merchant,
                settled_usd_amount=t.settled_usd_amount,
                card_member_hint=t.card_member_hint,
            )
            for t in staged_txns
        ],
        holdings=[
            ParsedHolding(
                symbol=h.symbol,
                name=h.name,
                asset_class=h.asset_class,
                quantity=h.quantity,
                unit_price=h.unit_price,
                market_value=h.market_value,
                currency=h.currency,
            )
            for h in staged_holdings
        ],
        provenance=f"{stmt.provenance}+reconcile:{result.job_id}",
    )
    recon = reconcile_statement(staged_parsed)
    final_status = recon.status
    if recon.status == ReconciliationStatus.MISMATCH:
        if not accept_mismatch:
            diag = "\n".join(f"  - {d}" for d in recon.diagnostics)
            raise CasparError(
                f"Patched statement {statement_id!r} still fails reconciliation "
                f"(remaining delta={recon.delta} {stmt.currency}):\n{diag}"
            )
        final_status = ReconciliationStatus.MANUAL

    # Recompute deterministic fingerprints & rule matches on staged txns while keeping existing txn_ids
    fps = build_dedup_fingerprints(stmt.account_id, staged_parsed.transactions)
    final_txns: list[TransactionRecord] = []
    for txn, fp in zip(staged_txns, fps, strict=True):
        r_id, r_cat, r_mem = match_rule_for_transaction(txn, account, config.rules.rules)
        final_txns.append(
            txn.model_copy(
                update={
                    "dedup_fingerprint": fp,
                    "rule_id": r_id,
                    "auto_category_id": r_cat,
                    "auto_member_ids": r_mem,
                    "is_internal_transfer": txn.is_internal_transfer or r_cat == "internal_transfer",
                }
            )
        )

    final_stmt = stmt.model_copy(
        update={
            "opening_balance": opening_bal,
            "closing_balance": closing_bal,
            "reconciliation_status": final_status,
            "reconciliation_delta": recon.delta,
            "provenance": f"{stmt.provenance}+reconcile:{result.job_id}",
        }
    )
    final_balances: list[BalanceSnapshot] = []
    if closing_bal is not None:
        final_balances.append(
            BalanceSnapshot(
                snapshot_id=f"bal-{uuid.uuid4().hex[:10]}",
                account_id=stmt.account_id,
                statement_id=statement_id,
                as_of_date=stmt.period_end,
                balance=closing_bal,
                currency=stmt.currency,
                source=BalanceSource.STATEMENT,
            )
        )

    if not dry_run:
        now = utc_now()
        other_txns = [t for t in store.get_transactions() if t.statement_id != statement_id]
        pairs = find_transfer_pairs([*other_txns, *final_txns], config)
        with store.transaction() as conn:
            store.replace_statement_bundle(conn, final_stmt, final_balances, staged_holdings, final_txns)
            for txn_a, txn_b in pairs:
                store.update_transaction_transfer(conn, txn_a, True, txn_b)
                store.update_transaction_transfer(conn, txn_b, True, txn_a)
            store.record_committed_ai_job(conn, result.job_id, AiJobType.RECONCILE_STATEMENT.value, now)

    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.RECONCILE_STATEMENT,
        details=(
            f"Reconciled statement {statement_id}: status={final_status.value}, delta={recon.delta}.",
            f"Applied {len(result.patches)} patch(es): {detokenize_markdown(result.diagnosis_summary, rmap)}",
        ),
    )


def _import_review(
    raw_obj: dict[str, object],
    rmap: RedactionMap,
    config: WorkspaceConfig,
    store: LedgerStore,
    *,
    dry_run: bool,
) -> ImportedJobSummary:
    try:
        result = MonthlyReviewResult.model_validate(raw_obj)
    except PydanticValidationError as exc:
        raise CasparError(f"Invalid monthly_review JSON:\n{exc}") from exc
    assert_type(result, MonthlyReviewResult)

    valid_cats = {c.category_id for c in config.categories.categories}
    clean_anomalies: list[ReviewAnomalyItem] = []
    for anomaly in result.anomalies:
        resolved_txn_id: str | None = None
        if anomaly.txn_token is not None:
            if anomaly.txn_token not in rmap.transactions:
                raise CasparError(f"Unrecognized txn_token {anomaly.txn_token!r} in monthly_review anomalies")
            resolved_txn_id = rmap.transactions[anomaly.txn_token]
        if anomaly.category_id is not None and anomaly.category_id not in valid_cats:
            raise CasparError(f"Unknown category_id {anomaly.category_id!r} in monthly_review anomalies")
        clean_anomalies.append(
            ReviewAnomalyItem(
                txn_token=resolved_txn_id,
                category_id=anomaly.category_id,
                severity=anomaly.severity,
                title=detokenize_markdown(anomaly.title, rmap),
                explanation=detokenize_markdown(anomaly.explanation, rmap),
            )
        )

    clean_digest = detokenize_markdown(result.digest_markdown, rmap)
    now = utc_now()
    stored = StoredMonthlyReview(
        month=result.month,
        job_id=result.job_id,
        digest_markdown=clean_digest,
        anomalies=clean_anomalies,
        imported_at=now,
    )

    if not dry_run:
        with store.transaction() as conn:
            store.upsert_monthly_review(conn, stored)
            store.record_committed_ai_job(conn, result.job_id, AiJobType.MONTHLY_REVIEW.value, now)

    return ImportedJobSummary(
        job_id=result.job_id,
        job_type=AiJobType.MONTHLY_REVIEW,
        details=(f"Imported monthly review digest for {result.month} ({len(clean_anomalies)} anomaly flag(s)).",),
    )
