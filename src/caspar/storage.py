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
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

SCHEMA_VERSION: Final[int] = 4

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
    UNIQUE(account_id, file_sha256)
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


def _dec_to_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value.normalize(), "f") if value != Decimal("0") else "0"


def _members_to_text(value: Literal["shared"] | list[str] | None) -> str | None:
    if value is None:
        return None
    if value == "shared":
        return "shared"
    return "|".join(value)


def _text_to_members(value: str | None) -> Literal["shared"] | list[str] | None:
    if value is None or value == "":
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
    raw_comp_json = _opt_str(row, "companion_files_json") or "[]"
    raw_comp: object = json.loads(raw_comp_json)
    companions: list[CompanionFile] = []
    if isinstance(raw_comp, list):
        for item in raw_comp:
            companions.append(CompanionFile.model_validate(item))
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

        needs_v4_rebuild = False
        with self.transaction() as conn:
            existing = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            else:
                found = int(_req_str(existing, "value"))
                if found < SCHEMA_VERSION:
                    if found == 1:
                        col_rows = conn.execute("PRAGMA table_info(statements)").fetchall()
                        existing_cols = {str(r["name"]) for r in col_rows}
                        if "companion_files_json" not in existing_cols:
                            conn.execute(
                                "ALTER TABLE statements ADD COLUMN companion_files_json TEXT NOT NULL DEFAULT '[]'"
                            )
                        if "total_credits" not in existing_cols:
                            conn.execute("ALTER TABLE statements ADD COLUMN total_credits TEXT")
                        if "total_debits" not in existing_cols:
                            conn.execute("ALTER TABLE statements ADD COLUMN total_debits TEXT")
                    if found < 4:
                        needs_v4_rebuild = True
                    else:
                        conn.execute(
                            "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
                            (str(SCHEMA_VERSION),),
                        )
                elif found != SCHEMA_VERSION:
                    raise CasparError(f"Unsupported caspar.db schema version {found} (expected {SCHEMA_VERSION})")

        if needs_v4_rebuild:
            mig_conn = sqlite3.connect(self._db_path, isolation_level=None)
            mig_conn.row_factory = sqlite3.Row
            try:
                mig_conn.execute("PRAGMA foreign_keys = OFF")
                mig_conn.execute("BEGIN")
                mig_conn.execute(
                    """
                    CREATE TABLE statements_v4 (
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
                        UNIQUE(account_id, file_sha256)
                    )
                    """
                )
                mig_conn.execute(
                    """
                    INSERT INTO statements_v4 (
                        statement_id, account_id, source_file, source_format, file_sha256,
                        companion_files_json, period_start, period_end, currency,
                        opening_balance, closing_balance, total_credits, total_debits,
                        reconciliation_status, reconciliation_delta, provenance, ingested_at
                    )
                    SELECT
                        statement_id, account_id, source_file, source_format, file_sha256,
                        companion_files_json, period_start, period_end, currency,
                        opening_balance, closing_balance, total_credits, total_debits,
                        reconciliation_status, reconciliation_delta, provenance, ingested_at
                    FROM statements
                    """
                )
                mig_conn.execute("DROP TABLE statements")
                mig_conn.execute("ALTER TABLE statements_v4 RENAME TO statements")
                mig_conn.execute(
                    "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
                    (str(SCHEMA_VERSION),),
                )
                mig_conn.execute("COMMIT")
                mig_conn.execute("PRAGMA foreign_keys = ON")
            except Exception:
                if mig_conn.in_transaction:
                    mig_conn.execute("ROLLBACK")
                raise
            finally:
                mig_conn.close()

    def _connect(self) -> sqlite3.Connection:
        if not self._db_path.exists():
            raise CasparError(f"Ledger database not found: {self._db_path}")
        conn = sqlite3.connect(self._db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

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
        conn = self._connect()
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if row is None or str(row[0]) != "ok":
                issues.append(f"SQLite integrity check failed: {row[0] if row else 'empty'}")
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                issues.append(f"SQLite foreign key check found {len(fk_rows)} violation(s)")
            ver_row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            if ver_row is None or int(_req_str(ver_row, "value")) != SCHEMA_VERSION:
                issues.append("Unexpected or missing schema_version in ledger/caspar.db")
        finally:
            conn.close()
        return issues

    def has_statement_sha256(self, file_sha256: str, *, account_id: str | None = None) -> bool:
        conn = self._connect()
        try:
            if account_id is not None:
                row = conn.execute(
                    "SELECT 1 FROM statements WHERE account_id = ? AND file_sha256 = ?",
                    (account_id, file_sha256),
                ).fetchone()
                if row is not None:
                    return True
                comp_rows = conn.execute(
                    "SELECT companion_files_json FROM statements WHERE account_id = ?",
                    (account_id,),
                ).fetchall()
            else:
                row = conn.execute(
                    "SELECT 1 FROM statements WHERE file_sha256 = ?",
                    (file_sha256,),
                ).fetchone()
                if row is not None:
                    return True
                comp_rows = conn.execute("SELECT companion_files_json FROM statements").fetchall()
            for comp_row in comp_rows:
                raw_json = _opt_str(comp_row, "companion_files_json") or "[]"
                if file_sha256 in raw_json:
                    parsed_list: object = json.loads(raw_json)
                    if isinstance(parsed_list, list):
                        for item in parsed_list:
                            if isinstance(item, dict) and item.get("sha256") == file_sha256:
                                return True
            return False
        finally:
            conn.close()

    def is_ai_job_committed(self, job_id: str) -> bool:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM committed_ai_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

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
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM statements ORDER BY period_end ASC, statement_id ASC").fetchall()
            return [_row_to_statement(row) for row in rows]
        finally:
            conn.close()

    def get_statement(self, statement_id: str) -> StatementRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM statements WHERE statement_id = ?",
                (statement_id,),
            ).fetchone()
            return None if row is None else _row_to_statement(row)
        finally:
            conn.close()

    def get_balances(self) -> list[BalanceSnapshot]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM balances ORDER BY as_of_date ASC, snapshot_id ASC").fetchall()
            return [_row_to_balance(row) for row in rows]
        finally:
            conn.close()

    def get_holdings(self) -> list[HoldingSnapshot]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM holdings ORDER BY as_of_date ASC, symbol ASC, holding_id ASC").fetchall()
            return [_row_to_holding(row) for row in rows]
        finally:
            conn.close()

    def get_holdings_for_statement(self, statement_id: str) -> list[HoldingSnapshot]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM holdings WHERE statement_id = ? ORDER BY symbol ASC, holding_id ASC",
                (statement_id,),
            ).fetchall()
            return [_row_to_holding(row) for row in rows]
        finally:
            conn.close()

    def get_transactions(self) -> list[TransactionRecord]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM transactions ORDER BY posted_date ASC, txn_id ASC").fetchall()
            return [_row_to_txn(row) for row in rows]
        finally:
            conn.close()

    def get_transactions_for_statement(self, statement_id: str) -> list[TransactionRecord]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE statement_id = ? ORDER BY posted_date ASC, txn_id ASC",
                (statement_id,),
            ).fetchall()
            return [_row_to_txn(row) for row in rows]
        finally:
            conn.close()

    def get_existing_fingerprints(self, account_id: str) -> set[str]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT dedup_fingerprint FROM transactions WHERE account_id = ?",
                (account_id,),
            ).fetchall()
            return {_req_str(row, "dedup_fingerprint") for row in rows}
        finally:
            conn.close()

    def get_monthly_review(self, month: str) -> StoredMonthlyReview | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM monthly_reviews WHERE month = ?",
                (month,),
            ).fetchone()
            if row is None:
                return None
            raw_anomalies: object = json.loads(_req_str(row, "anomalies_json"))
            anomalies: list[ReviewAnomalyItem] = []
            if isinstance(raw_anomalies, list):
                for item in raw_anomalies:
                    anomalies.append(ReviewAnomalyItem.model_validate(item))
            result = StoredMonthlyReview(
                month=_req_str(row, "month"),
                job_id=_req_str(row, "job_id"),
                digest_markdown=_req_str(row, "digest_markdown"),
                anomalies=anomalies,
                imported_at=datetime.fromisoformat(_req_str(row, "imported_at")),
            )
            return assert_type(result, StoredMonthlyReview)
        finally:
            conn.close()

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

    def insert_statement_bundle(
        self,
        conn: sqlite3.Connection,
        statement: StatementRecord,
        balances: Sequence[BalanceSnapshot],
        holdings: Sequence[HoldingSnapshot],
        transactions: Sequence[TransactionRecord],
    ) -> None:
        companions_json = json.dumps(
            [c.model_dump(mode="json") for c in statement.companion_files],
            sort_keys=True,
        )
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
                _dec_to_text(statement.opening_balance),
                _dec_to_text(statement.closing_balance),
                _dec_to_text(statement.total_credits),
                _dec_to_text(statement.total_debits),
                statement.reconciliation_status.value,
                _dec_to_text(statement.reconciliation_delta) or "0",
                statement.provenance,
                statement.ingested_at.isoformat(),
            ),
        )
        for bal in balances:
            self.insert_balance(conn, bal)
        for hold in holdings:
            self.insert_holding(conn, hold)
        for txn in transactions:
            self.insert_transaction(conn, txn)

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
                _dec_to_text(statement.opening_balance),
                _dec_to_text(statement.closing_balance),
                _dec_to_text(statement.total_credits),
                _dec_to_text(statement.total_debits),
                statement.reconciliation_status.value,
                _dec_to_text(statement.reconciliation_delta) or "0",
                statement.provenance,
                statement.statement_id,
            ),
        )
        for bal in balances:
            self.insert_balance(conn, bal)
        for hold in holdings:
            self.insert_holding(conn, hold)
        for txn in transactions:
            self.insert_transaction(conn, txn)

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
                _dec_to_text(bal.balance) or "0",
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
                _dec_to_text(hold.quantity) or "0",
                _dec_to_text(hold.unit_price) or "0",
                hold.price_source.value,
                _dec_to_text(hold.market_value) or "0",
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
                _dec_to_text(txn.amount) or "0",
                txn.currency,
                _dec_to_text(txn.settled_usd_amount),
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
                _dec_to_text(txn.ai_confidence),
                txn.ai_job_id,
            ),
        )

    def update_transaction_transfer(
        self,
        conn: sqlite3.Connection,
        txn_id: str,
        is_internal_transfer: bool,
        transfer_pair_id: str | None,
    ) -> None:
        conn.execute(
            """
            UPDATE transactions
            SET is_internal_transfer = ?, transfer_pair_id = ?
            WHERE txn_id = ?
            """,
            (1 if is_internal_transfer else 0, transfer_pair_id, txn_id),
        )

    def mark_transaction_internal_transfer(
        self,
        conn: sqlite3.Connection,
        txn_id: str,
    ) -> None:
        conn.execute(
            "UPDATE transactions SET is_internal_transfer = 1 WHERE txn_id = ?",
            (txn_id,),
        )

    def get_statement_payment_links(self) -> list[StatementPaymentLinkRecord]:
        conn = self._connect()
        try:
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
        finally:
            conn.close()

    def replace_statement_payment_links(
        self,
        conn: sqlite3.Connection,
        links: Sequence[StatementPaymentLinkRecord],
    ) -> None:
        conn.execute("DELETE FROM statement_payment_links")
        for link in links:
            conn.execute(
                """
                INSERT INTO statement_payment_links (statement_id, txn_id, source, notes, linked_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    link.statement_id,
                    link.txn_id,
                    link.source.value,
                    link.notes,
                    link.linked_at.isoformat(),
                ),
            )

    def update_transaction_auto(
        self,
        conn: sqlite3.Connection,
        txn_id: str,
        rule_id: str | None,
        auto_category_id: str | None,
        auto_member_ids: Literal["shared"] | list[str] | None,
        is_internal_transfer: bool,
    ) -> None:
        conn.execute(
            """
            UPDATE transactions
            SET rule_id = ?, auto_category_id = ?, auto_member_ids = ?, is_internal_transfer = ?
            WHERE txn_id = ?
            """,
            (
                rule_id,
                auto_category_id,
                _members_to_text(auto_member_ids),
                1 if is_internal_transfer else 0,
                txn_id,
            ),
        )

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
                _dec_to_text(ai_confidence),
                ai_job_id,
                txn_id,
            ),
        )

    def export_csv(self, out_dir: Path) -> list[Path]:
        """Export all ledger tables from SQLite into deterministically sorted RFC 4180 CSVs."""
        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []

        statements = self.get_statements()
        stmt_path = out_dir / "statements.csv"
        _write_csv(
            stmt_path,
            [
                "statement_id",
                "account_id",
                "source_file",
                "source_format",
                "file_sha256",
                "period_start",
                "period_end",
                "currency",
                "opening_balance",
                "closing_balance",
                "reconciliation_status",
                "reconciliation_delta",
                "provenance",
                "ingested_at",
            ],
            [
                [
                    s.statement_id,
                    s.account_id,
                    s.source_file,
                    s.source_format.value,
                    s.file_sha256,
                    s.period_start.isoformat(),
                    s.period_end.isoformat(),
                    s.currency,
                    _dec_to_text(s.opening_balance) or "",
                    _dec_to_text(s.closing_balance) or "",
                    s.reconciliation_status.value,
                    _dec_to_text(s.reconciliation_delta) or "0",
                    s.provenance,
                    s.ingested_at.isoformat(),
                ]
                for s in statements
            ],
        )
        written.append(stmt_path)

        balances = self.get_balances()
        bal_path = out_dir / "balances.csv"
        _write_csv(
            bal_path,
            [
                "snapshot_id",
                "account_id",
                "statement_id",
                "as_of_date",
                "balance",
                "currency",
                "source",
                "notes",
            ],
            [
                [
                    b.snapshot_id,
                    b.account_id,
                    b.statement_id or "",
                    b.as_of_date.isoformat(),
                    _dec_to_text(b.balance) or "0",
                    b.currency,
                    b.source.value,
                    b.notes or "",
                ]
                for b in balances
            ],
        )
        written.append(bal_path)

        holdings = self.get_holdings()
        hold_path = out_dir / "holdings.csv"
        _write_csv(
            hold_path,
            [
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
            ],
            [
                [
                    h.holding_id,
                    h.account_id,
                    h.statement_id or "",
                    h.as_of_date.isoformat(),
                    h.symbol,
                    h.name,
                    h.asset_class.value,
                    _dec_to_text(h.quantity) or "0",
                    _dec_to_text(h.unit_price) or "0",
                    h.price_source.value,
                    _dec_to_text(h.market_value) or "0",
                    h.currency,
                ]
                for h in holdings
            ],
        )
        written.append(hold_path)

        txns = self.get_transactions()
        txn_path = out_dir / "transactions.csv"
        _write_csv(
            txn_path,
            [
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
            ],
            [
                [
                    t.txn_id,
                    t.account_id,
                    t.statement_id,
                    t.posted_date.isoformat(),
                    t.dedup_fingerprint,
                    _dec_to_text(t.amount) or "0",
                    t.currency,
                    _dec_to_text(t.settled_usd_amount) or "",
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
                    _dec_to_text(t.ai_confidence) or "",
                    t.ai_job_id or "",
                ]
                for t in txns
            ],
        )
        written.append(txn_path)

        pay_links = self.get_statement_payment_links()
        pay_path = out_dir / "statement_payment_links.csv"
        _write_csv(
            pay_path,
            ["statement_id", "txn_id", "source", "notes", "linked_at"],
            [
                [
                    link.statement_id,
                    link.txn_id,
                    link.source.value,
                    link.notes or "",
                    link.linked_at.isoformat(),
                ]
                for link in pay_links
            ],
        )
        written.append(pay_path)
        return written


def _write_csv(path: Path, headers: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        for row in rows:
            writer.writerow(row)
    tmp_path.replace(path)
