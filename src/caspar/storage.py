"""ACID SQLite 3 ledger storage and plain-text CSV export for Caspar."""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Literal, assert_type

from caspar.models import (
    AssetClass,
    BalanceSnapshot,
    BalanceSource,
    CasparError,
    CompanionFile,
    HoldingSnapshot,
    PriceSource,
    ReconciliationStatus,
    ReviewAnomalyItem,
    SourceFormat,
    StatementPaymentLinkRecord,
    StatementPaymentLinkSource,
    StatementRecord,
    StoredMonthlyReview,
    TransactionRecord,
    format_decimal,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from pathlib import Path

SCHEMA_VERSION: Final[int] = 1

_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS statements (
    statement_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    source_format TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    companion_files_json TEXT NOT NULL DEFAULT '[]',
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    currency TEXT NOT NULL,
    opening_balance TEXT,
    closing_balance TEXT,
    total_credits TEXT,
    total_debits TEXT,
    reconciliation_status TEXT NOT NULL,
    reconciliation_delta TEXT NOT NULL,
    provenance TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    UNIQUE(account_id, file_sha256, period_end)
);

CREATE TABLE IF NOT EXISTS balances (
    snapshot_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    statement_id TEXT REFERENCES statements(statement_id) ON DELETE CASCADE,
    as_of_date TEXT NOT NULL,
    balance TEXT NOT NULL,
    currency TEXT NOT NULL,
    source TEXT NOT NULL,
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_balances_acct_date ON balances(account_id, as_of_date);

CREATE TABLE IF NOT EXISTS holdings (
    holding_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    statement_id TEXT REFERENCES statements(statement_id) ON DELETE CASCADE,
    as_of_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    quantity TEXT NOT NULL,
    unit_price TEXT NOT NULL,
    price_source TEXT NOT NULL,
    market_value TEXT NOT NULL,
    currency TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_holdings_acct_date ON holdings(account_id, as_of_date);

CREATE TABLE IF NOT EXISTS transactions (
    txn_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    statement_id TEXT NOT NULL REFERENCES statements(statement_id) ON DELETE CASCADE,
    posted_date TEXT NOT NULL,
    dedup_fingerprint TEXT NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    settled_usd_amount TEXT,
    raw_description TEXT NOT NULL,
    normalized_merchant TEXT NOT NULL,
    card_member_hint TEXT,
    is_internal_transfer INTEGER NOT NULL DEFAULT 0,
    transfer_pair_id TEXT,
    life_event_id TEXT,
    rule_id TEXT,
    auto_category_id TEXT,
    auto_member_ids TEXT,
    ai_category_id TEXT,
    ai_member_ids TEXT,
    ai_confidence TEXT,
    ai_job_id TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_txns_acct_fp ON transactions(account_id, dedup_fingerprint);
CREATE INDEX IF NOT EXISTS idx_txns_date ON transactions(posted_date);

CREATE TABLE IF NOT EXISTS committed_ai_jobs (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    committed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monthly_reviews (
    month TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    digest_markdown TEXT NOT NULL,
    anomalies_json TEXT NOT NULL,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS statement_payment_links (
    statement_id TEXT NOT NULL REFERENCES statements(statement_id) ON DELETE CASCADE,
    txn_id TEXT NOT NULL REFERENCES transactions(txn_id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    notes TEXT,
    linked_at TEXT NOT NULL,
    PRIMARY KEY (statement_id, txn_id)
);

CREATE INDEX IF NOT EXISTS idx_stmt_pay_links_txn ON statement_payment_links(txn_id);
"""


def _opt_dec_to_text(value: Decimal | None) -> str | None:
    return None if value is None else format_decimal(value)


def _companions_to_json(companions: Sequence[CompanionFile]) -> str:
    return json.dumps([c.model_dump(mode="json") for c in companions], sort_keys=True)


def _members_to_text(value: Literal["shared"] | list[str] | None) -> str | None:
    if value is None or value == "shared":
        return value
    return "|".join(value)


def _text_to_members(value: str | None) -> Literal["shared"] | list[str] | None:
    if not value:
        return None
    if value == "shared":
        return "shared"
    return [part for part in value.split("|") if part]


def _req_str(row: sqlite3.Row, col: str) -> str:
    val: object = row[col]
    if not isinstance(val, str):
        raise CasparError(f"Expected TEXT for column {col!r}, got {type(val).__name__}")
    return val


def _opt_str(row: sqlite3.Row, col: str) -> str | None:
    val: object = row[col]
    if val is None:
        return None
    if not isinstance(val, str):
        raise CasparError(f"Expected optional TEXT for column {col!r}, got {type(val).__name__}")
    return val


def _req_dec(row: sqlite3.Row, col: str) -> Decimal:
    return Decimal(_req_str(row, col))


def _opt_dec(row: sqlite3.Row, col: str) -> Decimal | None:
    raw = _opt_str(row, col)
    return None if raw is None else Decimal(raw)


def _req_bool(row: sqlite3.Row, col: str) -> bool:
    val: object = row[col]
    if not isinstance(val, int):
        raise CasparError(f"Expected INTEGER bool for column {col!r}, got {type(val).__name__}")
    return val != 0


def _row_to_statement(row: sqlite3.Row) -> StatementRecord:
    raw_comp: object = json.loads(_opt_str(row, "companion_files_json") or "[]")
    companions = [CompanionFile.model_validate(item) for item in raw_comp] if isinstance(raw_comp, list) else []
    return StatementRecord(
        statement_id=_req_str(row, "statement_id"),
        account_id=_req_str(row, "account_id"),
        source_file=_req_str(row, "source_file"),
        source_format=SourceFormat(_req_str(row, "source_format")),
        file_sha256=_req_str(row, "file_sha256"),
        companion_files=companions,
        period_start=date.fromisoformat(_req_str(row, "period_start")),
        period_end=date.fromisoformat(_req_str(row, "period_end")),
        currency=_req_str(row, "currency"),
        opening_balance=_opt_dec(row, "opening_balance"),
        closing_balance=_opt_dec(row, "closing_balance"),
        total_credits=_opt_dec(row, "total_credits"),
        total_debits=_opt_dec(row, "total_debits"),
        reconciliation_status=ReconciliationStatus(_req_str(row, "reconciliation_status")),
        reconciliation_delta=_req_dec(row, "reconciliation_delta"),
        provenance=_req_str(row, "provenance"),
        ingested_at=datetime.fromisoformat(_req_str(row, "ingested_at")),
    )


def _row_to_balance(row: sqlite3.Row) -> BalanceSnapshot:
    return BalanceSnapshot(
        snapshot_id=_req_str(row, "snapshot_id"),
        account_id=_req_str(row, "account_id"),
        statement_id=_opt_str(row, "statement_id"),
        as_of_date=date.fromisoformat(_req_str(row, "as_of_date")),
        balance=_req_dec(row, "balance"),
        currency=_req_str(row, "currency"),
        source=BalanceSource(_req_str(row, "source")),
        notes=_opt_str(row, "notes"),
    )


def _row_to_holding(row: sqlite3.Row) -> HoldingSnapshot:
    return HoldingSnapshot(
        holding_id=_req_str(row, "holding_id"),
        account_id=_req_str(row, "account_id"),
        statement_id=_opt_str(row, "statement_id"),
        as_of_date=date.fromisoformat(_req_str(row, "as_of_date")),
        symbol=_req_str(row, "symbol"),
        name=_req_str(row, "name"),
        asset_class=AssetClass(_req_str(row, "asset_class")),
        quantity=_req_dec(row, "quantity"),
        unit_price=_req_dec(row, "unit_price"),
        price_source=PriceSource(_req_str(row, "price_source")),
        market_value=_req_dec(row, "market_value"),
        currency=_req_str(row, "currency"),
    )


def _row_to_txn(row: sqlite3.Row) -> TransactionRecord:
    return TransactionRecord(
        txn_id=_req_str(row, "txn_id"),
        account_id=_req_str(row, "account_id"),
        statement_id=_req_str(row, "statement_id"),
        posted_date=date.fromisoformat(_req_str(row, "posted_date")),
        dedup_fingerprint=_req_str(row, "dedup_fingerprint"),
        amount=_req_dec(row, "amount"),
        currency=_req_str(row, "currency"),
        settled_usd_amount=_opt_dec(row, "settled_usd_amount"),
        raw_description=_req_str(row, "raw_description"),
        normalized_merchant=_req_str(row, "normalized_merchant"),
        card_member_hint=_opt_str(row, "card_member_hint"),
        is_internal_transfer=_req_bool(row, "is_internal_transfer"),
        transfer_pair_id=_opt_str(row, "transfer_pair_id"),
        life_event_id=_opt_str(row, "life_event_id"),
        rule_id=_opt_str(row, "rule_id"),
        auto_category_id=_opt_str(row, "auto_category_id"),
        auto_member_ids=_text_to_members(_opt_str(row, "auto_member_ids")),
        ai_category_id=_opt_str(row, "ai_category_id"),
        ai_member_ids=_text_to_members(_opt_str(row, "ai_member_ids")),
        ai_confidence=_opt_dec(row, "ai_confidence"),
        ai_job_id=_opt_str(row, "ai_job_id"),
    )


class LedgerStore:
    """SQLite 3 ledger store with ACID transactions and strict typing."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._schema_checked = False

    @property
    def db_path(self) -> Path:
        return self._db_path

    def initialize(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        init_conn = self._connect_for_init()
        try:
            init_conn.executescript(_DDL)
        finally:
            init_conn.close()

        with self.transaction() as conn:
            existing = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            else:
                found = int(_req_str(existing, "value"))
                if found != SCHEMA_VERSION:
                    raise CasparError(f"Unsupported caspar.db schema version {found} (expected {SCHEMA_VERSION})")

        self._schema_checked = True

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if not self._db_path.exists():
            raise CasparError(f"Ledger database not found: {self._db_path}")
        conn = self._connect_for_init()
        try:
            if not self._schema_checked:
                try:
                    ver_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
                except sqlite3.OperationalError:
                    ver_row = None
                if ver_row is None:
                    raise CasparError(f"Missing schema_version in {self._db_path} (expected {SCHEMA_VERSION})")
                found = int(_req_str(ver_row, "value"))
                if found != SCHEMA_VERSION:
                    raise CasparError(f"Unsupported caspar.db schema version {found} (expected {SCHEMA_VERSION})")
                self._schema_checked = True
            yield conn
        finally:
            conn.close()

    def _connect_for_init(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect_for_init()
        try:
            conn.execute("BEGIN")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def check_integrity(self) -> list[str]:
        issues: list[str] = []
        if not self._db_path.exists():
            raise CasparError(f"Ledger database not found: {self._db_path}")
        conn = self._connect_for_init()
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if row is None or str(row[0]) != "ok":
                issues.append(f"SQLite integrity check failed: {row[0] if row else 'empty'}")
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                issues.append(f"SQLite foreign key check found {len(fk_rows)} violation(s)")
            ver_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            if ver_row is None or int(_req_str(ver_row, "value")) != SCHEMA_VERSION:
                issues.append(f"Unexpected or missing schema_version in ledger/caspar.db (expected {SCHEMA_VERSION})")
        finally:
            conn.close()
        return issues

    def has_statement_sha256(
        self,
        file_sha256: str,
        *,
        account_id: str,
        period_end: date | None = None,
    ) -> bool:
        with self._connection() as conn:
            if period_end is None:
                direct = conn.execute(
                    "SELECT 1 FROM statements WHERE account_id = ? AND file_sha256 = ?",
                    (account_id, file_sha256),
                ).fetchone()
                if direct is not None:
                    return True
                comp_rows = conn.execute(
                    "SELECT companion_files_json FROM statements WHERE account_id = ?",
                    (account_id,),
                ).fetchall()
            else:
                period_iso = period_end.isoformat()
                direct = conn.execute(
                    "SELECT 1 FROM statements WHERE account_id = ? AND file_sha256 = ? AND period_end = ?",
                    (account_id, file_sha256, period_iso),
                ).fetchone()
                if direct is not None:
                    return True
                comp_rows = conn.execute(
                    "SELECT companion_files_json FROM statements WHERE account_id = ? AND period_end = ?",
                    (account_id, period_iso),
                ).fetchall()
            for comp_row in comp_rows:
                raw_json = _opt_str(comp_row, "companion_files_json") or "[]"
                if file_sha256 in raw_json:
                    parsed_list: object = json.loads(raw_json)
                    if isinstance(parsed_list, list) and any(
                        isinstance(item, dict) and item.get("sha256") == file_sha256 for item in parsed_list
                    ):
                        return True
            return False

    def is_ai_job_committed(self, job_id: str) -> bool:
        with self._connection() as conn:
            return conn.execute("SELECT 1 FROM committed_ai_jobs WHERE job_id = ?", (job_id,)).fetchone() is not None

    def record_committed_ai_job(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        job_type: str,
        committed_at: datetime,
    ) -> None:
        conn.execute(
            "INSERT INTO committed_ai_jobs (job_id, job_type, committed_at) VALUES (?, ?, ?)",
            (job_id, job_type, committed_at.isoformat()),
        )

    def get_statements(self) -> list[StatementRecord]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM statements ORDER BY period_end ASC, statement_id ASC").fetchall()
            return [_row_to_statement(row) for row in rows]

    def get_statement(self, statement_id: str) -> StatementRecord | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM statements WHERE statement_id = ?", (statement_id,)).fetchone()
            return None if row is None else _row_to_statement(row)

    def get_balances(self) -> list[BalanceSnapshot]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM balances ORDER BY as_of_date ASC, snapshot_id ASC").fetchall()
            return [_row_to_balance(row) for row in rows]

    def get_holdings(self) -> list[HoldingSnapshot]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM holdings ORDER BY as_of_date ASC, symbol ASC, holding_id ASC").fetchall()
            return [_row_to_holding(row) for row in rows]

    def get_holdings_for_statement(self, statement_id: str) -> list[HoldingSnapshot]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM holdings WHERE statement_id = ? ORDER BY symbol ASC, holding_id ASC",
                (statement_id,),
            ).fetchall()
            return [_row_to_holding(row) for row in rows]

    def get_transactions(self) -> list[TransactionRecord]:
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM transactions ORDER BY posted_date ASC, txn_id ASC").fetchall()
            return [_row_to_txn(row) for row in rows]

    def get_transactions_for_statement(self, statement_id: str) -> list[TransactionRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE statement_id = ? ORDER BY posted_date ASC, txn_id ASC",
                (statement_id,),
            ).fetchall()
            return [_row_to_txn(row) for row in rows]

    def get_existing_fingerprints(self, account_id: str) -> set[str]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT dedup_fingerprint FROM transactions WHERE account_id = ?",
                (account_id,),
            ).fetchall()
            return {_req_str(row, "dedup_fingerprint") for row in rows}

    def get_monthly_review(self, month: str) -> StoredMonthlyReview | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM monthly_reviews WHERE month = ?", (month,)).fetchone()
            if row is None:
                return None
            raw_anomalies: object = json.loads(_req_str(row, "anomalies_json"))
            anomalies = (
                [ReviewAnomalyItem.model_validate(item) for item in raw_anomalies]
                if isinstance(raw_anomalies, list)
                else []
            )
            result = StoredMonthlyReview(
                month=_req_str(row, "month"),
                job_id=_req_str(row, "job_id"),
                digest_markdown=_req_str(row, "digest_markdown"),
                anomalies=anomalies,
                imported_at=datetime.fromisoformat(_req_str(row, "imported_at")),
            )
            return assert_type(result, StoredMonthlyReview)

    def upsert_monthly_review(
        self,
        conn: sqlite3.Connection,
        review: StoredMonthlyReview,
    ) -> None:
        anomalies_payload = [item.model_dump(mode="json") for item in review.anomalies]
        conn.execute(
            """
            INSERT INTO monthly_reviews (month, job_id, digest_markdown, anomalies_json, imported_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(month) DO UPDATE SET
                job_id = excluded.job_id,
                digest_markdown = excluded.digest_markdown,
                anomalies_json = excluded.anomalies_json,
                imported_at = excluded.imported_at
            """,
            (
                review.month,
                review.job_id,
                review.digest_markdown,
                json.dumps(anomalies_payload, sort_keys=True),
                review.imported_at.isoformat(),
            ),
        )

    def _insert_children(
        self,
        conn: sqlite3.Connection,
        balances: Sequence[BalanceSnapshot],
        holdings: Sequence[HoldingSnapshot],
        transactions: Sequence[TransactionRecord],
    ) -> None:
        for bal in balances:
            self.insert_balance(conn, bal)
        for hold in holdings:
            self.insert_holding(conn, hold)
        for txn in transactions:
            self.insert_transaction(conn, txn)

    def insert_statement_bundle(
        self,
        conn: sqlite3.Connection,
        statement: StatementRecord,
        balances: Sequence[BalanceSnapshot],
        holdings: Sequence[HoldingSnapshot],
        transactions: Sequence[TransactionRecord],
    ) -> None:
        companions_json = _companions_to_json(statement.companion_files)
        conn.execute(
            """
            INSERT INTO statements (
                statement_id, account_id, source_file, source_format, file_sha256,
                companion_files_json, period_start, period_end, currency,
                opening_balance, closing_balance, total_credits, total_debits,
                reconciliation_status, reconciliation_delta, provenance, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                statement.statement_id,
                statement.account_id,
                statement.source_file,
                statement.source_format.value,
                statement.file_sha256,
                companions_json,
                statement.period_start.isoformat(),
                statement.period_end.isoformat(),
                statement.currency,
                _opt_dec_to_text(statement.opening_balance),
                _opt_dec_to_text(statement.closing_balance),
                _opt_dec_to_text(statement.total_credits),
                _opt_dec_to_text(statement.total_debits),
                statement.reconciliation_status.value,
                format_decimal(statement.reconciliation_delta),
                statement.provenance,
                statement.ingested_at.isoformat(),
            ),
        )
        self._insert_children(conn, balances, holdings, transactions)

    def replace_statement_bundle(
        self,
        conn: sqlite3.Connection,
        statement: StatementRecord,
        balances: Sequence[BalanceSnapshot],
        holdings: Sequence[HoldingSnapshot],
        transactions: Sequence[TransactionRecord],
    ) -> None:
        conn.execute("DELETE FROM balances WHERE statement_id = ?", (statement.statement_id,))
        conn.execute("DELETE FROM holdings WHERE statement_id = ?", (statement.statement_id,))
        conn.execute("DELETE FROM transactions WHERE statement_id = ?", (statement.statement_id,))
        conn.execute(
            """
            UPDATE statements SET
                opening_balance = ?,
                closing_balance = ?,
                total_credits = ?,
                total_debits = ?,
                reconciliation_status = ?,
                reconciliation_delta = ?,
                provenance = ?
            WHERE statement_id = ?
            """,
            (
                _opt_dec_to_text(statement.opening_balance),
                _opt_dec_to_text(statement.closing_balance),
                _opt_dec_to_text(statement.total_credits),
                _opt_dec_to_text(statement.total_debits),
                statement.reconciliation_status.value,
                format_decimal(statement.reconciliation_delta),
                statement.provenance,
                statement.statement_id,
            ),
        )
        self._insert_children(conn, balances, holdings, transactions)

    def insert_balance(self, conn: sqlite3.Connection, bal: BalanceSnapshot) -> None:
        conn.execute(
            """
            INSERT INTO balances (
                snapshot_id, account_id, statement_id, as_of_date, balance, currency, source, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bal.snapshot_id,
                bal.account_id,
                bal.statement_id,
                bal.as_of_date.isoformat(),
                format_decimal(bal.balance),
                bal.currency,
                bal.source.value,
                bal.notes,
            ),
        )

    def insert_holding(self, conn: sqlite3.Connection, hold: HoldingSnapshot) -> None:
        conn.execute(
            """
            INSERT INTO holdings (
                holding_id, account_id, statement_id, as_of_date, symbol, name,
                asset_class, quantity, unit_price, price_source, market_value, currency
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hold.holding_id,
                hold.account_id,
                hold.statement_id,
                hold.as_of_date.isoformat(),
                hold.symbol.upper(),
                hold.name,
                hold.asset_class.value,
                format_decimal(hold.quantity),
                format_decimal(hold.unit_price),
                hold.price_source.value,
                format_decimal(hold.market_value),
                hold.currency,
            ),
        )

    def insert_transaction(self, conn: sqlite3.Connection, txn: TransactionRecord) -> None:
        conn.execute(
            """
            INSERT INTO transactions (
                txn_id, account_id, statement_id, posted_date, dedup_fingerprint,
                amount, currency, settled_usd_amount, raw_description, normalized_merchant,
                card_member_hint, is_internal_transfer, transfer_pair_id, life_event_id,
                rule_id, auto_category_id, auto_member_ids, ai_category_id, ai_member_ids,
                ai_confidence, ai_job_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                txn.txn_id,
                txn.account_id,
                txn.statement_id,
                txn.posted_date.isoformat(),
                txn.dedup_fingerprint,
                format_decimal(txn.amount),
                txn.currency,
                _opt_dec_to_text(txn.settled_usd_amount),
                txn.raw_description,
                txn.normalized_merchant,
                txn.card_member_hint,
                1 if txn.is_internal_transfer else 0,
                txn.transfer_pair_id,
                txn.life_event_id,
                txn.rule_id,
                txn.auto_category_id,
                _members_to_text(txn.auto_member_ids),
                txn.ai_category_id,
                _members_to_text(txn.ai_member_ids),
                _opt_dec_to_text(txn.ai_confidence),
                txn.ai_job_id,
            ),
        )

    def update_transaction_transfer(self, conn: sqlite3.Connection, txn_id: str, transfer_pair_id: str) -> None:
        conn.execute(
            "UPDATE transactions SET is_internal_transfer = 1, transfer_pair_id = ? WHERE txn_id = ?",
            (transfer_pair_id, txn_id),
        )

    def mark_transaction_internal_transfer(self, conn: sqlite3.Connection, txn_id: str) -> None:
        conn.execute("UPDATE transactions SET is_internal_transfer = 1 WHERE txn_id = ?", (txn_id,))

    def get_statement_payment_links(self) -> list[StatementPaymentLinkRecord]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT statement_id, txn_id, source, notes, linked_at
                FROM statement_payment_links
                ORDER BY statement_id ASC, txn_id ASC
                """
            ).fetchall()
            return [
                StatementPaymentLinkRecord(
                    statement_id=_req_str(r, "statement_id"),
                    txn_id=_req_str(r, "txn_id"),
                    source=StatementPaymentLinkSource(_req_str(r, "source")),
                    notes=_opt_str(r, "notes"),
                    linked_at=datetime.fromisoformat(_req_str(r, "linked_at")),
                )
                for r in rows
            ]

    def replace_statement_payment_links(
        self,
        conn: sqlite3.Connection,
        links: Sequence[StatementPaymentLinkRecord],
    ) -> None:
        conn.execute("DELETE FROM statement_payment_links")
        conn.executemany(
            """
            INSERT INTO statement_payment_links (statement_id, txn_id, source, notes, linked_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            [(lnk.statement_id, lnk.txn_id, lnk.source.value, lnk.notes, lnk.linked_at.isoformat()) for lnk in links],
        )

    def persist_transfer_and_payment_links(
        self,
        conn: sqlite3.Connection,
        cc_links: Sequence[StatementPaymentLinkRecord],
        cc_transfer_txns: Iterable[str],
        transfer_pairs: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Persist bidirectional transfer links, payment-linked transfer flags, and CC payment links."""
        for txn_a, txn_b in transfer_pairs:
            self.update_transaction_transfer(conn, txn_a, txn_b)
            self.update_transaction_transfer(conn, txn_b, txn_a)
        for tid in cc_transfer_txns:
            self.mark_transaction_internal_transfer(conn, tid)
        self.replace_statement_payment_links(conn, cc_links)

    def update_transaction_ai(
        self,
        conn: sqlite3.Connection,
        txn_id: str,
        ai_category_id: str,
        ai_member_ids: Literal["shared"] | list[str],
        ai_confidence: Decimal,
        ai_job_id: str,
    ) -> None:
        conn.execute(
            """
            UPDATE transactions
            SET ai_category_id = ?, ai_member_ids = ?, ai_confidence = ?, ai_job_id = ?
            WHERE txn_id = ?
            """,
            (
                ai_category_id,
                _members_to_text(ai_member_ids),
                format_decimal(ai_confidence),
                ai_job_id,
                txn_id,
            ),
        )

    def export_csv(self, out_dir: Path) -> list[Path]:
        """Export all ledger tables from SQLite into deterministically sorted RFC 4180 CSVs."""
        out_dir.mkdir(parents=True, exist_ok=True)
        exports: tuple[tuple[str, Sequence[str], Sequence[Sequence[str]]], ...] = (
            (
                "statements.csv",
                (
                    "statement_id",
                    "account_id",
                    "source_file",
                    "source_format",
                    "file_sha256",
                    "companion_files_json",
                    "period_start",
                    "period_end",
                    "currency",
                    "opening_balance",
                    "closing_balance",
                    "total_credits",
                    "total_debits",
                    "reconciliation_status",
                    "reconciliation_delta",
                    "provenance",
                    "ingested_at",
                ),
                [
                    (
                        s.statement_id,
                        s.account_id,
                        s.source_file,
                        s.source_format.value,
                        s.file_sha256,
                        _companions_to_json(s.companion_files),
                        s.period_start.isoformat(),
                        s.period_end.isoformat(),
                        s.currency,
                        _opt_dec_to_text(s.opening_balance) or "",
                        _opt_dec_to_text(s.closing_balance) or "",
                        _opt_dec_to_text(s.total_credits) or "",
                        _opt_dec_to_text(s.total_debits) or "",
                        s.reconciliation_status.value,
                        format_decimal(s.reconciliation_delta),
                        s.provenance,
                        s.ingested_at.isoformat(),
                    )
                    for s in self.get_statements()
                ],
            ),
            (
                "balances.csv",
                ("snapshot_id", "account_id", "statement_id", "as_of_date", "balance", "currency", "source", "notes"),
                [
                    (
                        b.snapshot_id,
                        b.account_id,
                        b.statement_id or "",
                        b.as_of_date.isoformat(),
                        format_decimal(b.balance),
                        b.currency,
                        b.source.value,
                        b.notes or "",
                    )
                    for b in self.get_balances()
                ],
            ),
            (
                "holdings.csv",
                (
                    "holding_id",
                    "account_id",
                    "statement_id",
                    "as_of_date",
                    "symbol",
                    "name",
                    "asset_class",
                    "quantity",
                    "unit_price",
                    "price_source",
                    "market_value",
                    "currency",
                ),
                [
                    (
                        h.holding_id,
                        h.account_id,
                        h.statement_id or "",
                        h.as_of_date.isoformat(),
                        h.symbol,
                        h.name,
                        h.asset_class.value,
                        format_decimal(h.quantity),
                        format_decimal(h.unit_price),
                        h.price_source.value,
                        format_decimal(h.market_value),
                        h.currency,
                    )
                    for h in self.get_holdings()
                ],
            ),
            (
                "transactions.csv",
                (
                    "txn_id",
                    "account_id",
                    "statement_id",
                    "posted_date",
                    "dedup_fingerprint",
                    "amount",
                    "currency",
                    "settled_usd_amount",
                    "raw_description",
                    "normalized_merchant",
                    "card_member_hint",
                    "is_internal_transfer",
                    "transfer_pair_id",
                    "life_event_id",
                    "rule_id",
                    "auto_category_id",
                    "auto_member_ids",
                    "ai_category_id",
                    "ai_member_ids",
                    "ai_confidence",
                    "ai_job_id",
                ),
                [
                    (
                        t.txn_id,
                        t.account_id,
                        t.statement_id,
                        t.posted_date.isoformat(),
                        t.dedup_fingerprint,
                        format_decimal(t.amount),
                        t.currency,
                        _opt_dec_to_text(t.settled_usd_amount) or "",
                        t.raw_description,
                        t.normalized_merchant,
                        t.card_member_hint or "",
                        "true" if t.is_internal_transfer else "false",
                        t.transfer_pair_id or "",
                        t.life_event_id or "",
                        t.rule_id or "",
                        t.auto_category_id or "",
                        _members_to_text(t.auto_member_ids) or "",
                        t.ai_category_id or "",
                        _members_to_text(t.ai_member_ids) or "",
                        _opt_dec_to_text(t.ai_confidence) or "",
                        t.ai_job_id or "",
                    )
                    for t in self.get_transactions()
                ],
            ),
            (
                "statement_payment_links.csv",
                ("statement_id", "txn_id", "source", "notes", "linked_at"),
                [
                    (lnk.statement_id, lnk.txn_id, lnk.source.value, lnk.notes or "", lnk.linked_at.isoformat())
                    for lnk in self.get_statement_payment_links()
                ],
            ),
        )
        written: list[Path] = []
        for filename, headers, rows in exports:
            dest = out_dir / filename
            _write_csv(dest, headers, rows)
            written.append(dest)
        return written


def _write_csv(path: Path, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        writer.writerows(rows)
    tmp_path.replace(path)
