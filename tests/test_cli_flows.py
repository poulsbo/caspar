"""Minimal behavioral CLI test suite covering Caspar's core user flows and invariants."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import zipfile
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

import yaml

from caspar.cli import run_cli
from caspar.models import (
    Account,
    AccountsConfig,
    AccountType,
    CsvProfile,
    CsvProfileKind,
    FxRate,
    FxRatesConfig,
    FxSource,
    HouseholdConfig,
    HouseholdMember,
    MemberRole,
    OperationLogEntry,
    PrivacyConfig,
)
from caspar.ops_log import OPS_LOG_FILENAME, read_operation_log
from caspar.storage import LedgerStore
from caspar.workspace import write_yaml_atomic

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _setup_household_clean_fx(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Create household workspace with typed date objects."""

    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)

    data_dir = tmp_path / "caspar-data"
    assert run_cli(["init", str(data_dir)]) == 0

    write_yaml_atomic(
        data_dir / "config" / "household.yaml",
        HouseholdConfig(
            reporting_currency="USD",
            members=[
                HouseholdMember(member_id="alex", name="Alex Rivera", role=MemberRole.ADULT),
                HouseholdMember(member_id="jordan", name="Jordan Kim", role=MemberRole.ADULT),
            ],
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                Account(
                    account_id="chase_checking",
                    name="Chase Joint Checking",
                    institution="Chase Bank",
                    type=AccountType.CHECKING,
                    account_identifiers=["99881122", "1122"],
                    currency="USD",
                    ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                    default_member_attribution="shared",
                ),
                Account(
                    account_id="sapphire_card",
                    name="Sapphire Reserve",
                    institution="Chase Bank",
                    type=AccountType.CREDIT_CARD,
                    account_identifiers=["44556677", "6677"],
                    currency="USD",
                    ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                    default_member_attribution="shared",
                ),
                Account(
                    account_id="vanguard_taxable",
                    name="Vanguard Brokerage",
                    institution="Vanguard",
                    type=AccountType.BROKERAGE,
                    account_identifiers=["VG-778899"],
                    currency="USD",
                    ownership={"alex": Decimal("0.6"), "jordan": Decimal("0.4")},
                    default_member_attribution="shared",
                ),
                Account(
                    account_id="wise_eur",
                    name="Wise Euro Reserve",
                    institution="Wise",
                    type=AccountType.SAVINGS,
                    account_identifiers=["EUR-554433"],
                    currency="EUR",
                    ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                    default_member_attribution="shared",
                ),
            ]
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "fx_rates.yaml",
        FxRatesConfig(
            fx_rates=[
                FxRate(
                    from_currency="EUR",
                    to_currency="USD",
                    rate_date=date(2026, 1, 1),
                    rate=Decimal("1.10"),
                    source=FxSource.MANUAL,
                )
            ]
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "chase_checking.yaml",
        CsvProfile(
            profile_id="chase_checking",
            account_id="chase_checking",
            filename_patterns=["chase_checking_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
            running_balance_column="Running",
        ),
    )
    return data_dir


def test_config_resolution_init_and_no_cwd_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Workspace resolves strictly via --data-dir > CASPAR_DATA_DIR > ~/.config/caspar.yaml (no CWD fallback)."""
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)

    # Without ~/.config/caspar.yaml, validate must fail with exit 2 even inside a directory with config/household.yaml
    ws_dir = tmp_path / "ws"
    (ws_dir / "config").mkdir(parents=True)
    (ws_dir / "config" / "household.yaml").write_text("reporting_currency: USD\n", encoding="utf-8")
    monkeypatch.chdir(ws_dir)
    assert run_cli(["validate"]) == 2

    # init creates workspace + ~/.config/caspar.yaml and subsequent validate works from any directory
    real_ws = tmp_path / "household"
    assert run_cli(["init", str(real_ws)]) == 0
    assert (xdg_dir / "caspar.yaml").exists()

    other_dir = tmp_path / "somewhere_else"
    other_dir.mkdir()
    monkeypatch.chdir(other_dir)
    assert run_cli(["validate"]) == 0

    # Re-running init without --force is idempotent
    assert run_cli(["init", str(real_ws)]) == 0


def test_ingest_csv_transfers_dedup_holdings_and_ambiguous_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ingest verifies bank/card/holdings CSV parsing, ambiguous profiles, dedup, transfer pairing, and PDF notice."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Create a checking CSV with 2 identical legitimate same-day coffees, payroll, and a card payment transfer
    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    checking_csv = chase_dir / "chase_checking_2026-11.csv"
    checking_csv.write_text(
        "Date,Description,Amount,Opening,Closing,Running\n"
        "2026-11-01,ACME PAYROLL,5000.00,10000.00,14490.00,15000.00\n"
        "2026-11-05,BLUE BOTTLE COFFEE,-5.00,10000.00,14490.00,14995.00\n"
        "2026-11-05,BLUE BOTTLE COFFEE,-5.00,10000.00,14490.00,14990.00\n"
        "2026-11-15,CHASE CARD PAYMENT,-500.00,10000.00,14490.00,14490.00\n",
        encoding="utf-8",
    )

    # Add a second conflicting profile to verify ambiguous multi-profile match fails with exit 1
    ambig_path = data_dir / "config" / "csv_profiles" / "duplicate_chase.yaml"
    write_yaml_atomic(
        ambig_path,
        CsvProfile(
            profile_id="duplicate_chase",
            account_id="chase_checking",
            filename_patterns=["chase_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
        ),
    )
    assert run_cli(["ingest"]) == 1
    ambig_err = capsys.readouterr().err
    assert "chase_checking" in ambig_err
    assert "duplicate_chase" in ambig_err
    assert "--profile" in ambig_err
    assert LedgerStore(data_dir / "ledger" / "caspar.db").get_statements() == []
    ambig_path.unlink()

    # Add credit-card CSV profile & statement containing matching +500 payment + Trader Joe's grocery spend
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
        CsvProfile(
            profile_id="sapphire_card",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
        ),
    )
    cc_csv = chase_dir / "sapphire_2026-11.csv"
    cc_csv.write_text(
        "Date,Description,Amount,Opening,Closing\n"
        "2026-11-10,TRADER JOE'S #124,-120.00,-500.00,-120.00\n"
        "2026-11-16,PAYMENT THANK YOU,500.00,-500.00,-120.00\n",
        encoding="utf-8",
    )

    # Add brokerage holdings CSV profile (omitted unit_price_column to verify derived statement pricing + cash sweep)
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "vanguard_holdings.yaml",
        CsvProfile(
            profile_id="vanguard_holdings",
            account_id="vanguard_taxable",
            kind=CsvProfileKind.HOLDINGS,
            filename_patterns=["vanguard_holdings_*.csv"],
            symbol_column="Symbol",
            name_column="Name",
            quantity_column="Shares",
            market_value_column="MarketValue",
            cash_row_patterns=[r"VMFXX"],
        ),
    )
    vg_dir = data_dir / "statements" / "vanguard" / "2026"
    vg_dir.mkdir(parents=True, exist_ok=True)
    brok_csv = vg_dir / "vanguard_holdings_2026-11.csv"
    brok_csv.write_text(
        "Symbol,Name,Shares,MarketValue\n"
        "VTI,Vanguard Total Stock ETF,100,28500.00\n"
        "VMFXX,Federal Money Market,1500,1500.00\n",
        encoding="utf-8",
    )

    # Also place a dummy PDF under wise/2026/ to confirm ingest reports it cleanly without crashing
    wise_dir = data_dir / "statements" / "wise" / "2026"
    wise_dir.mkdir(parents=True, exist_ok=True)
    (wise_dir / "wise_2026-11.pdf").write_bytes(b"%PDF-1.4 dummy pdf")

    assert run_cli(["ingest"]) == 0
    out = capsys.readouterr().out
    assert "wise_2026-11.pdf" in out

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    txns = store.get_transactions()
    # 2 identical Blue Bottle coffees MUST both be preserved
    coffees = [t for t in txns if "BLUE BOTTLE" in t.raw_description]
    assert len(coffees) == 2

    # Internal transfer pair between checking (-500) and sapphire (+500) MUST be linked
    transfers = [t for t in txns if t.is_internal_transfer and t.transfer_pair_id is not None]
    assert len(transfers) == 2

    # Brokerage holdings derived VTI unit_price = 285.00 + CASH = 1500.00 -> total 30000.00
    holdings = store.get_holdings()
    vti = next(h for h in holdings if h.symbol == "VTI")
    assert vti.unit_price == Decimal("285")
    assert vti.price_source.value == "derived_from_statement"

    # Duplicate SHA-256 explicit re-ingest must fail cleanly; source stays in place
    assert checking_csv.exists()
    assert run_cli(["ingest", str(checking_csv)]) == 1
    assert run_cli(["validate"]) == 0


def test_reconciliation_diagnostics_and_ai_reconcile_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Mismatch triggers diagnostics, blocks default commit, and AI reconcile job verifies patches deterministically."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Statement has a $15.00 missing bank fee: opening 1000 - 100 = 900, closing = 885 -> delta = -15.00
    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    bad_csv = chase_dir / "chase_checking_2026-11.csv"
    bad_csv.write_text(
        "Date,Description,Amount,Opening,Closing,Running\n2026-11-05,GROCERY MARKET,-100.00,1000.00,885.00,900.00\n",
        encoding="utf-8",
    )

    # Default ingest rejects mismatch without mutating ledger
    assert run_cli(["ingest"]) == 1
    err = capsys.readouterr().err
    assert "delta=-15" in err
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    assert store.get_statements() == []

    # Accept mismatch -> commits as manual
    assert run_cli(["ingest", "--accept-mismatch"]) == 0
    stmts = store.get_statements()
    assert len(stmts) == 1
    stmt_id = stmts[0].statement_id
    assert stmts[0].reconciliation_status.value == "manual"

    # Export AI reconcile job (.md)
    reconcile_bundle = data_dir / "ai_jobs" / "outbox" / "reconcile.md"
    assert (
        run_cli(
            [
                "export-ai",
                "reconcile",
                "--statement",
                stmt_id,
                "--format",
                "md",
                "--output",
                str(reconcile_bundle),
            ]
        )
        == 0
    )
    bundle_text = reconcile_bundle.read_text(encoding="utf-8")
    assert "Chase Joint Checking" not in bundle_text
    assert "Alex Rivera" not in bundle_text

    # Read exported payload to grab job_id and statement_token
    json_blocks = [blk.split("```", 1)[0].strip() for blk in bundle_text.split("```json\n")[1:]]
    payload = json.loads(json_blocks[-1])
    job_id = payload["job_id"]
    stmt_tok = payload["statement_token"]

    # Pass 1: bad patch (only -$10 instead of -$15) -> must fail atomically and NOT mark job committed
    bad_res = data_dir / "ai_jobs" / "inbox" / "reconcile_bad.json"
    bad_res.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "job_type": "reconcile_statement",
                "statement_token": stmt_tok,
                "diagnosis_summary": "Wrong fee guess",
                "patches": [
                    {
                        "op": "add_transaction",
                        "posted_date": "2026-11-30",
                        "amount": "-10.00",
                        "raw_description": "MONTHLY FEE",
                        "rationale": "Guessed fee",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(bad_res)]) == 1
    still_manual = store.get_statement(stmt_id)
    assert still_manual is not None
    assert still_manual.reconciliation_status.value == "manual"

    # Pass 2 (retry on same uncommitted job_id): exact -$15.00 patch -> reconciles to verified!
    good_res = data_dir / "ai_jobs" / "inbox" / "reconcile_good.json"
    good_res.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "job_type": "reconcile_statement",
                "statement_token": stmt_tok,
                "diagnosis_summary": "Missing $15 monthly maintenance fee",
                "patches": [
                    {
                        "op": "add_transaction",
                        "posted_date": "2026-11-30",
                        "amount": "-15.00",
                        "raw_description": "MONTHLY SERVICE FEE",
                        "rationale": "Matches exact -$15.00 delta",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(good_res)]) == 0
    reconciled = store.get_statement(stmt_id)
    assert reconciled is not None
    assert reconciled.reconciliation_status.value == "verified"
    assert reconciled.reconciliation_delta == Decimal("0.00")

    # Re-importing the already-committed job_id must be rejected
    assert run_cli(["import-ai", str(good_res)]) == 1


def test_offline_ai_pii_redaction_few_shot_and_override_non_clobber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AI jobs enforce non-switchable two-pass PII redaction, post-override few-shot examples, and non-clobbering."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Ingest checking CSV containing PII in raw descriptions (member name, email, phone, account-like number)
    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    csv_file = chase_dir / "chase_checking_2026-11.csv"
    csv_file.write_text(
        "Date,Description,Amount,Opening,Closing,Running\n"
        "2026-11-02,ZELLE ALEX RIVERA alex@example.com 555-867-5309 ACCT 77441199,-200.00,5000.00,4550.00,4800.00\n"
        "2026-11-05,LOCAL BAKERY SHOP,-50.00,5000.00,4550.00,4750.00\n"
        "2026-11-08,HARDWARE DEPOT,-200.00,5000.00,4550.00,4550.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest"]) == 0

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    txns = store.get_transactions()
    bakery_txn = next(t for t in txns if "BAKERY" in t.raw_description)
    zelle_txn = next(t for t in txns if "ZELLE" in t.raw_description)

    # Human override on bakery -> dining (should become a post-override few-shot example and never be clobbered)
    assert (
        run_cli(
            [
                "override",
                "set",
                bakery_txn.txn_id,
                "--category",
                "dining",
                "--member",
                "alex",
                "--notes",
                "Saturday pastries",
            ]
        )
        == 0
    )

    # Export categorize job as zip (Pass 2 fires on email, phone, and 8-digit numeral -> exit 3 + warning)
    capsys.readouterr()
    cat_zip = data_dir / "ai_jobs" / "outbox" / "cat1.zip"
    assert run_cli(["export-ai", "categorize", "--format", "zip", "--output", str(cat_zip)]) == 3
    cat1_cap = capsys.readouterr()
    assert "Redaction audit (local-only):" in cat1_cap.out
    assert "REDACTION_PASS2_HIT" in cat1_cap.err

    with zipfile.ZipFile(cat_zip, "r") as zf:
        names = zf.namelist()
        assert set(names) == {"PROMPT.md", "schema.json", "payload.json"}
        payload_text = zf.read("payload.json").decode("utf-8")
        prompt_text = zf.read("PROMPT.md").decode("utf-8")

    # Zero PII leakage checks (Pass 1 + Pass 2)
    for secret in (
        "Alex Rivera",
        "Jordan Kim",
        "Chase Joint Checking",
        "Chase Bank",
        "99881122",
        "alex@example.com",
        "555-867-5309",
        "77441199",
    ):
        assert secret not in payload_text
        assert secret not in prompt_text

    # Typed numbered free-text PII tokens + structured entity tokens MUST appear
    assert "EMAIL_01" in payload_text
    assert "PHONE_01" in payload_text
    assert "NUM_01" in payload_text
    assert "MEMBER_01" in payload_text
    assert "ACCT_CHECKING_01" in payload_text

    payload = json.loads(payload_text)
    # Overridden bakery txn is excluded from unmatched txns and appears in few_shot_examples!
    assert len(payload["transactions"]) == 2
    assert any(
        ex["effective_category_id"] == "dining" and ex["origin"] == "override" for ex in payload["few_shot_examples"]
    )

    # Second export must generate a distinct single-use job_id & redaction map
    cat_zip_2 = data_dir / "ai_jobs" / "outbox" / "cat2.zip"
    assert run_cli(["export-ai", "categorize", "--format", "zip", "--output", str(cat_zip_2)]) == 3
    with zipfile.ZipFile(cat_zip_2, "r") as zf2:
        payload2 = json.loads(zf2.read("payload.json").decode("utf-8"))
    assert payload2["job_id"] != payload["job_id"]

    # Import result as fenced JSON inside a Markdown file (simulating saved AI chat output)
    job_id = payload["job_id"]
    txn_tokens = [t["txn_token"] for t in payload["transactions"]]
    md_result = data_dir / "ai_jobs" / "inbox" / "chat_reply.md"
    result_obj = {
        "job_id": job_id,
        "job_type": "categorize_batch",
        "classifications": [
            {
                "txn_token": txn_tokens[0],
                "category_id": "giving",
                "member_tokens": ["MEMBER_01"],
                "confidence": "0.60",
                "rationale": "Low confidence personal transfer",
            },
            {
                "txn_token": txn_tokens[1],
                "category_id": "shopping",
                "member_tokens": "shared",
                "confidence": "0.92",
                "rationale": "Home hardware store",
            },
        ],
        "proposed_rules": [
            {
                "pattern": "HARDWARE DEPOT",
                "category_id": "shopping",
                "member_tokens": "shared",
                "rationale": "Recurring hardware merchant",
            }
        ],
    }
    md_result.write_text(
        f"Here is your JSON:\n\n```json\n{json.dumps(result_obj, indent=2)}\n```\n",
        encoding="utf-8",
    )

    assert run_cli(["import-ai", str(md_result)]) == 0
    out = capsys.readouterr().out
    assert "HARDWARE DEPOT" in out  # proposed rule printed, NOT auto-activated

    # Verify rules.yaml untouched and overrides.yaml untouched
    rules_raw = yaml.safe_load((data_dir / "config" / "rules.yaml").read_text(encoding="utf-8"))
    assert rules_raw["rules"] == []
    ov_raw = yaml.safe_load((data_dir / "config" / "overrides.yaml").read_text(encoding="utf-8"))
    assert len(ov_raw["overrides"]) == 1
    assert ov_raw["overrides"][0]["txn_id"] == bakery_txn.txn_id

    # Verify unknown token fails atomically on cat2
    bad_token_file = data_dir / "ai_jobs" / "inbox" / "bad_tok.json"
    bad_token_file.write_text(
        json.dumps(
            {
                "job_id": payload2["job_id"],
                "job_type": "categorize_batch",
                "classifications": [
                    {
                        "txn_token": "TXN_999999",
                        "category_id": "shopping",
                        "member_tokens": "shared",
                        "confidence": "0.9",
                        "rationale": "Bad token",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(bad_token_file)]) == 1
    # Verify zelle_txn kept its imported classification from job 1
    reloaded = {t.txn_id: t for t in store.get_transactions()}
    assert reloaded[zelle_txn.txn_id].ai_category_id == "giving"


def test_virtual_accounts_life_events_mad_report_and_export_csv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end Net Worth (virtual Assets/Liabilities), Life Events, MAD anomalies, Markdown report & CSV export."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Seed 4 months out of chronological order (Oct -> Aug -> Nov -> Sep) so Nov has 3 prior months for Median +/- MAD
    months_data = [
        ("2026-10", "107550.00", "111350.00", "5000.00", "-1200.00", None),
        ("2026-08", "100000.00", "103800.00", "5000.00", "-1200.00", None),
        # Nov has an anomalous $2,400 grocery spike + $50,000 one-off home down payment wire
        ("2026-11", "111350.00", "63950.00", "5000.00", "-2400.00", "-50000.00"),
        ("2026-09", "103800.00", "107550.00", "5000.00", "-1250.00", None),
    ]
    assert (
        run_cli(
            [
                "rule",
                "add",
                "--type",
                "merchant_map",
                "--pattern",
                "ACME PAYROLL",
                "--category",
                "income",
                "--member",
                "shared",
            ]
        )
        == 0
    )
    assert (
        run_cli(
            [
                "rule",
                "add",
                "--type",
                "merchant_map",
                "--pattern",
                "WHOLE FOODS",
                "--category",
                "groceries",
                "--member",
                "shared",
            ]
        )
        == 0
    )
    assert (
        run_cli(
            [
                "rule",
                "add",
                "--type",
                "merchant_map",
                "--pattern",
                "ESCROW WIRE",
                "--category",
                "housing",
                "--member",
                "shared",
            ]
        )
        == 0
    )

    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    for m_key, ob, cb, pay, groc, wire in months_data:
        rows = [
            "Date,Description,Amount,Opening,Closing",
            f"{m_key}-01,ACME PAYROLL,{pay},{ob},{cb}",
            f"{m_key}-10,WHOLE FOODS,{groc},{ob},{cb}",
        ]
        if wire is not None:
            rows.append(f"{m_key}-15,ESCROW WIRE HOME DOWN PAYMENT,{wire},{ob},{cb}")
        p = chase_dir / f"chase_checking_{m_key}.csv"
        p.write_text("\n".join(rows) + "\n", encoding="utf-8")
        assert run_cli(["ingest"]) == 0

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    wire_txn = next(t for t in store.get_transactions() if "ESCROW WIRE" in t.raw_description)

    # Record home purchase in virtual Assets (+250k) & virtual Liabilities (-200k) + Life Event
    assert (
        run_cli(
            [
                "asset",
                "set",
                "primary_home",
                "--name",
                "Primary Residence",
                "--category",
                "real_estate",
                "--value",
                "250000",
                "--date",
                "2026-11-15",
                "--ownership",
                "alex=0.5,jordan=0.5",
            ]
        )
        == 0
    )
    assert (
        run_cli(
            [
                "liability",
                "set",
                "family_loan",
                "--name",
                "Private Mortgage Note",
                "--category",
                "mortgage",
                "--value",
                "-200000",
                "--date",
                "2026-11-15",
                "--ownership",
                "alex=0.5,jordan=0.5",
            ]
        )
        == 0
    )
    # Add an old manual vehicle (>90 days old) to verify stale valuation flagging
    assert (
        run_cli(
            [
                "asset",
                "set",
                "family_ev",
                "--name",
                "Family EV",
                "--category",
                "vehicle",
                "--value",
                "30000",
                "--date",
                "2026-06-01",
                "--ownership",
                "alex=1.0",
            ]
        )
        == 0
    )
    assert (
        run_cli(
            [
                "life-event",
                "add",
                "--id",
                "home_purchase_2026",
                "--title",
                "Purchase of Primary Residence",
                "--date",
                "2026-11-15",
                "--type",
                "home_purchase",
                "--txn",
                wire_txn.txn_id,
                "--virtual-entry",
                "primary_home",
                "--virtual-entry",
                "family_loan",
            ]
        )
        == 0
    )

    # Export + import an optional monthly_review AI job and verify de-tokenization in the final report
    rev_md = data_dir / "ai_jobs" / "outbox" / "review.md"
    assert run_cli(["export-ai", "review", "--month", "2026-11", "--format", "md", "--output", str(rev_md)]) == 0
    rev_text = rev_md.read_text(encoding="utf-8")
    assert "Primary Residence" not in rev_text
    rev_payload = json.loads([b.split("```", 1)[0].strip() for b in rev_text.split("```json\n")[1:]][-1])
    rev_res = data_dir / "ai_jobs" / "inbox" / "review_res.json"
    rev_res.write_text(
        json.dumps(
            {
                "job_id": rev_payload["job_id"],
                "job_type": "monthly_review",
                "month": "2026-11",
                "digest_markdown": "- Net worth remained smooth after acquiring ASSET_02 via EVENT_001.",
                "anomalies": [],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(rev_res)]) == 0

    # Generate single-file Markdown report (one-offs excluded by default)
    report_path = data_dir / "reports" / "nov_report.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(report_path)]) == 0
    md = report_path.read_text(encoding="utf-8")

    # Verify Net Worth = 63,950 (checking) + 250,000 (home) + 30,000 (EV) - 200,000 (mortgage) = $143,950.00
    assert "$143,950.00" in md
    assert "Virtual Accounts (`Assets` & `Liabilities`)" in md
    assert "Stale >90d" in md
    # Operating outflows = $2,400 (groceries), $50,000 down payment excluded
    assert "| Operating Outflows | $2,400.00 |" in md
    assert "| Excluded One-Offs | $50,000.00 |" in md
    # Groceries ($2,400 vs median $1,200) must be flagged Above Band with evidence
    assert "| Groceries | $2,400.00 |" in md
    assert "Above Band" in md
    # AI review digest must be de-tokenized back to real household names
    assert "Primary Residence" in md
    assert "Purchase of Primary Residence" in md

    # Report with --include-one-offs includes the $50,000 wire -> Operating Outflows = $52,400.00
    inc_report = data_dir / "reports" / "nov_inc.md"
    assert run_cli(["report", "--month", "2026-11", "--include-one-offs", "--output", str(inc_report)]) == 0
    assert "| Operating Outflows | $52,400.00 |" in inc_report.read_text(encoding="utf-8")

    # Member-scoped report for Alex: 50% of (63,950 + 250,000 - 200,000) + 100% of 30,000 = $86,975.00
    alex_report = data_dir / "reports" / "nov_alex.md"
    assert run_cli(["report", "--month", "2026-11", "--member", "alex", "--output", str(alex_report)]) == 0
    assert "$86,975.00" in alex_report.read_text(encoding="utf-8")

    # Export CSV backup (must work even if config/*.yaml is malformed)
    csv_out = tmp_path / "csv_backup"
    assert run_cli(["export-csv", str(csv_out)]) == 0
    assert (csv_out / "transactions.csv").exists()
    assert (csv_out / "statements.csv").exists()
    assert run_cli(["validate"]) == 0

    (data_dir / "config" / "rules.yaml").write_text(":::broken_yaml:::\n  [\n", encoding="utf-8")
    csv_out_broken = tmp_path / "csv_backup_broken_cfg"
    assert run_cli(["export-csv", str(csv_out_broken)]) == 0
    assert (csv_out_broken / "transactions.csv").read_text(encoding="utf-8") == (
        csv_out / "transactions.csv"
    ).read_text(encoding="utf-8")
    assert (csv_out_broken / "statements.csv").read_text(encoding="utf-8") == (csv_out / "statements.csv").read_text(
        encoding="utf-8"
    )


def _build_minimal_pdf(
    lines: list[str],
    *,
    encrypted: bool = False,
    rotated_lines: list[str] | None = None,
    extra_pages: list[list[str]] | None = None,
) -> bytes:
    """Build a tiny valid PDF-1.4 document readable by pdfplumber without extra dependencies."""

    def _pdf_escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def _encode_page_stream(page_lines: list[str], page_rotated: list[str] | None = None) -> bytes:
        ops: list[str] = []
        for idx, line in enumerate(page_lines):
            y_pos = 740 - idx * 15
            if "\t" in line:
                left, right = line.split("\t", 1)
                ops.extend(
                    [
                        "BT",
                        "/F1 11 Tf",
                        f"1 0 0 1 72 {y_pos} Tm",
                        f"({_pdf_escape(left)}) Tj",
                        f"1 0 0 1 320 {y_pos} Tm",
                        f"({_pdf_escape(right)}) Tj",
                        "ET",
                    ]
                )
            else:
                ops.extend(
                    [
                        "BT",
                        "/F1 11 Tf",
                        f"1 0 0 1 72 {y_pos} Tm",
                        f"({_pdf_escape(line)}) Tj",
                        "ET",
                    ]
                )
        if page_rotated:
            for idx, rline in enumerate(page_rotated):
                x_pos = 540 - idx * 14
                ops.extend(["BT", "/F1 10 Tf", f"0 1 -1 0 {x_pos} 120 Tm", f"({_pdf_escape(rline)}) Tj", "ET"])
        return ("\n".join(ops) + "\n").encode("latin-1") if ops else b""

    page_streams: list[bytes] = [_encode_page_stream(lines, rotated_lines)]
    for p_lines in extra_pages or []:
        page_streams.append(_encode_page_stream(p_lines))

    # Object 1: Catalog, Object 2: Pages, Object 3: Font, then (Page, Contents) pairs
    page_obj_nums: list[int] = []
    page_objects: list[bytes] = []
    next_id = 4
    for stream_bytes in page_streams:
        page_id = next_id
        contents_id = next_id + 1
        next_id += 2
        page_obj_nums.append(page_id)
        page_objects.append(
            (
                f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {contents_id} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        page_objects.append(
            f"{contents_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"endstream\nendobj\n"
        )

    kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_nums)
    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_nums)} >>\nendobj\n".encode("ascii"),
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        *page_objects,
    ]
    encrypt_entry = ""
    if encrypted:
        enc_id = next_id
        objects.append(f"{enc_id} 0 obj\n<< /Filter /Standard /V 1 /R 2 /P -4 >>\nendobj\n".encode("ascii"))
        encrypt_entry = f" /Encrypt {enc_id} 0 R"

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R{encrypt_entry} >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(out)


def test_onboard_two_step_orthogonal_and_pii_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """2-step `caspar onboard start` -> `finish` proves CSV+PDF reconciliation, scrubs PII, and writes config ONLY."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Non-matching filenames with banner rows, separate Debit/Credit columns, footer total, and PII
    amex_dir = data_dir / "statements" / "american_express" / "2026"
    amex_dir.mkdir(parents=True, exist_ok=True)
    amex_csv = amex_dir / "amex_download_nov.csv"
    amex_csv.write_text(
        "American Express Card Statement Export\n"
        "Cardholder: Alex Rivera (Account 88332211)\n"
        "\n"
        "Trans Date,Description,Debit,Credit\n"
        "10/25/2026,WHOLE FOODS MARKET,200.00,\n"
        "11/02/2026,PAYMENT RECEIVED THANK YOU,,50.00\n"
        "11/10/2026,DELTA AIR LINES,100.00,\n"
        "\n"
        "TOTAL ACTIVITY,300.00,50.00\n",
        encoding="utf-8",
    )
    amex_pdf = amex_dir / "Statement_2026_11_18.pdf"
    amex_pdf.write_bytes(
        _build_minimal_pdf(
            [
                "American Express - Amex Gold Card",
                "Prepared for: Alex Rivera   Account Ending: 88332211",
                "Statement Period: 10/19/2026 to 11/18/2026",
                "Previous Balance: $100.00",
                "Payments/Credits: $50.00",
                "New Charges: $300.00",
                "New Balance: $350.00",
            ]
        )
    )

    onboard_md = data_dir / "ai_jobs" / "outbox" / "onboard_amex.md"
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "amex_gold",
                "--name",
                "Amex Gold Card",
                "--institution",
                "American Express",
                "--type",
                "credit_card",
                "--ownership",
                "alex=1.0",
                "--default-member",
                "alex",
                "--identifier",
                "88332211",
                "--csv",
                str(amex_csv),
                "--pdf",
                str(amex_pdf),
                "--output",
                str(onboard_md),
            ]
        )
        == 0
    )

    bundle_text = onboard_md.read_text(encoding="utf-8")
    for secret in ("Alex Rivera", "Amex Gold Card", "American Express", "88332211"):
        assert secret not in bundle_text
    assert "MEMBER_01" in bundle_text

    json_blocks = [blk.split("```", 1)[0].strip() for blk in bundle_text.split("```json\n")[1:]]
    payload = json.loads(json_blocks[-1])
    job_id = payload["job_id"]
    acct_token = payload["account"]["account_token"]

    # Attempt 1: wrong balance (-$300 vs -$350, still grounded in PDF text!) -> fails reconciliation, ZERO writes
    bad_onboard_res = data_dir / "ai_jobs" / "inbox" / "onboard_bad.json"
    bad_onboard_res.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "job_type": "onboard_account",
                "account_token": acct_token,
                "pdf_summary": {
                    "period_start": "2026-10-19",
                    "period_end": "2026-11-18",
                    "currency": "USD",
                    "opening_balance": "-100.00",
                    "closing_balance": "-300.00",
                },
                "csv_profiles": [
                    {
                        "csv_alias": "transactions_csv",
                        "profile_id": "amex_gold_csv",
                        "kind": "transactions",
                        "filename_patterns": ["amex_*.csv"],
                        "header_row_pattern": "^Trans Date,Description,Debit,Credit",
                        "stop_at_blank_row": True,
                        "date_column": "Trans Date",
                        "date_format": "%m/%d/%Y",
                        "description_column": "Description",
                        "debit_column": "Debit",
                        "credit_column": "Credit",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert run_cli(["onboard", "finish", str(bad_onboard_res), "--csv", str(amex_csv), "--pdf", str(amex_pdf)]) == 1
    assert "50.00" in capsys.readouterr().err
    assert not (data_dir / "config" / "csv_profiles" / "amex_gold_csv.yaml").exists()
    accts_before = yaml.safe_load((data_dir / "config" / "accounts.yaml").read_text(encoding="utf-8"))
    assert all(a["account_id"] != "amex_gold" for a in accts_before["accounts"])

    # Attempt 2 (retry on same unapplied job_id): exact balances + totals -> reconciles to 0.00 and saves config ONLY
    good_onboard_res = data_dir / "ai_jobs" / "inbox" / "onboard_good.json"
    good_onboard_res.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "job_type": "onboard_account",
                "account_token": acct_token,
                "pdf_summary": {
                    "period_start": "2026-10-19",
                    "period_end": "2026-11-18",
                    "currency": "USD",
                    "opening_balance": "-100.00",
                    "closing_balance": "-350.00",
                    "total_credits": "50.00",
                    "total_debits": "300.00",
                },
                "csv_profiles": [
                    {
                        "csv_alias": "transactions_csv",
                        "profile_id": "amex_gold_csv",
                        "kind": "transactions",
                        "filename_patterns": ["amex_*.csv"],
                        "header_row_pattern": "^Trans Date,Description,Debit,Credit",
                        "stop_at_blank_row": True,
                        "date_column": "Trans Date",
                        "date_format": "%m/%d/%Y",
                        "description_column": "Description",
                        "debit_column": "Debit",
                        "credit_column": "Credit",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert run_cli(["onboard", "finish", str(good_onboard_res), "--csv", str(amex_csv), "--pdf", str(amex_pdf)]) == 0

    # Verify config written & valid
    assert (data_dir / "config" / "csv_profiles" / "amex_gold_csv.yaml").exists()
    accts_after = yaml.safe_load((data_dir / "config" / "accounts.yaml").read_text(encoding="utf-8"))
    assert any(a["account_id"] == "amex_gold" for a in accts_after["accounts"])
    assert run_cli(["validate"]) == 0

    # Orthogonal guarantee: ZERO database writes and ZERO statement file moves!
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    assert store.get_statements() == []
    assert store.get_transactions() == []
    assert amex_csv.exists()
    assert amex_pdf.exists()

    # Single-use enforcement: reusing applied onboard job must fail
    assert run_cli(["onboard", "finish", str(good_onboard_res), "--csv", str(amex_csv), "--pdf", str(amex_pdf)]) == 1


def test_paired_csv_pdf_extract_brokerage_grounding_and_manual_fast_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Paired CSV+PDF extract, verbatim grounding, brokerage Positions+Activity, manual fast path, and PDF errors."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Configure credit card (Debit/Credit + banner) and brokerage (Positions + Activity + transfer_row_patterns)
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_csv.yaml",
        CsvProfile(
            profile_id="sapphire_csv",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv", "raw_card_*.csv"],
            header_row_pattern=r"^Posted,Merchant,Debit,Credit",
            stop_at_blank_row=True,
            date_column="Posted",
            date_format="%m/%d/%Y",
            description_column="Merchant",
            debit_column="Debit",
            credit_column="Credit",
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "vanguard_positions.yaml",
        CsvProfile(
            profile_id="vanguard_positions",
            account_id="vanguard_taxable",
            kind=CsvProfileKind.HOLDINGS,
            filename_patterns=["*vanguard*_positions.csv"],
            symbol_column="Symbol",
            name_column="Investment Name",
            quantity_column="Shares",
            unit_price_column="Share Price",
            market_value_column="Total Value",
            cash_row_patterns=[r"VMFXX", r"Settlement Fund"],
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "vanguard_activity.yaml",
        CsvProfile(
            profile_id="vanguard_activity",
            account_id="vanguard_taxable",
            kind=CsvProfileKind.TRANSACTIONS,
            filename_patterns=["*vanguard*_activity.csv"],
            date_column="Trade Date",
            date_format="%Y-%m-%d",
            description_column="Transaction Description",
            amount_column="Net Amount",
            transfer_row_patterns=[r"Buy\b", r"Sweep"],
        ),
    )

    # 1. Explicit non-matching credit-card pair -> export-ai extract -> verbatim grounding check -> verified import
    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    card_csv = chase_dir / "raw_card_nov.csv"
    card_csv.write_text(
        "Chase Card Download\n"
        "Posted,Merchant,Debit,Credit\n"
        "11/04/2026,TRADER JOES,150.00,\n"
        "11/12/2026,PAYMENT THANK YOU,,100.00\n"
        "\n"
        "Footer summary ignored\n",
        encoding="utf-8",
    )
    card_pdf = chase_dir / "statement_nov_sapphire.pdf"
    card_pdf.write_bytes(
        _build_minimal_pdf(
            [
                "Sapphire Reserve Statement",
                "Billing Period: 11/01/2026 - 11/30/2026",
                "Previous Balance: $200.00",
                "Payments & Credits: $100.00",
                "Purchases: $150.00",
                "New Balance: $250.00",
            ]
        )
    )

    # Read-only inspect-csv works on any CSV
    capsys.readouterr()
    assert run_cli(["inspect-csv", str(card_csv)]) == 0
    inspect_out = capsys.readouterr().out
    assert "raw_card_nov.csv" in inspect_out
    assert "Posted,Merchant,Debit,Credit" in inspect_out
    assert "TRADER JOES" in inspect_out
    assert "Footer summary ignored" in inspect_out

    ext_card_md = data_dir / "ai_jobs" / "outbox" / "extract_card.md"
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--csv",
                str(card_csv),
                "--pdf",
                str(card_pdf),
                "--output",
                str(ext_card_md),
            ]
        )
        == 0
    )
    card_bundle = ext_card_md.read_text(encoding="utf-8")
    card_payload = json.loads([b.split("```", 1)[0].strip() for b in card_bundle.split("```json\n")[1:]][-1])
    card_job_id = card_payload["job_id"]
    pair_info = card_payload["pairs"][0]

    # Fabricated digit (-250.01 not in PDF text layer) MUST be rejected EVEN WITH --accept-mismatch!
    hallucinated_res = data_dir / "ai_jobs" / "inbox" / "card_hallucinated.json"
    hallucinated_res.write_text(
        json.dumps(
            {
                "job_id": card_job_id,
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": pair_info["pair_id"],
                        "account_token": pair_info["account_token"],
                        "period_start": "2026-11-01",
                        "period_end": "2026-11-30",
                        "currency": "USD",
                        "opening_balance": "-200.00",
                        "closing_balance": "-250.01",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert run_cli(["import-ai", str(hallucinated_res), "--accept-mismatch"]) == 1
    grounding_err = capsys.readouterr().err
    assert "closing_balance" in grounding_err
    assert "-250.01" in grounding_err
    assert LedgerStore(data_dir / "ledger" / "caspar.db").get_statements() == []
    assert card_csv.exists()
    assert card_pdf.exists()

    # Exact verbatim figures -> verified paired commit (files stay in place)
    good_card_res = data_dir / "ai_jobs" / "inbox" / "card_good.json"
    good_card_res.write_text(
        json.dumps(
            {
                "job_id": card_job_id,
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": pair_info["pair_id"],
                        "account_token": pair_info["account_token"],
                        "period_start": "2026-11-01",
                        "period_end": "2026-11-30",
                        "currency": "USD",
                        "opening_balance": "-200.00",
                        "closing_balance": "-250.00",
                        "total_credits": "100.00",
                        "total_debits": "150.00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(good_card_res)]) == 0
    assert card_csv.exists()
    assert card_pdf.exists()
    card_stmt = LedgerStore(data_dir / "ledger" / "caspar.db").get_statements()[0]
    assert card_stmt.source_file == "chase_bank/2026/raw_card_nov.csv"
    assert [c.path for c in card_stmt.companion_files] == ["chase_bank/2026/statement_nov_sapphire.pdf"]

    # 2. Auto-discovered Brokerage Positions + Activity + PDF stem pair in statements/vanguard/2026/
    vg_dir = data_dir / "statements" / "vanguard" / "2026"
    vg_dir.mkdir(parents=True, exist_ok=True)
    (vg_dir / "vanguard_2026-11_positions.csv").write_text(
        "Symbol,Investment Name,Shares,Share Price,Total Value\n"
        "VTI,Vanguard Total Stock ETF,100,285.00,28500.00\n"
        "VMFXX,Federal Money Market Settlement Fund,1500,1.00,1500.00\n",
        encoding="utf-8",
    )
    (vg_dir / "vanguard_2026-11_activity.csv").write_text(
        "Trade Date,Transaction Description,Net Amount\n"
        "2026-11-05,Buy VTI 10 shares,-2850.00\n"
        "2026-11-20,Dividend VTI,125.00\n",
        encoding="utf-8",
    )
    (vg_dir / "vanguard_2026-11.pdf").write_bytes(
        _build_minimal_pdf(
            [
                "Vanguard Brokerage Statement",
                "Statement Period: 2026-11-01 to 2026-11-30",
                "Beginning Value: $29,000.00",
                "Ending Portfolio Value: $30,000.00",
            ]
        )
    )

    # `caspar ingest` detects paired CSV+PDF and leaves it queued for `export-ai extract` (does not prematurely split)
    capsys.readouterr()
    assert run_cli(["ingest"]) == 0
    ingest_pair_out = capsys.readouterr().out
    assert "vanguard_2026-11.pdf" in ingest_pair_out
    assert "vanguard_2026-11_positions.csv" in ingest_pair_out
    assert "vanguard_2026-11_activity.csv" in ingest_pair_out
    assert "export-ai extract" in ingest_pair_out
    assert (vg_dir / "vanguard_2026-11.pdf").exists()
    assert all(
        s.account_id != "vanguard_taxable" for s in LedgerStore(data_dir / "ledger" / "caspar.db").get_statements()
    )

    ext_vg_md = data_dir / "ai_jobs" / "outbox" / "extract_vg.md"
    assert run_cli(["export-ai", "extract", "--output", str(ext_vg_md)]) == 0
    vg_bundle = ext_vg_md.read_text(encoding="utf-8")
    vg_payload = json.loads([b.split("```", 1)[0].strip() for b in vg_bundle.split("```json\n")[1:]][-1])
    vg_pair = vg_payload["pairs"][0]

    vg_res = data_dir / "ai_jobs" / "inbox" / "vg_res.json"
    vg_res.write_text(
        json.dumps(
            {
                "job_id": vg_payload["job_id"],
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": vg_pair["pair_id"],
                        "account_token": vg_pair["account_token"],
                        "period_start": "2026-11-01",
                        "period_end": "2026-11-30",
                        "currency": "USD",
                        "opening_balance": "29000.00",
                        "closing_balance": "30000.00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(vg_res)]) == 0

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    vg_txns = [t for t in store.get_transactions() if t.account_id == "vanguard_taxable"]
    # Both rows stored for auditability; Buy row auto-tagged as internal_transfer, Dividend kept as normal cash flow
    assert len(vg_txns) == 2
    buy_txn = next(t for t in vg_txns if "Buy VTI" in t.raw_description)
    div_txn = next(t for t in vg_txns if "Dividend" in t.raw_description)
    assert buy_txn.is_internal_transfer is True
    assert buy_txn.auto_category_id == "internal_transfer"
    assert div_txn.is_internal_transfer is False

    # Holdings normalized VMFXX -> CASH and reconciled to $30,000.00
    vg_holds = [h for h in store.get_holdings() if h.account_id == "vanguard_taxable"]
    assert {h.symbol for h in vg_holds} == {"VTI", "CASH"}
    assert sum((h.market_value for h in vg_holds), Decimal("0")) == Decimal("30000.00")

    # 3. Zero-AI manual paired fast path on `caspar ingest`
    dec_csv = chase_dir / "sapphire_2026-12.csv"
    dec_csv.write_text(
        "Posted,Merchant,Debit,Credit\n12/05/2026,COFFEE ROASTERS,25.00,\n",
        encoding="utf-8",
    )
    dec_pdf = chase_dir / "sapphire_2026-12.pdf"
    dec_pdf.write_bytes(_build_minimal_pdf(["Sapphire Reserve 2026-12-01 to 2026-12-31 New Balance $275.00"]))
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(dec_csv),
                "--pdf",
                str(dec_pdf),
                "--period",
                "2026-12-01..2026-12-31",
                "--opening",
                "-250.00",
                "--closing",
                "-275.00",
            ]
        )
        == 0
    )
    assert dec_pdf.exists()
    assert dec_csv.exists()

    # 4. Encrypted & Scanned PDF rejection with actionable recovery guidance
    enc_pdf = chase_dir / "encrypted.pdf"
    enc_pdf.write_bytes(_build_minimal_pdf(["Secret"], encrypted=True))
    capsys.readouterr()
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--csv",
                str(dec_csv),
                "--pdf",
                str(enc_pdf),
            ]
        )
        == 1
    )
    enc_err = capsys.readouterr().err
    assert "encrypted.pdf" in enc_err
    assert "decrypt" in enc_err.lower()

    scan_pdf = chase_dir / "scanned.pdf"
    scan_pdf.write_bytes(_build_minimal_pdf([]))
    capsys.readouterr()
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--csv",
                str(dec_csv),
                "--pdf",
                str(scan_pdf),
            ]
        )
        == 1
    )
    scan_err = capsys.readouterr().err
    assert "scanned.pdf" in scan_err
    assert "--skip-text --deskew --rotate-pages --oversample 300" in scan_err

    assert run_cli(["validate"]) == 0


def test_report_sign_safe_uncategorized_stale_statements_and_coverage_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Report routes uncategorized cash flow by sign, flags >45d stale statements, and discloses mid-month coverage."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # 1. Checking statement from August only (>45d stale when reporting November)
    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    old_checking = chase_dir / "chase_checking_2026-08.csv"
    old_checking.write_text(
        "Date,Description,Amount,Opening,Closing\n2026-08-15,AUGUST PAYROLL,3000.00,1000.00,4000.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest"]) == 0

    # 2. Credit card CSV+PDF pair closing mid-month (2026-11-18) with uncategorized inflow (+$200) and outflow (-$50)
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
        CsvProfile(
            profile_id="sapphire_card",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
        ),
    )
    cc_csv = chase_dir / "sapphire_2026-11.csv"
    cc_csv.write_text(
        "Date,Description,Amount,Opening,Closing\n"
        "2026-11-05,CASHBACK REWARD CREDIT,200.00,-200.00,-50.00\n"
        "2026-11-10,CORNER CAFE,-50.00,-200.00,-50.00\n",
        encoding="utf-8",
    )
    cc_pdf = chase_dir / "sapphire_2026-11.pdf"
    cc_pdf.write_bytes(_build_minimal_pdf(["Sapphire Reserve 2026-10-19 to 2026-11-18 Closing Balance $50.00"]))
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(cc_csv),
                "--pdf",
                str(cc_pdf),
                "--period",
                "2026-10-19..2026-11-18",
                "--opening",
                "-200.00",
                "--closing",
                "-50.00",
            ]
        )
        == 0
    )

    report_path = data_dir / "reports" / "nov_check.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(report_path)]) == 0
    md = report_path.read_text(encoding="utf-8")

    # Priority (a): statement-backed Chase Joint Checking (Aug 15) flagged Stale >45d in table & Data Health Banner
    assert "Stale snapshots: 1" in md
    assert "| Chase Joint Checking |" in md
    assert "| Stale >45d |" in md

    # Priority (b): uncategorized +$200 routed to Inflows and -$50 to Outflows (never negative Outflows!)
    assert "| Operating Inflows | $200.00 |" in md
    assert "| Operating Outflows | $50.00 |" in md
    assert "| **Net Cash Flow** | **+$150.00** |" in md
    assert "| Uncategorized | $50.00 |" in md

    # Option A coverage disclosure for accounts closing before 2026-11-30
    assert "Statement coverage note:" in md
    assert "Sapphire Reserve (through 2026-11-18)" in md


def test_credit_card_statement_payment_auto_and_manual_linking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Credit card statements auto-match bank payments, exclude them from spend, and allow manual linking."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
        CsvProfile(
            profile_id="sapphire_card",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
        ),
    )

    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    # 1. Three Sapphire card CSV statements (Sep -$500 partial refund case, Oct -$350 1-pay, Nov -$300 2-pay split)
    for stem, end, amt, bal in (
        ("sapphire_2026-09", "2026-09-18", "-500.00", "-500.00"),
        ("sapphire_2026-10", "2026-10-18", "-350.00", "-350.00"),
        ("sapphire_2026-11", "2026-11-18", "-300.00", "-300.00"),
    ):
        (chase_dir / f"{stem}.csv").write_text(
            f"Date,Description,Amount,Opening,Closing\n{end},RETAIL PURCHASE,{amt},0.00,{bal}\n",
            encoding="utf-8",
        )
    assert run_cli(["ingest"]) == 0

    # 2. Checking statements containing:
    #    - Oct 12: -$450.00 autopay for Sep -$500 statement (reduced by $50 post-close return -> must NOT guess!)
    #    - Nov 10: -$350.00 autopay for Oct -$350 statement (single exact auto-match BEFORE Dec card statement!)
    #    - Nov 25 (-$100) + Dec 08 (-$200): 2-payment prepayment split for Nov -$300 statement (exact subset match!)
    (chase_dir / "chase_checking_2026-10.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n"
        "2026-10-01,ACME PAYROLL,5000.00,10000.00,14550.00\n"
        "2026-10-12,CHASE SAPPHIRE AUTOPAY,-450.00,10000.00,14550.00\n",
        encoding="utf-8",
    )
    (chase_dir / "chase_checking_2026-11.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n"
        "2026-11-01,ACME PAYROLL,5000.00,14550.00,19100.00\n"
        "2026-11-10,CHASE SAPPHIRE AUTOPAY,-350.00,14550.00,19100.00\n"
        "2026-11-25,CHASE CARD PAYMENT,-100.00,14550.00,19100.00\n",
        encoding="utf-8",
    )
    (chase_dir / "chase_checking_2026-12.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n2026-12-08,CHASE CARD PAYMENT,-200.00,19100.00,18900.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest"]) == 0

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    cc_stmts = {s.period_end.isoformat(): s for s in store.get_statements() if s.account_id == "sapphire_card"}
    sep_stmt = cc_stmts["2026-09-18"]
    oct_stmt = cc_stmts["2026-10-18"]
    nov_stmt = cc_stmts["2026-11-18"]

    links_by_stmt: dict[str, list[str]] = {}
    for lnk in store.get_statement_payment_links():
        links_by_stmt.setdefault(lnk.statement_id, []).append(lnk.txn_id)

    # Oct auto-matched 1 payment (-$350); Nov auto-matched 2 prepayments (-$100 + -$200); Sep NOT guessed!
    assert len(links_by_stmt.get(oct_stmt.statement_id, [])) == 1
    assert len(links_by_stmt.get(nov_stmt.statement_id, [])) == 2
    assert sep_stmt.statement_id not in links_by_stmt

    # Auto-linked checking payments are immediately marked internal transfers (not counted as November operating spend)
    txns_by_id = {t.txn_id: t for t in store.get_transactions()}
    oct_pay_txn = txns_by_id[links_by_stmt[oct_stmt.statement_id][0]]
    assert oct_pay_txn.is_internal_transfer is True

    # November report surfaces Sep statement as Unpaid >35d and shows Oct/Nov Paid in Full
    nov_report = data_dir / "reports" / "nov_cc.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(nov_report)]) == 0
    md_before = nov_report.read_text(encoding="utf-8")
    assert "### Credit Card Statement Payments" in md_before
    assert "Unpaid >35d" in md_before
    assert "Paid in Full" in md_before
    # Operating Outflows in Nov = ONLY the $300 Sapphire retail purchase (NOT $350 + $100 bank payments!)
    assert "| Operating Outflows | $300.00 |" in md_before

    # Manually link Sep -$500 statement to Oct 12 -$450 checking autopay with note -> Partial (+$50.00 delta)
    sep_pay_txn = next(t for t in store.get_transactions() if t.amount == Decimal("-450.00"))
    capsys.readouterr()
    assert (
        run_cli(
            [
                "payment-link",
                "set",
                sep_stmt.statement_id,
                "--txn",
                sep_pay_txn.txn_id,
                "--notes",
                "Post-close $50 return",
            ]
        )
        == 0
    )
    assert "partial" in capsys.readouterr().out.lower()
    assert run_cli(["validate"]) == 0

    # Verify payment-link list, report reflection, internal-transfer marking, and CSV export
    capsys.readouterr()
    assert run_cli(["payment-link", "list"]) == 0
    list_out = capsys.readouterr().out
    assert "partial [manual]" in list_out
    assert "paid_in_full [auto]" in list_out

    assert run_cli(["report", "--month", "2026-11", "--output", str(nov_report)]) == 0
    md_after = nov_report.read_text(encoding="utf-8")
    assert "Partial (Post-close $50 return)" in md_after
    reloaded_sep_pay = next(t for t in store.get_transactions() if t.txn_id == sep_pay_txn.txn_id)
    assert reloaded_sep_pay.is_internal_transfer is True

    csv_out = tmp_path / "csv_cc"
    assert run_cli(["export-csv", str(csv_out)]) == 0
    assert (csv_out / "statement_payment_links.csv").exists()

    # Remove manual link cleanly
    assert run_cli(["payment-link", "remove", sep_stmt.statement_id]) == 0
    assert run_cli(["validate"]) == 0


def test_multi_account_csv_consolidated_pdf_and_coarse_pdf_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multi-account CSVs, consolidated PDFs, coarse PDF-only accounts, and hyphen/middle-initial PII redaction."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)
    for prof_file in (data_dir / "config" / "csv_profiles").glob("*.yaml"):
        prof_file.unlink()

    # Configure CMA checking (hyphenated ID) + spousal PDF-only IRA; roth_ira will be created via onboard
    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                Account(
                    account_id="cma_checking",
                    name="Fidelity Cash Management",
                    institution="Fidelity",
                    type=AccountType.CHECKING,
                    account_identifiers=["X99-112233"],
                    currency="USD",
                    ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                    default_member_attribution="shared",
                ),
                Account(
                    account_id="spouse_ira",
                    name="Spouse Traditional IRA",
                    institution="Fidelity",
                    type=AccountType.RETIREMENT,
                    account_identifiers=["222-334455"],
                    currency="USD",
                    ownership={"jordan": Decimal("1.0")},
                    default_member_attribution="jordan",
                ),
            ]
        ),
    )

    # Multi-account Activity CSV (unhyphenated account numbers, leading blanks, core SPAXX sweep, disclaimer footer)
    fid_dir = data_dir / "statements" / "fidelity" / "2026"
    fid_dir.mkdir(parents=True, exist_ok=True)
    hist_csv = fid_dir / "Accounts_History_2026-11-30.csv"
    hist_csv.write_text(
        "\n\n"
        "Run Date,Account,Account Number,Action,Symbol,Description,Amount ($)\n"
        "10/30/2026,CMA,X99112233,REINVESTMENT MONEY MARKET (SPAXX),SPAXX,No Description,-25.00\n"
        "10/30/2026,CMA,X99112233,DIVIDEND RECEIVED MONEY MARKET (SPAXX),SPAXX,No Description,25.00\n"
        "10/15/2026,CMA,X99112233,DIRECT DEPOSIT PAYROLL,,No Description,1000.00\n"
        "10/20/2026,CMA,X99112233,DEBIT CARD GROCERY MARKET,,No Description,-200.00\n"
        "10/10/2026,Roth,111223344,DIVIDEND RECEIVED INDEX FUND (FXAIX),FXAIX,No Description,50.00\n"
        "10/10/2026,Roth,111223344,REINVESTMENT INDEX FUND (FXAIX),FXAIX,No Description,-50.00\n"
        "\n"
        "The data and information in this spreadsheet is provided solely for your use.\n",
        encoding="utf-8",
    )

    # Consolidated multi-account digital PDF (hyphenated numbers + middle-initial member name ALEX M RIVERA)
    pdf_path = fid_dir / "Consolidated_2026-10.pdf"
    pdf_path.write_bytes(
        _build_minimal_pdf(
            [
                "Portfolio Summary October 1, 2026 - October 31, 2026",
                "CASH MANAGEMENT ALEX M RIVERA X99-112233 Beginning $1,000.00 Ending $1,825.00",
                "ROTH IRA ALEX M RIVERA 111-223344 Beginning $10,000.00 Ending $10,450.00",
                "TRADITIONAL IRA JORDAN K RIVERA 222-334455 Beginning $20,000.00 Ending $20,500.00",
            ]
        )
    )

    # 1. Onboard roth_ira using multi-account CSV + consolidated PDF; verify Pass 1 redaction of middle initials & IDs
    onb_bundle = tmp_path / "onb_roth.md"
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "roth_ira",
                "--name",
                "Fidelity Roth IRA",
                "--institution",
                "Fidelity",
                "--type",
                "retirement",
                "--currency",
                "USD",
                "--ownership",
                "alex=1.0",
                "--default-member",
                "alex",
                "--identifier",
                "111-223344",
                "--csv",
                str(hist_csv),
                "--pdf",
                str(pdf_path),
                "--summary-pages",
                "2",
                "--output",
                str(onb_bundle),
            ]
        )
        == 0
    )
    onb_md = onb_bundle.read_text(encoding="utf-8")
    for forbidden in ("ALEX M RIVERA", "JORDAN K RIVERA", "X99-112233", "X99112233", "111-223344", "111223344"):
        assert forbidden not in onb_md
    onb_payload = json.loads([b.split("```", 1)[0].strip() for b in onb_md.split("```json\n")[1:]][-1])
    onb_job_id = str(onb_payload["job_id"])
    onb_acct_obj = onb_payload["account"]
    assert isinstance(onb_acct_obj, dict)
    onb_res = tmp_path / "onb_res.json"
    onb_res.write_text(
        json.dumps(
            {
                "job_id": onb_job_id,
                "job_type": "onboard_account",
                "account_token": str(onb_acct_obj["account_token"]),
                "csv_profiles": [
                    {
                        "csv_alias": "transactions_csv",
                        "profile_id": "fid_multi_history",
                        "kind": "transactions",
                        "account_column": "Account Number",
                        "filename_patterns": ["Accounts_History*.csv"],
                        "header_row_pattern": r"^Run Date,Account,Account Number,",
                        "stop_at_blank_row": True,
                        "ignore_row_patterns": [r"\bREINVESTMENT\b.*\(SPAXX\)"],
                        "date_column": "Run Date",
                        "date_format": "%m/%d/%Y",
                        "description_column": "Action",
                        "amount_column": "Amount ($)",
                        "negate_amount": False,
                        "transfer_row_patterns": [r"^REINVESTMENT\b"],
                    }
                ],
                "pdf_summary": {
                    "period_start": "2026-10-01",
                    "period_end": "2026-10-31",
                    "currency": "USD",
                    "opening_balance": "10000.00",
                    "closing_balance": "10450.00",
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["onboard", "finish", str(onb_res), "--csv", str(hist_csv), "--pdf", str(pdf_path)]) == 0
    assert (data_dir / "config" / "csv_profiles" / "fid_multi_history.yaml").exists()

    # Duplicate --account flag must be rejected cleanly
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--pdf",
                str(pdf_path),
                "--csv",
                str(hist_csv),
                "--account",
                "cma_checking",
                "--account",
                "cma_checking",
            ]
        )
        == 1
    )

    # 2. Export & import consolidated PDF + multi-account CSV across all 3 accounts in ONE job
    ext_bundle = tmp_path / "ext_oct.md"
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--pdf",
                str(pdf_path),
                "--csv",
                str(hist_csv),
                "--account",
                "cma_checking",
                "--account",
                "roth_ira",
                "--account",
                "spouse_ira",
                "--summary-pages",
                "2",
                "--format",
                "md",
                "--output",
                str(ext_bundle),
            ]
        )
        == 0
    )
    ext_md = ext_bundle.read_text(encoding="utf-8")
    ext_payload = json.loads([b.split("```", 1)[0].strip() for b in ext_md.split("```json\n")[1:]][-1])
    ext_job_id = str(ext_payload["job_id"])
    raw_pairs = ext_payload["pairs"]
    assert isinstance(raw_pairs, list)
    assert len(raw_pairs) == 3
    # Shared PDF text appears once; subsequent pairs reference shared_pdf_pair_id
    assert "redacted_pdf_summary_text" in raw_pairs[0]
    assert raw_pairs[1].get("shared_pdf_pair_id") == "PAIR_01"
    assert raw_pairs[2].get("pair_kind") == "pdf_balance_summary"

    rmap_json = json.loads(
        (data_dir / "ai_jobs" / ".redaction_maps" / f"{ext_job_id}.json").read_text(encoding="utf-8")
    )
    balances_by_acct = {
        "cma_checking": ("1000.00", "1825.00"),
        "roth_ira": ("10000.00", "10450.00"),
        "spouse_ira": ("20000.00", "20500.00"),
    }
    ext_stmts: list[dict[str, object]] = []
    for p_entry in raw_pairs:
        assert isinstance(p_entry, dict)
        tok = str(p_entry["account_token"])
        aid = str(rmap_json["accounts"][tok])
        ob, cb = balances_by_acct[aid]
        ext_stmts.append(
            {
                "pair_id": str(p_entry["pair_id"]),
                "account_token": tok,
                "period_start": "2026-10-01",
                "period_end": "2026-10-31",
                "currency": "USD",
                "opening_balance": ob,
                "closing_balance": cb,
            }
        )
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    # Duplicate pair_id in extract_statement must fail atomically with zero writes
    dup_pair_res = tmp_path / "ext_res_dup.json"
    dup_pair_res.write_text(
        json.dumps({"job_id": ext_job_id, "job_type": "extract_statement", "statements": [ext_stmts[0], ext_stmts[0]]}),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(dup_pair_res)]) == 1
    assert len(store.get_statements()) == 0

    ext_res = tmp_path / "ext_res.json"
    ext_res.write_text(
        json.dumps({"job_id": ext_job_id, "job_type": "extract_statement", "statements": ext_stmts}),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(ext_res)]) == 0

    stmts = store.get_statements()
    assert len(stmts) == 3
    assert all(s.reconciliation_status.value == "verified" for s in stmts)
    assert hist_csv.exists()
    assert pdf_path.exists()
    by_acct = {s.account_id: s for s in stmts}
    assert by_acct["cma_checking"].source_file == f"fidelity/2026/{hist_csv.name}"
    assert [c.path for c in by_acct["cma_checking"].companion_files] == [f"fidelity/2026/{pdf_path.name}"]
    assert by_acct["roth_ira"].source_file == f"fidelity/2026/{hist_csv.name}"
    assert [c.path for c in by_acct["roth_ira"].companion_files] == [f"fidelity/2026/{pdf_path.name}"]
    assert by_acct["spouse_ira"].source_file == f"fidelity/2026/{pdf_path.name}"
    assert by_acct["spouse_ira"].companion_files == []

    # 3. Standalone multi-account Positions CSV: --account slicing, atomic pre-check, and per-account dedup
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "fid_multi_positions.yaml",
        CsvProfile(
            profile_id="fid_multi_positions",
            kind=CsvProfileKind.HOLDINGS,
            account_column="Account number",
            filename_patterns=["Portfolio_Positions*.csv"],
            stop_at_blank_row=True,
            symbol_column="Symbol",
            name_column="Description",
            quantity_column="Quantity",
            unit_price_column="Last price",
            market_value_column="Current value",
            cash_row_patterns=[r"\*\*$", "HELD IN MONEY MARKET"],
        ),
    )
    pos_csv = hist_csv.parent / "Portfolio_Positions_Nov-30-2026.csv"
    pos_csv.write_text(
        "Account number,Symbol,Description,Quantity,Last price,Current value,\n"
        "X99112233,SPAXX**,HELD IN MONEY MARKET,,,$2000.00,\n"
        "111223344,FXAIX,FIDELITY 500 INDEX,50,$220.00,$11000.00,\n"
        "\n"
        "Disclaimer footer\n",
        encoding="utf-8",
    )
    # Slice only roth_ira first using --account
    assert run_cli(["ingest", str(pos_csv), "--account", "roth_ira", "--as-of", "2026-11-30"]) == 0
    assert len(store.get_statements()) == 4
    assert pos_csv.exists()
    # Re-ingesting the full multi-account CSV fails atomically on roth_ira without partially committing cma_checking
    assert run_cli(["ingest", str(pos_csv), "--as-of", "2026-11-30"]) == 1
    assert len(store.get_statements()) == 4
    # Ingesting the remaining cma_checking slice succeeds, while re-ingesting cma_checking fails
    assert run_cli(["ingest", str(pos_csv), "--account", "cma_checking", "--as-of", "2026-11-30"]) == 0
    assert len(store.get_statements()) == 5
    assert run_cli(["ingest", str(pos_csv), "--account", "cma_checking", "--as-of", "2026-11-30"]) == 1

    # 4. Multi-account Positions CSV + consolidated PDF with explicit --account ignores unconfigured CSV rows
    pos_extra_csv = hist_csv.parent / "Portfolio_Positions_Extra.csv"
    pos_extra_csv.write_text(
        "Account number,Symbol,Description,Quantity,Last price,Current value,\n"
        "UNCONFIGURED-999,VTI,VANGUARD TOTAL,10,$250.00,$2500.00,\n"
        "111223344,FXAIX,FIDELITY 500 INDEX,50,$220.00,$11000.00,\n",
        encoding="utf-8",
    )
    ext_pos_bundle = tmp_path / "ext_pos_filtered.md"
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--pdf",
                str(pdf_path),
                "--positions-csv",
                str(pos_extra_csv),
                "--account",
                "roth_ira",
                "--account",
                "spouse_ira",
                "--output",
                str(ext_pos_bundle),
            ]
        )
        == 0
    )
    ext_pos_md = ext_pos_bundle.read_text(encoding="utf-8")
    ext_pos_payload = json.loads([b.split("```", 1)[0].strip() for b in ext_pos_md.split("```json\n")[1:]][-1])
    ext_pos_pairs = ext_pos_payload["pairs"]
    assert isinstance(ext_pos_pairs, list)
    assert len(ext_pos_pairs) == 2
    assert ext_pos_pairs[0].get("pair_kind") == "brokerage_positions"
    assert ext_pos_pairs[1].get("pair_kind") == "pdf_balance_summary"

    assert run_cli(["validate"]) == 0
    nov_rep = tmp_path / "nov_multi.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(nov_rep)]) == 0
    rep_md = nov_rep.read_text(encoding="utf-8")
    # Net Worth = $2,000 (CMA) + $11,000 (Roth) + $20,500 (Spouse IRA carried forward from Oct) = $33,500.00
    assert "$33,500.00" in rep_md
    assert "Verified (Prior Month)" in rep_md


def test_multi_section_csv_non_ticker_holdings_prior_date_grounding_and_pdf_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify multi-section CSVs, non-ticker holdings, prior-day grounding, and rotated PDF/middle-name redaction."""
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)

    data_dir = tmp_path / "ws"
    assert run_cli(["init", str(data_dir)]) == 0
    write_yaml_atomic(
        data_dir / "config" / "household.yaml",
        HouseholdConfig(
            reporting_currency="USD",
            members=[
                HouseholdMember(member_id="alex", name="Alex Rivera", role=MemberRole.ADULT),
                HouseholdMember(member_id="jordan", name="Jordan Kim", role=MemberRole.ADULT),
            ],
        ),
    )

    # 4-section stacked CSV: Section 1 brokerage holdings, Section 2 brokerage txns (with >30 rows so middle sections
    # would be hidden by naive head+tail sampling), Section 3 401(k) holdings without a Symbol column, Section 4 codes.
    filler_txns = "\n".join(
        f"88112233,2026-08-{day:02d},2026-08-{day:02d},Dividend,Dividend Received,VMMXX,1.00,1.0,1.00,0.0,1.00,"
        for day in range(1, 26)
    )
    acme_dir = data_dir / "statements" / "acme" / "2026"
    acme_dir.mkdir(parents=True, exist_ok=True)
    stacked_csv = acme_dir / "Brokerage_and_Plan_2026-11-30.csv"
    stacked_csv.write_text(
        "Account Number,Investment Name,Symbol,Shares,Share Price,Total Value,\n"
        "88112233,ACME FEDERAL MONEY MARKET,MMFXX,900000.00,1,900000.00,\n"
        "88112233,ACME FEDERAL MONEY MARKET,MMFXX,25000.00,1,25000.00,\n"
        "\n\n"
        "Account Number,Trade Date,Settlement Date,Transaction Type,Transaction Description,"
        "Symbol,Shares,Share Price,Principal Amount,Fees,Net Amount,\n"
        "88112233,2026-08-27,2026-08-27,Sweep in,Sweep Into Settlement Fund,MMFXX,0.0,1.0,-300000.00,0.0,-300000.00,\n"
        f"{filler_txns}\n"
        "88112233,2026-09-30,2026-09-30,Dividend,Dividend Received,MMFXX,0.0,1.0,500.00,0.0,500.00,\n"
        "88112233,2026-09-30,2026-09-30,Reinvestment,Dividend Reinvestment,MMFXX,500.0,1.0,-500.00,0.0,-500.00,\n"
        "88112233,2026-10-30,2026-10-30,Dividend,Dividend Received,MMFXX,0.0,1.0,2500.00,0.0,2500.00,\n"
        "88112233,2026-10-30,2026-10-30,Reinvestment,Dividend Reinvestment,MMFXX,2500.0,1.0,-2500.00,0.0,-2500.00,\n"
        "\n\n"
        "Plan Number,Plan Name,Fund Name,Shares,Price,Total Value,\n"
        "55443,EMPLOYER 401K PLAN,Target Retire 2035 Tr,200.000,150.000000,30000.00,\n"
        "55443,EMPLOYER 401K PLAN,Instl 500 Index Trust,1000.000,120.500000,120500.00,\n"
        "\n\n"
        "Account Number,Trade Date,Run Date,Transaction Activity,\n"
        "055443,10/02/2026,301009,\n",
        encoding="utf-8",
    )

    # PDF with prior-period closing date ("Value on 09/30/2026"), full middle name ("Jordan Taylor Kim"),
    # upright mailing/advisor/salutation blocks (including on a shared multi-column layout row),
    # and a 90-degree rotated envelope mailing address block that must be discarded before redaction.
    pdf_path = acme_dir / "2026-10_Statement.pdf"
    pdf_path.write_bytes(
        _build_minimal_pdf(
            [
                "Acme Personal Investor Statement",
                "Joint brokerage account XXXX2233",
                "Alex M. Rivera & Jordan Taylor Kim",
                "1234 Maple Lane",
                "Seattle, WA 98101",
                "Dear Valued Customer,",
                "Your Financial Advisor: Bob Vance",
                "999 Oak Boulevard\tValue on 09/30/2026 $922,500.00",
                "Dividends, interest, and capital gains $2,500.00",
                "Value on 10/31/2026 $925,000.00",
            ],
            rotated_lines=[
                "742 EVERGREEN TERRACE",
                "SPRINGFIELD NY 99887",
            ],
        )
    )

    # 1. Onboard start: verify zero PII leaks (middle name, upright/rotated addresses, unconfigured advisor,
    #    multi-column left-hand address), decimal preservation, & all 4 sections
    onb_bundle = tmp_path / "onb_stacked.md"
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "acme_brokerage",
                "--name",
                "Acme Joint Brokerage",
                "--institution",
                "Acme",
                "--type",
                "brokerage",
                "--currency",
                "USD",
                "--ownership",
                "alex=0.5,jordan=0.5",
                "--default-member",
                "shared",
                "--identifier",
                "88112233",
                "--identifier",
                "XXXX2233",
                "--csv",
                str(stacked_csv),
                "--pdf",
                str(pdf_path),
                "--output",
                str(onb_bundle),
            ]
        )
        == 3
    )
    onb_md = onb_bundle.read_text(encoding="utf-8")
    # Zero leaks of full middle name, upright/rotated addresses, unconfigured advisor, or configured identifiers
    for secret in (
        "Rivera",
        "Taylor",
        "Kim",
        "Maple Lane",
        "98101",
        "Dear Valued Customer",
        "Bob Vance",
        "Oak Boulevard",
        "EVERGREEN",
        "NEERGREVE",
        "SPRINGFIELD",
        "99887",
        "88112233",
        "XXXX2233",
    ):
        assert secret not in onb_md
    # Financial summary lines survive allowlist filtering intact
    assert "Value on 09/30/2026 $922,500.00" in onb_md
    assert "Value on 10/31/2026 $925,000.00" in onb_md
    # 6+ digit decimal amounts are preserved (not corrupted to NUM_XX.00), while standalone 6-digit IDs are redacted
    assert "900000.00" in onb_md
    assert "-300000.00" in onb_md
    assert "055443" not in onb_md
    assert "301009" not in onb_md
    # All 4 table sections are exposed in the onboarding CSV sample
    onb_payload = json.loads([b.split("```", 1)[0].strip() for b in onb_md.split("```json\n")[1:]][-1])
    sample_text = str(onb_payload["csv_samples"][0]["sample_lines"])
    assert "--- Table Section 1" in sample_text
    assert "--- Table Section 2" in sample_text
    assert "--- Table Section 3" in sample_text
    assert "--- Table Section 4" in sample_text
    assert "Plan Number,Plan Name,Fund Name" in sample_text

    onb_job_id = str(onb_payload["job_id"])
    acct_token = str(onb_payload["account"]["account_token"])

    # 2. Onboard finish: ungrounded period_start (2026-10-02, neither verbatim nor prior-day) must fail
    bad_date_res = tmp_path / "onb_bad_date.json"
    profiles_payload: list[dict[str, object]] = [
        {
            "csv_alias": "transactions_csv",
            "profile_id": "acme_brok_holdings",
            "kind": "holdings",
            "account_column": "Account Number",
            "filename_patterns": ["Brokerage_and_Plan*.csv"],
            "table_section": 1,
            "symbol_column": "Symbol",
            "name_column": "Investment Name",
            "quantity_column": "Shares",
            "unit_price_column": "Share Price",
            "market_value_column": "Total Value",
            "cash_row_patterns": ["MONEY MARKET"],
        },
        {
            "csv_alias": "transactions_csv",
            "profile_id": "acme_brok_activity",
            "kind": "transactions",
            "account_column": "Account Number",
            "filename_patterns": ["Brokerage_and_Plan*.csv"],
            "table_section": 2,
            "date_column": "Settlement Date",
            "date_format": "%Y-%m-%d",
            "description_column": "Transaction Description",
            "amount_column": "Net Amount",
            "negate_amount": False,
            "transfer_row_patterns": [r"\bReinvestment\b", r"\bSweep in\b"],
        },
    ]
    bad_date_res.write_text(
        json.dumps(
            {
                "job_id": onb_job_id,
                "account_token": acct_token,
                "csv_profiles": profiles_payload,
                "pdf_summary": {
                    "period_start": "2026-10-02",
                    "period_end": "2026-10-31",
                    "currency": "USD",
                    "opening_balance": "922500.00",
                    "closing_balance": "925000.00",
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["onboard", "finish", str(bad_date_res), "--csv", str(stacked_csv), "--pdf", str(pdf_path)]) == 1

    # Prior-period closing date 09/30/2026 grounds period_start=2026-10-01 cleanly, excluding 2026-09-30 txns
    good_onb_res = tmp_path / "onb_good.json"
    good_onb_res.write_text(
        json.dumps(
            {
                "job_id": onb_job_id,
                "account_token": acct_token,
                "csv_profiles": profiles_payload,
                "pdf_summary": {
                    "period_start": "2026-10-01",
                    "period_end": "2026-10-31",
                    "currency": "USD",
                    "opening_balance": "922500.00",
                    "closing_balance": "925000.00",
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["onboard", "finish", str(good_onb_res), "--csv", str(stacked_csv), "--pdf", str(pdf_path)]) == 0

    # 3. Add 401(k) account + Section 3 non-ticker holdings profile (NO symbol_column) sharing exact filename_patterns
    accounts_cfg = AccountsConfig.model_validate(
        yaml.safe_load((data_dir / "config" / "accounts.yaml").read_text(encoding="utf-8"))
    )
    accounts_cfg.accounts.append(
        Account(
            account_id="employer_401k",
            name="Employer 401(k) Plan",
            institution="Acme",
            type=AccountType.RETIREMENT,
            account_identifiers=["55443", "055443"],
            currency="USD",
            ownership={"alex": Decimal("1.0")},
            default_member_attribution="alex",
        )
    )
    write_yaml_atomic(data_dir / "config" / "accounts.yaml", accounts_cfg)
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "acme_401k_holdings.yaml",
        CsvProfile(
            profile_id="acme_401k_holdings",
            kind=CsvProfileKind.HOLDINGS,
            account_column="Plan Number",
            filename_patterns=["Brokerage_and_Plan*.csv"],
            table_section=3,
            name_column="Fund Name",
            quantity_column="Shares",
            unit_price_column="Price",
            market_value_column="Total Value",
        ),
    )

    # 4. export-ai extract with --account acme_brokerage auto-selects dual-table Section 1+2 despite Section 3 pattern
    ext_bundle = tmp_path / "ext_acme.md"
    assert (
        run_cli(
            [
                "export-ai",
                "extract",
                "--csv",
                str(stacked_csv),
                "--pdf",
                str(pdf_path),
                "--account",
                "acme_brokerage",
                "--output",
                str(ext_bundle),
            ]
        )
        == 0
    )
    ext_md = ext_bundle.read_text(encoding="utf-8")
    ext_payload = json.loads([b.split("```", 1)[0].strip() for b in ext_md.split("```json\n")[1:]][-1])
    assert ext_payload["pairs"][0]["pair_kind"] == "brokerage_dual_table_csv"
    ext_job_id = str(ext_payload["job_id"])
    ext_tok = str(ext_payload["pairs"][0]["account_token"])
    ext_res = tmp_path / "ext_acme_res.json"
    ext_res.write_text(
        json.dumps(
            {
                "job_id": ext_job_id,
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": "PAIR_01",
                        "account_token": ext_tok,
                        "period_start": "2026-10-01",
                        "period_end": "2026-10-31",
                        "currency": "USD",
                        "opening_balance": "922500.00",
                        "closing_balance": "925000.00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(ext_res)]) == 0

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    brok_txns = [t for t in store.get_transactions() if t.account_id == "acme_brokerage"]
    # Only October's 2 transactions (2026-10-30) imported; September 30 was cleanly excluded
    assert len(brok_txns) == 2
    assert all(t.posted_date == date(2026, 10, 30) for t in brok_txns)
    assert sum(1 for t in brok_txns if t.is_internal_transfer) == 1

    # 5. Standalone ingest of the same multi-section CSV for employer_401k disambiguates Section 3 without --profile
    assert stacked_csv.exists()
    assert pdf_path.exists()
    assert run_cli(["ingest", str(stacked_csv), "--account", "employer_401k", "--as-of", "2026-11-30"]) == 0

    plan_holdings = [h for h in store.get_holdings() if h.account_id == "employer_401k"]
    assert {h.symbol for h in plan_holdings} == {"TARGET RETIRE 2035 TR", "INSTL 500 INDEX TRUST"}
    assert sum((h.market_value for h in plan_holdings), Decimal("0")) == Decimal("150500.00")

    # 6. Zero-AI paired manual ingest also auto-selects dual-table CSV via --csv --pdf --account --dry-run
    assert stacked_csv.exists()
    copy_csv = stacked_csv.parent / "Brokerage_and_Plan_2026-11-30_copy.csv"
    copy_csv.write_bytes(stacked_csv.read_bytes())
    # Distinct SHA-256 via trailing newline so dry-run reaches full reconciliation
    copy_csv.write_text(copy_csv.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    copy_pdf = pdf_path.parent / "2026-10_Statement_copy.pdf"
    copy_pdf.write_bytes(pdf_path.read_bytes() + b"\n")
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(copy_csv),
                "--pdf",
                str(copy_pdf),
                "--account",
                "acme_brokerage",
                "--period",
                "2026-10-01..2026-10-31",
                "--opening",
                "922500.00",
                "--closing",
                "925000.00",
                "--dry-run",
            ]
        )
        == 0
    )

    assert run_cli(["validate"]) == 0
    rep_path = tmp_path / "nov_stacked_report.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(rep_path)]) == 0
    rep_md = rep_path.read_text(encoding="utf-8")
    assert "$1,075,500.00" in rep_md
    assert "`INSTL 500 INDEX TRUST`" in rep_md
    assert "`TARGET RETIRE 2035 TR`" in rep_md


def test_unlinked_likely_credit_card_payments_missing_statement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Detect unlinked likely CC payments from a brokerage bill-pay account when a card statement is missing."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)
    for prof_file in (data_dir / "config" / "csv_profiles").glob("*.yaml"):
        prof_file.unlink()

    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                Account(
                    account_id="fidelity_brokerage",
                    name="Fidelity Brokerage",
                    institution="Fidelity",
                    type=AccountType.BROKERAGE,
                    currency="USD",
                    ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                    default_member_attribution="shared",
                ),
                Account(
                    account_id="sapphire_card",
                    name="Chase Sapphire",
                    institution="Chase",
                    type=AccountType.CREDIT_CARD,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
                Account(
                    account_id="citi_double_cash",
                    name="Citi Double Cash",
                    institution="Citi",
                    type=AccountType.CREDIT_CARD,
                    currency="USD",
                    ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                    default_member_attribution="shared",
                ),
            ]
        ),
    )

    for pid, acct_id, pat, transfer_pats in (
        ("fidelity_brokerage", "fidelity_brokerage", "fidelity_*.csv", ["REINVESTMENT MONEY MARKET"]),
        ("sapphire_card", "sapphire_card", "sapphire_*.csv", []),
        ("citi_double_cash", "citi_double_cash", "citi_*.csv", []),
    ):
        write_yaml_atomic(
            data_dir / "config" / "csv_profiles" / f"{pid}.yaml",
            CsvProfile(
                profile_id=pid,
                account_id=acct_id,
                filename_patterns=[pat],
                date_column="Date",
                date_format="%Y-%m-%d",
                description_column="Description",
                amount_column="Amount",
                opening_balance_column="Opening",
                closing_balance_column="Closing",
                transfer_row_patterns=transfer_pats,
            ),
        )

    # Rule Citi autopay as Internal Transfer to prove missing statements are still caught even when hidden as transfer
    assert (
        run_cli(
            [
                "rule",
                "add",
                "--type",
                "merchant_map",
                "--pattern",
                "CITI AUTOPAY",
                "--category",
                "internal_transfer",
            ]
        )
        == 0
    )

    # 1. Ingest Chase Sapphire October statement (-$400), leaving Citi Double Cash statement missing
    chase_dir = data_dir / "statements" / "chase" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    (chase_dir / "sapphire_2026-10.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n2026-10-18,GROCERY MARKET,-400.00,0.00,-400.00\n",
        encoding="utf-8",
    )
    # 2. Ingest Fidelity brokerage November bill-pay activity
    fid12_dir = data_dir / "statements" / "fidelity" / "2026"
    fid12_dir.mkdir(parents=True, exist_ok=True)
    (fid12_dir / "fidelity_2026-11.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n"
        "2026-11-10,CHASE SAPPHIRE AUTOPAY,-400.00,50000.00,48550.00\n"
        "2026-11-12,CITI AUTOPAY PAYMENT,-625.00,50000.00,48550.00\n"
        "2026-11-14,AMEX EPAYMENT ACH PMT,-280.00,50000.00,48550.00\n"
        "2026-11-15,CITY WATER BILL PAY,-95.00,50000.00,48550.00\n"
        "2026-11-16,REINVESTMENT MONEY MARKET (SPAXX),-50.00,50000.00,48550.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest"]) == 0

    capsys.readouterr()
    rep_before = data_dir / "reports" / "nov_missing_cc.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(rep_before)]) == 0
    term_before = capsys.readouterr().out
    assert "2 unlinked likely CC payment(s)" in term_before

    md_before = rep_before.read_text(encoding="utf-8")
    section_hdr = "### Likely Credit Card Payments Missing a Matching Statement"
    assert section_hdr in md_before
    missing_section = md_before.split(section_hdr, 1)[1].split("### ", 1)[0]
    assert "CITI AUTOPAY PAYMENT" in missing_section
    assert "Citi Double Cash" in missing_section
    assert "AMEX EPAYMENT ACH PMT" in missing_section
    assert "Unconfigured / Unknown" in missing_section
    assert "CHASE SAPPHIRE AUTOPAY" not in missing_section
    assert "CITY WATER BILL PAY" not in missing_section
    assert "REINVESTMENT MONEY MARKET" not in missing_section

    # 3. Import the missing Citi Double Cash statement & silence the Amex payment via non-transfer override
    citi12_dir = data_dir / "statements" / "citi" / "2026"
    citi12_dir.mkdir(parents=True, exist_ok=True)
    (citi12_dir / "citi_2026-10.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n2026-10-20,AIRLINE TICKET,-625.00,0.00,-625.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest"]) == 0

    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    amex_txn = next(t for t in store.get_transactions() if "AMEX" in t.raw_description)
    assert run_cli(["override", "set", amex_txn.txn_id, "--category", "utilities"]) == 0

    capsys.readouterr()
    rep_after = data_dir / "reports" / "nov_resolved_cc.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(rep_after)]) == 0
    term_after = capsys.readouterr().out
    assert "unlinked likely CC payment(s)" not in term_after

    md_after = rep_after.read_text(encoding="utf-8")
    assert section_hdr not in md_after
    assert "Citi Double Cash" in md_after
    assert "Paid in Full" in md_after
    assert run_cli(["validate"]) == 0


def test_statement_scoped_csv_refund_autopay_suspected_card_and_csv_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify slice_to_period=false, multi-refund CC AutoPay, (Cash) tag filtering, CSV reuse, and diagnostics."""
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)
    data_dir = tmp_path / "ws"
    assert run_cli(["init", str(data_dir)]) == 0
    write_yaml_atomic(
        data_dir / "config" / "household.yaml",
        HouseholdConfig(
            reporting_currency="USD",
            members=[HouseholdMember(member_id="alex", name="Alex Rivera", role=MemberRole.ADULT)],
        ),
    )

    # 1. Defect 1: Onboard statement-scoped credit card CSV with Transaction Date 2 days before period_start
    citi_dir = data_dir / "statements" / "citi" / "2026"
    citi_dir.mkdir(parents=True, exist_ok=True)
    citi_oct_csv = citi_dir / "Statement closed Oct 26, 2026.CSV"
    citi_oct_csv.write_text(
        "Status,Date,Description,Debit,Credit\n"
        "Cleared,10/20/2026,GROCERY MARKET,997.00,\n"
        "Cleared,09/23/2026,MTA*NYCT PAYGO,3.00,\n",
        encoding="utf-8",
    )
    citi_oct_pdf = citi_dir / "October 26.pdf"
    citi_oct_pdf.write_bytes(
        _build_minimal_pdf(
            [
                "Citi Double Cash Card  Account ending in 1863",
                "Billing Period: 09/25/26-10/26/26",
                "Previous balance $0.00",
                "New balance $1,000.00",
            ]
        )
    )
    onb_bundle = tmp_path / "onb_citi.md"
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "citi_double_cash",
                "--name",
                "Citi Double Cash",
                "--institution",
                "Citi",
                "--type",
                "credit_card",
                "--currency",
                "USD",
                "--ownership",
                "alex=1.0",
                "--default-member",
                "alex",
                "--identifier",
                "1863",
                "--csv",
                str(citi_oct_csv),
                "--pdf",
                str(citi_oct_pdf),
                "--output",
                str(onb_bundle),
            ]
        )
        == 0
    )
    onb_md = onb_bundle.read_text(encoding="utf-8")
    assert "slice_to_period" in onb_md
    onb_payload = json.loads([b.split("```", 1)[0].strip() for b in onb_md.split("```json\n")[1:]][-1])
    onb_res = tmp_path / "onb_citi_res.json"
    onb_res.write_text(
        json.dumps(
            {
                "job_id": str(onb_payload["job_id"]),
                "job_type": "onboard_account",
                "account_token": str(onb_payload["account"]["account_token"]),
                "csv_profiles": [
                    {
                        "csv_alias": "transactions_csv",
                        "profile_id": "citi_double_cash_csv",
                        "kind": "transactions",
                        "filename_patterns": ["Statement closed *.CSV"],
                        "date_column": "Date",
                        "date_format": "%m/%d/%Y",
                        "slice_to_period": False,
                        "description_column": "Description",
                        "debit_column": "Debit",
                        "credit_column": "Credit",
                    }
                ],
                "pdf_summary": {
                    "period_start": "2026-09-25",
                    "period_end": "2026-10-26",
                    "currency": "USD",
                    "opening_balance": "0.00",
                    "closing_balance": "-1000.00",
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["onboard", "finish", str(onb_res), "--csv", str(citi_oct_csv), "--pdf", str(citi_oct_pdf)]) == 0

    # Paired ingest of Citi Oct + Nov (Nov has TWO post-close refunds reducing AutoPay from $1000 to $820.74)
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(citi_oct_csv),
                "--pdf",
                str(citi_oct_pdf),
                "--period",
                "2026-09-25..2026-10-26",
                "--opening",
                "0.00",
                "--closing",
                "-1000.00",
            ]
        )
        == 0
    )
    citi_nov_csv = citi_dir / "Statement closed Nov 25, 2026.CSV"
    citi_nov_csv.write_text(
        "Status,Date,Description,Debit,Credit\n"
        "Cleared,11/22/2026,AUTOPAY AUTO-PMT,,-820.74\n"
        "Cleared,11/10/2026,MERCHANT REFUND TWO,,-59.26\n"
        "Cleared,11/06/2026,MERCHANT REFUND ONE,,-120.00\n"
        "Cleared,10/26/2026,LATE POST PURCHASE,250.00,\n",
        encoding="utf-8",
    )
    citi_nov_pdf = citi_dir / "November 25.pdf"
    citi_nov_pdf.write_bytes(
        _build_minimal_pdf(["Billing Period: 10/27/26-11/25/26", "Previous $1,000.00", "New $250.00"])
    )
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(citi_nov_csv),
                "--pdf",
                str(citi_nov_pdf),
                "--period",
                "2026-10-27..2026-11-25",
                "--opening",
                "-1000.00",
                "--closing",
                "-250.00",
            ]
        )
        == 0
    )

    # 2. Defect 4a + Defect 2 + Defect 3: Add Fidelity checking account, reuse ONE multi-month CSV across Oct & Nov PDFs
    existing_accts = AccountsConfig.model_validate(
        yaml.safe_load((data_dir / "config" / "accounts.yaml").read_text(encoding="utf-8"))
    )
    accounts_cfg = AccountsConfig(
        accounts=[
            *existing_accts.accounts,
            Account(
                account_id="fid_cash",
                name="Fidelity Joint Cash",
                institution="Fidelity",
                type=AccountType.CHECKING,
                account_identifiers=["X65144398"],
                currency="USD",
                ownership={"alex": Decimal("1.0")},
                default_member_attribution="alex",
            ),
        ]
    )
    write_yaml_atomic(data_dir / "config" / "accounts.yaml", accounts_cfg)
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "fid_activity.yaml",
        CsvProfile(
            profile_id="fid_activity",
            kind=CsvProfileKind.TRANSACTIONS,
            account_id="fid_cash",
            filename_patterns=["Accounts_History_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "fid_positions.yaml",
        CsvProfile(
            profile_id="fid_positions",
            kind=CsvProfileKind.HOLDINGS,
            account_id="fid_cash",
            filename_patterns=["Portfolio_Positions_*.csv"],
            symbol_column="Symbol",
            name_column="Description",
            quantity_column="Quantity",
            unit_price_column="Price",
            market_value_column="Value",
            cash_row_patterns=["SPAXX"],
        ),
    )

    # Single multi-month CSV covering Oct & Nov (reused across two distinct monthly PDFs!)
    fid_dir = data_dir / "statements" / "fidelity" / "2026"
    fid_dir.mkdir(parents=True, exist_ok=True)
    fid_multi_csv = fid_dir / "Accounts_History_Q4.csv"
    fid_multi_csv.write_text(
        "Date,Description,Amount\n"
        "2026-10-15,DIRECT DEPOSIT PAYROLL (Cash),5000.00\n"
        "2026-11-02,DIRECT DEBIT CAPITAL ONE CRCARDPMT (Cash),-500.00\n"
        "2026-11-06,DIRECT DEBIT ALLIANT VISA PPAYMENT (Cash),-27.00\n"
        "2026-11-06,DIRECT DEBIT TARGET CARD SRPAYMENT (Cash),-17.68\n"
        "2026-11-12,DIRECT DEBIT AMZ_STORECRD_PPAYMENT (Cash),-384.49\n"
        "2026-11-23,DIRECT DEBIT CITI AUTOPAY PAYMENT (Cash),-820.74\n"
        "2026-11-24,DIRECT DEBIT VERIZON PAYMENTREC (Cash),-95.47\n",
        encoding="utf-8",
    )
    fid_oct_pdf = fid_dir / "2026-10.pdf"
    fid_nov_pdf = fid_dir / "2026-11.pdf"
    fid_oct_pdf.write_bytes(
        _build_minimal_pdf(["October 1, 2026 - October 31, 2026", "Beginning $10,000.00 Ending $15,000.00"])
    )
    fid_nov_pdf.write_bytes(
        _build_minimal_pdf(["November 1, 2026 - November 30, 2026", "Beginning $15,000.00 Ending $13,154.62"])
    )

    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(fid_multi_csv),
                "--pdf",
                str(fid_oct_pdf),
                "--period",
                "2026-10-01..2026-10-31",
                "--opening",
                "10000.00",
                "--closing",
                "15000.00",
            ]
        )
        == 0
    )
    assert fid_multi_csv.exists()
    assert fid_oct_pdf.exists()
    fid_oct_stmt = next(
        s for s in LedgerStore(data_dir / "ledger" / "caspar.db").get_statements() if s.account_id == "fid_cash"
    )
    assert fid_oct_stmt.source_file == "fidelity/2026/Accounts_History_Q4.csv"
    assert [c.path for c in fid_oct_stmt.companion_files] == ["fidelity/2026/2026-10.pdf"]

    # Reuse the EXACT SAME in-place multi-month CSV with 2026-11.pdf -> succeeds cleanly!
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(fid_multi_csv),
                "--pdf",
                str(fid_nov_pdf),
                "--period",
                "2026-11-01..2026-11-30",
                "--opening",
                "15000.00",
                "--closing",
                "13154.62",
            ]
        )
        == 0
    )
    assert fid_multi_csv.exists()
    assert fid_nov_pdf.exists()

    # Re-ingesting the same PDF for the same account MUST still fail cleanly
    dup_pdf_copy = fid_dir / "2026-11_dup.pdf"
    dup_pdf_copy.write_bytes(fid_nov_pdf.read_bytes())
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(fid_multi_csv),
                "--pdf",
                str(dup_pdf_copy),
                "--period",
                "2026-11-01..2026-11-30",
                "--opening",
                "15000.00",
                "--closing",
                "13154.62",
            ]
        )
        == 1
    )

    # 3. Defect 4c: Standalone mid-month positions CSV inside 2026-11 produces ZERO continuity warnings
    pos_csv = fid_dir / "Portfolio_Positions_Nov-30-2026.csv"
    pos_csv.write_text("Symbol,Description,Quantity,Price,Value\nSPAXX**,MONEY MARKET,,,13000.00\n", encoding="utf-8")
    capsys.readouterr()
    assert run_cli(["ingest", str(pos_csv), "--as-of", "2026-11-27"]) == 0
    pos_out = capsys.readouterr().out
    assert "Continuity warning" not in pos_out

    # 4. Verify report: multi-refund AutoPay is Paid in Full, Verizon NOT flagged, unconfigured cards NOT blamed on Citi
    rep_nov = data_dir / "reports" / "nov_fixes.md"
    assert run_cli(["report", "--month", "2026-11", "--output", str(rep_nov)]) == 0
    md = rep_nov.read_text(encoding="utf-8")

    cc_pay_section = md.split("### Credit Card Statement Payments", 1)[1].split("### ", 1)[0]
    assert "2026-10-26" in cc_pay_section
    assert "Paid in Full" in cc_pay_section

    missing_section = md.split("### Likely Credit Card Payments Missing a Matching Statement", 1)[1].split("### ", 1)[0]
    assert "VERIZON PAYMENTREC" not in missing_section
    assert "CITI AUTOPAY PAYMENT" not in missing_section
    assert "Citi Double Cash" not in missing_section
    for expected_merchant in (
        "CAPITAL ONE CRCARDPMT",
        "ALLIANT VISA PPAYMENT",
        "TARGET CARD SRPAYMENT",
        "AMZ_STORECRD_PPAYMENT",
    ):
        assert expected_merchant in missing_section
    assert "Unconfigured / Unknown" in missing_section

    # 5. Defect 4c: Capped mismatch diagnostics when >5 rows share |delta|
    citi_dir = data_dir / "statements" / "citi" / "2026"
    citi_dir.mkdir(parents=True, exist_ok=True)
    bad_csv = citi_dir / "Statement closed Dec 25, 2026.CSV"
    bad_rows = "\n".join(f"Cleared,12/0{i}/2026,MTA*NYCT PAYGO,3.00," for i in range(1, 9))
    bad_csv.write_text(f"Status,Date,Description,Debit,Credit\n{bad_rows}\n", encoding="utf-8")
    bad_pdf = citi_dir / "December 25.pdf"
    bad_pdf.write_bytes(_build_minimal_pdf(["Billing Period: 11/26/26-12/25/26"]))
    capsys.readouterr()
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(bad_csv),
                "--pdf",
                str(bad_pdf),
                "--period",
                "2026-11-26..2026-12-25",
                "--opening",
                "-250.00",
                "--closing",
                "-277.00",
            ]
        )
        == 1
    )
    err_out = capsys.readouterr().err
    assert "... and 3 more row(s) matching |delta| (3.00)." in err_out
    assert run_cli(["validate"]) == 0


def test_statements_dir_precedence_and_strict_containment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify statements_dir resolution precedence and strict containment under <statements_dir>/<source_dir>/."""
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)

    data_dir = tmp_path / "ws"
    user_stmts = tmp_path / "user_stmts"
    env_stmts = tmp_path / "env_stmts"
    cli_stmts = tmp_path / "cli_stmts"
    hh_stmts = tmp_path / "hh_stmts"

    assert run_cli(["init", str(data_dir), "--statements-dir", str(user_stmts)]) == 0
    assert user_stmts.is_dir()
    pointer = yaml.safe_load((xdg_dir / "caspar.yaml").read_text(encoding="utf-8"))
    assert pointer["statements_dir"] == str(user_stmts)

    write_yaml_atomic(
        data_dir / "config" / "household.yaml",
        HouseholdConfig(
            reporting_currency="USD",
            statements_dir=str(hh_stmts),
            members=[HouseholdMember(member_id="alex", name="Alex Rivera", role=MemberRole.ADULT)],
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                Account(
                    account_id="chase_checking",
                    name="Chase Checking",
                    institution="Chase Bank",
                    type=AccountType.CHECKING,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
                Account(
                    account_id="vanguard_taxable",
                    name="Vanguard Brokerage",
                    institution="Vanguard",
                    type=AccountType.BROKERAGE,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
            ]
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "chase_checking.yaml",
        CsvProfile(
            profile_id="chase_checking",
            account_id="chase_checking",
            filename_patterns=["chase_checking_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
        ),
    )

    for root, fname, amt in (
        (cli_stmts, "chase_checking_cli.csv", "100.00"),
        (env_stmts, "chase_checking_env.csv", "200.00"),
        (user_stmts, "chase_checking_user.csv", "300.00"),
        (hh_stmts, "chase_checking_hh.csv", "400.00"),
    ):
        sdir = root / "chase_bank" / "2026"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / fname).write_text(
            f"Date,Description,Amount,Opening,Closing\n2026-10-10,PAYROLL,{amt},0.00,{amt}\n",
            encoding="utf-8",
        )

    # 1. --statements-dir beats CASPAR_STATEMENTS_DIR, user config, and household.yaml
    monkeypatch.setenv("CASPAR_STATEMENTS_DIR", str(env_stmts))
    capsys.readouterr()
    assert run_cli(["--statements-dir", str(cli_stmts), "ingest", "--dry-run"]) == 0
    cli_out = capsys.readouterr().out
    assert "chase_checking_cli.csv" in cli_out
    assert "chase_checking_env.csv" not in cli_out

    # 2. CASPAR_STATEMENTS_DIR beats user config and household.yaml
    assert run_cli(["ingest", "--dry-run"]) == 0
    env_out = capsys.readouterr().out
    assert "chase_checking_env.csv" in env_out
    assert "chase_checking_user.csv" not in env_out

    # 3. User config (~/.config/caspar.yaml) beats household.yaml
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)
    assert run_cli(["ingest", "--dry-run"]) == 0
    user_out = capsys.readouterr().out
    assert "chase_checking_user.csv" in user_out
    assert "chase_checking_hh.csv" not in user_out

    # 4. household.yaml statements_dir applies when ~/.config/caspar.yaml omits statements_dir
    (xdg_dir / "caspar.yaml").write_text(yaml.safe_dump({"data_dir": str(data_dir)}), encoding="utf-8")
    assert run_cli(["ingest", "--dry-run"]) == 0
    hh_out = capsys.readouterr().out
    assert "chase_checking_hh.csv" in hh_out

    # Restore pointer to user_stmts and verify strict containment across commands
    (xdg_dir / "caspar.yaml").write_text(
        yaml.safe_dump({"data_dir": str(data_dir), "statements_dir": str(user_stmts)}),
        encoding="utf-8",
    )

    outside_csv = tmp_path / "chase_checking_outside.csv"
    outside_csv.write_text(
        "Date,Description,Amount,Opening,Closing\n2026-10-10,PAYROLL,100.00,0.00,100.00\n",
        encoding="utf-8",
    )
    outside_pdf = tmp_path / "chase_outside.pdf"
    outside_pdf.write_bytes(_build_minimal_pdf(["Statement 2026-10-01 to 2026-10-31 Ending $100.00"]))

    bare_csv = user_stmts / "chase_checking_bare.csv"
    bare_csv.write_text(outside_csv.read_text(encoding="utf-8"), encoding="utf-8")

    vg_dir = user_stmts / "vanguard" / "2026"
    vg_dir.mkdir(parents=True, exist_ok=True)
    wrong_dir_csv = vg_dir / "chase_checking_wrong.csv"
    wrong_dir_csv.write_text(outside_csv.read_text(encoding="utf-8"), encoding="utf-8")
    wrong_dir_pdf = vg_dir / "chase_wrong.pdf"
    wrong_dir_pdf.write_bytes(outside_pdf.read_bytes())

    assert run_cli(["ingest", str(outside_csv)]) == 1
    assert run_cli(["ingest", str(bare_csv)]) == 1
    assert run_cli(["ingest", str(wrong_dir_csv)]) == 1
    assert run_cli(["ingest", str(wrong_dir_csv), "--profile", "chase_checking"]) == 1
    assert run_cli(["ingest", "--source-dir", "chase_bank", str(wrong_dir_csv)]) == 2
    assert run_cli(["export-ai", "extract", "--csv", str(outside_csv), "--pdf", str(outside_pdf)]) == 1
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account",
                "chase_checking",
                "--csv",
                str(outside_csv),
                "--pdf",
                str(outside_pdf),
            ]
        )
        == 1
    )
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account",
                "chase_checking",
                "--csv",
                str(wrong_dir_csv),
                "--pdf",
                str(wrong_dir_pdf),
            ]
        )
        == 1
    )
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "bad_chase",
                "--name",
                "Bad Chase",
                "--institution",
                "Chase Bank",
                "--source-dir",
                "chase_bank",
                "--type",
                "checking",
                "--ownership",
                "alex=1.0",
                "--csv",
                str(wrong_dir_csv),
                "--pdf",
                str(wrong_dir_pdf),
            ]
        )
        == 1
    )
    assert LedgerStore(data_dir / "ledger" / "caspar.db").get_statements() == []


def test_source_dir_decoupling_and_filename_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Accounts sharing institution='Fidelity' isolate colliding filenames via Account/CsvProfile.source_dir."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)
    for pf in (data_dir / "config" / "csv_profiles").glob("*.yaml"):
        pf.unlink()

    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                Account(
                    account_id="fidelity_brokerage",
                    name="Fidelity Consolidated",
                    institution="Fidelity",
                    type=AccountType.BROKERAGE,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
                Account(
                    account_id="fidelity_visa",
                    name="Fidelity Rewards Visa",
                    institution="Fidelity",
                    source_dir="fidelity_visa",
                    type=AccountType.CREDIT_CARD,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
            ]
        ),
    )
    for pid, acct_id, sdir in (
        ("fid_brok_generic", "fidelity_brokerage", "fidelity"),
        ("fid_visa_generic", "fidelity_visa", "fidelity_visa"),
    ):
        write_yaml_atomic(
            data_dir / "config" / "csv_profiles" / f"{pid}.yaml",
            CsvProfile(
                profile_id=pid,
                account_id=acct_id,
                source_dir=sdir,
                filename_patterns=["activity.csv"],
                date_column="Date",
                date_format="%Y-%m-%d",
                description_column="Description",
                amount_column="Amount",
                opening_balance_column="Opening",
                closing_balance_column="Closing",
            ),
        )

    fid_dir = data_dir / "statements" / "fidelity" / "2026"
    visa_dir = data_dir / "statements" / "fidelity_visa" / "2026"
    fid_dir.mkdir(parents=True, exist_ok=True)
    visa_dir.mkdir(parents=True, exist_ok=True)

    (fid_dir / "activity.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n2026-10-10,DIVIDEND,250.00,5000.00,5250.00\n",
        encoding="utf-8",
    )
    (visa_dir / "activity.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n2026-10-12,AIRLINE TICKET,-300.00,0.00,-300.00\n",
        encoding="utf-8",
    )
    assert run_cli(["validate"]) == 0

    # Scoped ingest commits ONLY fidelity_visa/2026/activity.csv
    assert run_cli(["ingest", "--source-dir", "fidelity_visa"]) == 0
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    stmts_after_visa = store.get_statements()
    assert len(stmts_after_visa) == 1
    assert stmts_after_visa[0].account_id == "fidelity_visa"
    assert stmts_after_visa[0].source_file == "fidelity_visa/2026/activity.csv"

    # Full ingest skips fidelity_visa idempotently and ingests fidelity/2026/activity.csv
    assert run_cli(["ingest"]) == 0
    all_stmts = {s.account_id: s.source_file for s in store.get_statements()}
    assert all_stmts == {
        "fidelity_visa": "fidelity_visa/2026/activity.csv",
        "fidelity_brokerage": "fidelity/2026/activity.csv",
    }

    # Backtest supports both --institution "Fidelity" (2 statements) and --source-dir fidelity_visa (1 statement)
    capsys.readouterr()
    assert run_cli(["backtest", "--institution", "Fidelity"]) == 0
    assert "2/2 statement(s) matched identically" in capsys.readouterr().out
    assert run_cli(["backtest", "--source-dir", "fidelity_visa"]) == 0
    assert "1/1 statement(s) matched identically" in capsys.readouterr().out


def test_scan_triage_integrity_and_idempotent_directory_ingest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """caspar scan triages tree buckets, enforces integrity/root placement, and directory ingest is idempotent."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Add a multi-account Fidelity profile where one CSV row belongs to an unconfigured account
    existing_accts = AccountsConfig.model_validate(
        yaml.safe_load((data_dir / "config" / "accounts.yaml").read_text(encoding="utf-8"))
    )
    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                *existing_accts.accounts,
                Account(
                    account_id="fid_cma",
                    name="Fidelity CMA",
                    institution="Fidelity",
                    type=AccountType.CHECKING,
                    account_identifiers=["X9911"],
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
            ]
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
        CsvProfile(
            profile_id="sapphire_card",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "fid_multi.yaml",
        CsvProfile(
            profile_id="fid_multi",
            account_column="Account",
            filename_patterns=["fid_hist_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
        ),
    )

    stmts_root = data_dir / "statements"
    chase_dir = stmts_root / "chase_bank" / "2026"
    vg_dir = stmts_root / "vanguard" / "2026"
    fid_dir = stmts_root / "fidelity" / "2026"
    new_dir = stmts_root / "new_bank" / "2026"
    for d in (chase_dir, vg_dir, fid_dir, new_dir):
        d.mkdir(parents=True, exist_ok=True)

    chase_csv = chase_dir / "chase_checking_2026-10.csv"
    chase_orig = "Date,Description,Amount,Opening,Closing\n2026-10-05,ACME PAYROLL,3000.00,1000.00,4000.00\n"
    chase_csv.write_text(chase_orig, encoding="utf-8")
    (chase_dir / "sapphire_2026-11.csv").write_text(
        "Date,Description,Amount,Opening,Closing\n2026-11-10,CAFE,-25.00,0.00,-25.00\n",
        encoding="utf-8",
    )
    (chase_dir / "sapphire_2026-11.pdf").write_bytes(
        _build_minimal_pdf(["Billing Period 2026-11-01 to 2026-11-30 New Balance $25.00"])
    )
    (vg_dir / "mystery_export.csv").write_text("ColA,ColB\n1,2\n", encoding="utf-8")
    (fid_dir / "fid_hist_2026.csv").write_text(
        "Account,Date,Description,Amount\nX9911,2026-10-05,DEPOSIT,500.00\nUNCONFIG-999,2026-10-06,OTHER,100.00\n",
        encoding="utf-8",
    )
    (new_dir / "stmt.csv").write_text("Date,Description,Amount\n2026-10-01,FOO,-10.00\n", encoding="utf-8")

    # 1. Full read-only scan surfaces unonboarded dir, unmatched CSV, unconfigured account ID, pending pair, ready CSV
    log_before = read_operation_log(data_dir)
    capsys.readouterr()
    assert run_cli(["--verbose", "scan"]) == 0
    scan_out = capsys.readouterr().out
    assert "Source directory 'new_bank'" in scan_out
    assert "Unmatched CSV [vanguard]: vanguard/2026/mystery_export.csv" in scan_out
    assert "UNCONFIG-999" in scan_out
    assert "chase_bank/2026/sapphire_2026-11.pdf" in scan_out
    assert "chase_bank/2026/chase_checking_2026-10.csv" in scan_out
    assert read_operation_log(data_dir) == log_before
    assert LedgerStore(data_dir / "ledger" / "caspar.db").get_statements() == []

    # Scoped scan restricts output to chase_bank
    capsys.readouterr()
    assert run_cli(["--verbose", "scan", "--source-dir", "chase_bank"]) == 0
    scoped_out = capsys.readouterr().out
    assert "chase_checking_2026-10.csv" in scoped_out
    assert "new_bank" not in scoped_out

    # 2. Scoped directory ingest commits chase_checking once, then second ingest is idempotent (0 ops_log growth)
    assert run_cli(["ingest", "--source-dir", "chase_bank"]) == 0
    assert len(LedgerStore(data_dir / "ledger" / "caspar.db").get_statements()) == 1
    log_after_ingest = read_operation_log(data_dir)
    assert len(log_after_ingest) == len(log_before) + 1

    assert run_cli(["ingest", "--source-dir", "chase_bank"]) == 0
    assert len(LedgerStore(data_dir / "ledger" / "caspar.db").get_statements()) == 1
    assert read_operation_log(data_dir) == log_after_ingest

    capsys.readouterr()
    assert run_cli(["--verbose", "scan", "--source-dir", "chase_bank"]) == 0
    after_scan = capsys.readouterr().out
    assert "[5] Already Ingested" in after_scan
    assert "chase_bank/2026/chase_checking_2026-10.csv" in after_scan

    # 3. Bare root file triggers exit 1 in scan
    bare_file = stmts_root / "bare_root.csv"
    bare_file.write_text("Date,Amount\n2026-10-01,1.00\n", encoding="utf-8")
    assert run_cli(["scan"]) == 1
    bare_file.unlink()

    # 4. Modified committed file -> exit 1 in both scan and validate; restored -> exit 0; deleted -> exit 1
    chase_csv.write_text(chase_orig + "2026-10-06,TAMPERED,-1.00,1000.00,3999.00\n", encoding="utf-8")
    assert run_cli(["scan"]) == 1
    assert run_cli(["validate"]) == 1

    chase_csv.write_text(chase_orig, encoding="utf-8")
    assert run_cli(["scan"]) == 0
    assert run_cli(["validate"]) == 0

    chase_csv.unlink()
    assert run_cli(["scan"]) == 1
    assert run_cli(["validate"]) == 1


def test_deterministic_ids_across_independent_rebuilds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Order-independent ingestion across separate workspaces produces identical deterministic IDs and links."""
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)

    def _build_workspace(name: str, order: list[str]) -> Path:
        xdg_dir = tmp_path / f"xdg_{name}"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
        ws_dir = tmp_path / name
        assert run_cli(["init", str(ws_dir)]) == 0
        write_yaml_atomic(
            ws_dir / "config" / "household.yaml",
            HouseholdConfig(
                reporting_currency="USD",
                members=[
                    HouseholdMember(member_id="alex", name="Alex Rivera", role=MemberRole.ADULT),
                    HouseholdMember(member_id="jordan", name="Jordan Kim", role=MemberRole.ADULT),
                ],
            ),
        )
        write_yaml_atomic(
            ws_dir / "config" / "accounts.yaml",
            AccountsConfig(
                accounts=[
                    Account(
                        account_id="chase_checking",
                        name="Chase Joint Checking",
                        institution="Chase Bank",
                        type=AccountType.CHECKING,
                        currency="USD",
                        ownership={"alex": Decimal("0.5"), "jordan": Decimal("0.5")},
                        default_member_attribution="shared",
                    ),
                    Account(
                        account_id="sapphire_card",
                        name="Sapphire Reserve",
                        institution="Chase Bank",
                        type=AccountType.CREDIT_CARD,
                        currency="USD",
                        ownership={"alex": Decimal("1.0")},
                        default_member_attribution="alex",
                    ),
                    Account(
                        account_id="vanguard_taxable",
                        name="Vanguard Brokerage",
                        institution="Vanguard",
                        type=AccountType.BROKERAGE,
                        currency="USD",
                        ownership={"alex": Decimal("0.6"), "jordan": Decimal("0.4")},
                        default_member_attribution="shared",
                    ),
                ]
            ),
        )
        write_yaml_atomic(
            ws_dir / "config" / "csv_profiles" / "chase_checking.yaml",
            CsvProfile(
                profile_id="chase_checking",
                account_id="chase_checking",
                filename_patterns=["chase_checking_*.csv"],
                date_column="Date",
                date_format="%Y-%m-%d",
                description_column="Description",
                amount_column="Amount",
                opening_balance_column="Opening",
                closing_balance_column="Closing",
            ),
        )
        write_yaml_atomic(
            ws_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
            CsvProfile(
                profile_id="sapphire_card",
                account_id="sapphire_card",
                filename_patterns=["sapphire_*.csv"],
                date_column="Date",
                date_format="%Y-%m-%d",
                description_column="Description",
                amount_column="Amount",
                opening_balance_column="Opening",
                closing_balance_column="Closing",
            ),
        )
        write_yaml_atomic(
            ws_dir / "config" / "csv_profiles" / "vanguard_holdings.yaml",
            CsvProfile(
                profile_id="vanguard_holdings",
                account_id="vanguard_taxable",
                kind=CsvProfileKind.HOLDINGS,
                filename_patterns=["vanguard_holdings_*.csv"],
                symbol_column="Symbol",
                name_column="Name",
                quantity_column="Shares",
                market_value_column="MarketValue",
                cash_row_patterns=["VMFXX"],
            ),
        )

        chase_dir = ws_dir / "statements" / "chase_bank" / "2026"
        vg_dir = ws_dir / "statements" / "vanguard" / "2026"
        chase_dir.mkdir(parents=True, exist_ok=True)
        vg_dir.mkdir(parents=True, exist_ok=True)

        chk_sep = chase_dir / "chase_checking_2026-09.csv"
        chk_sep.write_text(
            "Date,Description,Amount,Opening,Closing\n"
            "2026-09-01,PAYROLL,4000.00,10000.00,13990.00\n"
            "2026-09-05,BLUE BOTTLE COFFEE,-5.00,10000.00,13990.00\n"
            "2026-09-05,BLUE BOTTLE COFFEE,-5.00,10000.00,13990.00\n",
            encoding="utf-8",
        )
        chk_oct = chase_dir / "chase_checking_2026-10.csv"
        chk_oct.write_text(
            "Date,Description,Amount,Opening,Closing\n"
            "2026-10-01,PAYROLL,4000.00,13990.00,17390.00\n"
            "2026-10-12,CHASE SAPPHIRE AUTOPAY,-400.00,13990.00,17390.00\n"
            "2026-10-17,DIRECT TRANSFER,-200.00,13990.00,17390.00\n",
            encoding="utf-8",
        )
        sap_sep = chase_dir / "sapphire_2026-09.csv"
        sap_sep.write_text(
            "Date,Description,Amount,Opening,Closing\n2026-09-18,GROCERIES,-400.00,0.00,-400.00\n",
            encoding="utf-8",
        )
        sap_oct_csv = chase_dir / "sapphire_2026-10.csv"
        sap_oct_csv.write_text(
            "Date,Description,Amount,Opening,Closing\n2026-10-18,TRANSFER CREDIT,200.00,-400.00,-200.00\n",
            encoding="utf-8",
        )
        sap_oct_pdf = chase_dir / "sapphire_2026-10.pdf"
        sap_oct_pdf.write_bytes(
            _build_minimal_pdf(["Sapphire 2026-09-19 to 2026-10-18 Opening $400.00 New Balance $200.00"])
        )
        vg_oct = vg_dir / "vanguard_holdings_2026-10.csv"
        vg_oct.write_text(
            "Symbol,Name,Shares,MarketValue\n"
            "VTI,Vanguard Total Stock ETF,50,14000.00\n"
            "VMFXX,Settlement Fund,1000,1000.00\n",
            encoding="utf-8",
        )

        cmds: dict[str, list[str]] = {
            "chk_sep": ["ingest", str(chk_sep)],
            "sap_sep": ["ingest", str(sap_sep)],
            "chk_oct": ["ingest", str(chk_oct)],
            "sap_oct_pair": [
                "ingest",
                "--csv",
                str(sap_oct_csv),
                "--pdf",
                str(sap_oct_pdf),
                "--period",
                "2026-09-19..2026-10-18",
                "--opening",
                "-400.00",
                "--closing",
                "-200.00",
            ],
            "vg_oct": ["ingest", str(vg_oct), "--as-of", "2026-10-31"],
        }
        for step in order:
            assert run_cli(cmds[step]) == 0
        return ws_dir

    ws_a = _build_workspace("ws_a", ["chk_sep", "sap_sep", "chk_oct", "sap_oct_pair", "vg_oct"])
    ws_b = _build_workspace("ws_b", ["vg_oct", "sap_oct_pair", "chk_oct", "sap_sep", "chk_sep"])

    store_a = LedgerStore(ws_a / "ledger" / "caspar.db")
    store_b = LedgerStore(ws_b / "ledger" / "caspar.db")

    stmts_a = sorted((s.statement_id, s.account_id, s.source_file, s.period_end) for s in store_a.get_statements())
    stmts_b = sorted((s.statement_id, s.account_id, s.source_file, s.period_end) for s in store_b.get_statements())
    assert stmts_a == stmts_b

    snaps_a = sorted(
        (b.snapshot_id, b.account_id, b.statement_id, b.as_of_date, b.balance) for b in store_a.get_balances()
    )
    snaps_b = sorted(
        (b.snapshot_id, b.account_id, b.statement_id, b.as_of_date, b.balance) for b in store_b.get_balances()
    )
    assert snaps_a == snaps_b

    holds_a = sorted(
        (h.holding_id, h.account_id, h.statement_id, h.symbol, h.market_value) for h in store_a.get_holdings()
    )
    holds_b = sorted(
        (h.holding_id, h.account_id, h.statement_id, h.symbol, h.market_value) for h in store_b.get_holdings()
    )
    assert holds_a == holds_b

    txns_a = sorted(
        (t.txn_id, t.account_id, t.statement_id, t.dedup_fingerprint, t.transfer_pair_id, t.is_internal_transfer)
        for t in store_a.get_transactions()
    )
    txns_b = sorted(
        (t.txn_id, t.account_id, t.statement_id, t.dedup_fingerprint, t.transfer_pair_id, t.is_internal_transfer)
        for t in store_b.get_transactions()
    )
    assert txns_a == txns_b

    links_a = sorted((p.statement_id, p.txn_id, p.source.value) for p in store_a.get_statement_payment_links())
    links_b = sorted((p.statement_id, p.txn_id, p.source.value) for p in store_b.get_statement_payment_links())
    assert links_a == links_b
    assert len(links_a) == 1

    # Copying human overrides & life events produced against ws_a onto rebuilt ws_b passes validation seamlessly
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg_ws_a"))
    coffee_txn = next(t for t in store_a.get_transactions() if "BLUE BOTTLE" in t.raw_description)
    payroll_txn = next(t for t in store_a.get_transactions() if "PAYROLL" in t.raw_description)
    assert run_cli(["override", "set", coffee_txn.txn_id, "--category", "dining", "--member", "alex"]) == 0
    assert (
        run_cli(
            [
                "life-event",
                "add",
                "--title",
                "Bonus Gift",
                "--date",
                "2026-09-01",
                "--type",
                "windfall",
                "--txn",
                payroll_txn.txn_id,
            ]
        )
        == 0
    )

    (ws_b / "config" / "overrides.yaml").write_text(
        (ws_a / "config" / "overrides.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (ws_b / "config" / "life_events.yaml").write_text(
        (ws_a / "config" / "life_events.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg_ws_b"))
    assert run_cli(["validate"]) == 0


def test_durable_ops_log_and_applied_ai_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ops_log.jsonl records real mutations with SHA-256 provenance & ai_jobs/applied, ignoring dry-runs/reads/fails."""
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)

    data_dir = tmp_path / "ws"
    assert run_cli(["init", str(data_dir)]) == 0
    entries = read_operation_log(data_dir)
    assert len(entries) == 1
    assert entries[0].command == "init"

    write_yaml_atomic(
        data_dir / "config" / "household.yaml",
        HouseholdConfig(
            reporting_currency="USD",
            members=[HouseholdMember(member_id="alex", name="Alex Rivera", role=MemberRole.ADULT)],
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                Account(
                    account_id="chase_checking",
                    name="Chase Checking",
                    institution="Chase Bank",
                    type=AccountType.CHECKING,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
                Account(
                    account_id="sapphire_card",
                    name="Sapphire Reserve",
                    institution="Chase Bank",
                    type=AccountType.CREDIT_CARD,
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
            ]
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "chase_checking.yaml",
        CsvProfile(
            profile_id="chase_checking",
            account_id="chase_checking",
            filename_patterns=["chase_checking_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            opening_balance_column="Opening",
            closing_balance_column="Closing",
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
        CsvProfile(
            profile_id="sapphire_card",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
        ),
    )

    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    amex_dir = data_dir / "statements" / "amex" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    amex_dir.mkdir(parents=True, exist_ok=True)

    chk_csv = chase_dir / "chase_checking_2026-10.csv"
    chk_csv.write_text(
        "Date,Description,Amount,Opening,Closing\n2026-10-05,GROCERY MARKET,-75.00,1000.00,925.00\n",
        encoding="utf-8",
    )
    sap_csv = chase_dir / "sapphire_2026-10.csv"
    sap_csv.write_text(
        "Date,Description,Amount\n2026-10-12,DINER CAFE,-45.00\n",
        encoding="utf-8",
    )
    sap_pdf = chase_dir / "sapphire_2026-10.pdf"
    sap_pdf.write_bytes(_build_minimal_pdf(["Sapphire 2026-10-01 to 2026-10-31 Previous $0.00 New Balance $45.00"]))

    amex_csv = amex_dir / "amex_oct.csv"
    amex_csv.write_text("Date,Description,Amount\n2026-10-14,BOOKSTORE,-30.00\n", encoding="utf-8")
    amex_pdf = amex_dir / "amex_oct.pdf"
    amex_pdf.write_bytes(_build_minimal_pdf(["Amex 2026-10-01 to 2026-10-31 Previous $0.00 New Balance $30.00"]))

    # Non-mutating reads/exports must NOT append to ops_log
    assert run_cli(["validate"]) == 0
    assert run_cli(["scan"]) == 0
    onb_md = data_dir / "ai_jobs" / "outbox" / "onb_amex.md"
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "amex_card",
                "--name",
                "Amex",
                "--institution",
                "Amex",
                "--type",
                "credit_card",
                "--ownership",
                "alex=1.0",
                "--csv",
                str(amex_csv),
                "--pdf",
                str(amex_pdf),
                "--output",
                str(onb_md),
            ]
        )
        == 0
    )
    onb_payload = json.loads(
        [b.split("```", 1)[0].strip() for b in onb_md.read_text(encoding="utf-8").split("```json\n")[1:]][-1]
    )
    onb_job_id = str(onb_payload["job_id"])
    onb_res = data_dir / "ai_jobs" / "inbox" / "onb_amex.json"
    onb_res.write_text(
        json.dumps(
            {
                "job_id": onb_job_id,
                "job_type": "onboard_account",
                "account_token": str(onb_payload["account"]["account_token"]),
                "pdf_summary": {
                    "period_start": "2026-10-01",
                    "period_end": "2026-10-31",
                    "currency": "USD",
                    "opening_balance": "0.00",
                    "closing_balance": "-30.00",
                },
                "csv_profiles": [
                    {
                        "csv_alias": "transactions_csv",
                        "profile_id": "amex_csv",
                        "kind": "transactions",
                        "filename_patterns": ["amex_*.csv"],
                        "date_column": "Date",
                        "date_format": "%Y-%m-%d",
                        "description_column": "Description",
                        "amount_column": "Amount",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert (
        run_cli(["onboard", "finish", str(onb_res), "--csv", str(amex_csv), "--pdf", str(amex_pdf), "--dry-run"]) == 0
    )
    assert run_cli(["ingest", str(chk_csv), "--dry-run"]) == 0
    assert len(read_operation_log(data_dir)) == 1
    assert list((data_dir / "ai_jobs" / "applied").glob("*.json")) == []

    # 1. Real onboard finish logs entry + archives applied AI JSON
    assert run_cli(["onboard", "finish", str(onb_res), "--csv", str(amex_csv), "--pdf", str(amex_pdf)]) == 0
    entries = read_operation_log(data_dir)
    assert len(entries) == 2
    assert entries[-1].command == "onboard finish"
    assert entries[-1].job_id == onb_job_id
    assert entries[-1].applied_result_file == f"ai_jobs/applied/{onb_job_id}.json"
    assert (data_dir / f"ai_jobs/applied/{onb_job_id}.json").is_file()

    # 2. Real ingest logs statement_ids + exact SHA-256 inputs; zero-commit/failed ingest logs nothing
    assert run_cli(["ingest", str(chk_csv)]) == 0
    entries = read_operation_log(data_dir)
    assert len(entries) == 3
    ing_entry = entries[-1]
    assert ing_entry.command == "ingest"
    chk_stmt = next(
        s for s in LedgerStore(data_dir / "ledger" / "caspar.db").get_statements() if s.account_id == "chase_checking"
    )
    assert ing_entry.statement_ids == [chk_stmt.statement_id]
    chk_sha = hashlib.sha256(chk_csv.read_bytes()).hexdigest()
    assert any(i.path == "chase_bank/2026/chase_checking_2026-10.csv" and i.sha256 == chk_sha for i in ing_entry.inputs)

    assert run_cli(["ingest", "--source-dir", "chase_bank"]) == 0  # 0 new statements committed
    assert run_cli(["ingest", str(chk_csv)]) == 1  # duplicate explicit file fails
    assert len(read_operation_log(data_dir)) == 3

    # 3. Export-ai extract + dry-run import-ai -> still 3; real import-ai -> 4 + applied JSON
    ext_md = data_dir / "ai_jobs" / "outbox" / "ext_sap.md"
    assert run_cli(["export-ai", "extract", "--csv", str(sap_csv), "--pdf", str(sap_pdf), "--output", str(ext_md)]) == 0
    ext_payload = json.loads(
        [b.split("```", 1)[0].strip() for b in ext_md.read_text(encoding="utf-8").split("```json\n")[1:]][-1]
    )
    ext_job_id = str(ext_payload["job_id"])
    pair0 = ext_payload["pairs"][0]
    ext_res = data_dir / "ai_jobs" / "inbox" / "ext_sap.json"
    ext_res.write_text(
        json.dumps(
            {
                "job_id": ext_job_id,
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": str(pair0["pair_id"]),
                        "account_token": str(pair0["account_token"]),
                        "period_start": "2026-10-01",
                        "period_end": "2026-10-31",
                        "currency": "USD",
                        "opening_balance": "0.00",
                        "closing_balance": "-45.00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(ext_res), "--dry-run"]) == 0
    assert len(read_operation_log(data_dir)) == 3
    assert not (data_dir / "ai_jobs" / "applied" / f"{ext_job_id}.json").exists()

    assert run_cli(["import-ai", str(ext_res)]) == 0
    entries = read_operation_log(data_dir)
    assert len(entries) == 4
    imp_entry = entries[-1]
    assert imp_entry.command == "import-ai"
    assert imp_entry.job_id == ext_job_id
    assert imp_entry.applied_result_file == f"ai_jobs/applied/{ext_job_id}.json"
    assert (data_dir / f"ai_jobs/applied/{ext_job_id}.json").is_file()
    assert len(imp_entry.statement_ids) == 1

    # 4. Config mutation helpers append entries; read-only report / export-csv do not
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    gro_txn = next(t for t in store.get_transactions() if "GROCERY" in t.raw_description)
    assert run_cli(["override", "set", gro_txn.txn_id, "--category", "groceries"]) == 0
    assert run_cli(["rule", "add", "--type", "merchant_map", "--pattern", "DINER", "--category", "dining"]) == 0
    assert (
        run_cli(
            [
                "asset",
                "set",
                "home",
                "--name",
                "Primary Home",
                "--category",
                "real_estate",
                "--value",
                "500000",
                "--date",
                "2026-10-01",
                "--ownership",
                "alex=1.0",
            ]
        )
        == 0
    )
    assert run_cli(["fx", "set", "--from", "EUR", "--to", "USD", "--date", "2026-10-01", "--rate", "1.08"]) == 0

    entries = read_operation_log(data_dir)
    assert [e.command for e in entries[4:]] == ["override set", "rule add", "asset set", "fx set"]

    assert run_cli(["report", "--month", "2026-10", "--output", str(data_dir / "reports" / "oct.md")]) == 0
    assert run_cli(["export-csv", str(tmp_path / "backup_csv")]) == 0
    assert len(read_operation_log(data_dir)) == 8

    # Every raw JSONL row validates against OperationLogEntry & passes caspar validate
    raw_lines = [ln for ln in (data_dir / OPS_LOG_FILENAME).read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(raw_lines) == 8
    for raw_ln in raw_lines:
        parsed_entry = OperationLogEntry.model_validate_json(raw_ln)
        assert parsed_entry.op_id
        assert parsed_entry.caspar_version
    assert run_cli(["validate"]) == 0

    # Corrupt line in ops_log.jsonl fails caspar validate cleanly
    with (data_dir / OPS_LOG_FILENAME).open("a", encoding="utf-8") as fh:
        fh.write("{corrupt-json\n")
    assert run_cli(["validate"]) == 1


def test_backtest_replay_and_drift_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """caspar backtest replays all provenance types in a read-only sandbox and flags rule/profile/file drift."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Configure Chase card profile, Fidelity consolidated + PDF-only spouse IRA, and active rule
    existing_accts = AccountsConfig.model_validate(
        yaml.safe_load((data_dir / "config" / "accounts.yaml").read_text(encoding="utf-8"))
    )
    write_yaml_atomic(
        data_dir / "config" / "accounts.yaml",
        AccountsConfig(
            accounts=[
                *existing_accts.accounts,
                Account(
                    account_id="fid_cash",
                    name="Fidelity Cash",
                    institution="Fidelity",
                    type=AccountType.CHECKING,
                    account_identifiers=["X9901"],
                    currency="USD",
                    ownership={"alex": Decimal("1.0")},
                    default_member_attribution="alex",
                ),
                Account(
                    account_id="fid_spouse_ira",
                    name="Spouse Traditional IRA",
                    institution="Fidelity",
                    type=AccountType.RETIREMENT,
                    account_identifiers=["222-3344"],
                    currency="USD",
                    ownership={"jordan": Decimal("1.0")},
                    default_member_attribution="jordan",
                ),
            ]
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_card.yaml",
        CsvProfile(
            profile_id="sapphire_card",
            account_id="sapphire_card",
            filename_patterns=["sapphire_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "fid_activity.yaml",
        CsvProfile(
            profile_id="fid_activity",
            account_id="fid_cash",
            filename_patterns=["Accounts_History_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
        ),
    )
    assert (
        run_cli(["rule", "add", "--type", "merchant_map", "--pattern", "WHOLE FOODS", "--category", "groceries"]) == 0
    )
    rule_id = yaml.safe_load((data_dir / "config" / "rules.yaml").read_text(encoding="utf-8"))["rules"][0]["rule_id"]

    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    fid_dir = data_dir / "statements" / "fidelity" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    fid_dir.mkdir(parents=True, exist_ok=True)

    # 1. Standalone checking CSV (Oct: Whole Foods + Sapphire payment)
    chk_oct = chase_dir / "chase_checking_2026-10.csv"
    chk_oct_orig = (
        "Date,Description,Amount,Opening,Closing\n"
        "2026-10-05,WHOLE FOODS MARKET,-120.00,5000.00,4580.00\n"
        "2026-10-20,CHASE SAPPHIRE AUTOPAY,-300.00,5000.00,4580.00\n"
    )
    chk_oct.write_text(chk_oct_orig, encoding="utf-8")
    assert run_cli(["ingest", str(chk_oct)]) == 0

    # 2. Paired CSV+PDF extract for sapphire_card (Oct: -$300, auto-linked to checking autopay)
    sap_oct_csv = chase_dir / "sapphire_2026-10.csv"
    sap_oct_csv.write_text(
        "Date,Description,Amount\n2026-10-10,DINER MARKET,-300.00\n",
        encoding="utf-8",
    )
    sap_oct_pdf = chase_dir / "sapphire_2026-10.pdf"
    sap_oct_pdf.write_bytes(
        _build_minimal_pdf(["Sapphire 2026-10-01 to 2026-10-31 Previous $0.00 New Balance $300.00"])
    )
    ext_sap = data_dir / "ai_jobs" / "outbox" / "bt_sap.md"
    assert (
        run_cli(
            ["export-ai", "extract", "--csv", str(sap_oct_csv), "--pdf", str(sap_oct_pdf), "--output", str(ext_sap)]
        )
        == 0
    )
    sap_p = json.loads(
        [b.split("```", 1)[0].strip() for b in ext_sap.read_text(encoding="utf-8").split("```json\n")[1:]][-1]
    )
    sap_res = data_dir / "ai_jobs" / "inbox" / "bt_sap.json"
    sap_res.write_text(
        json.dumps(
            {
                "job_id": sap_p["job_id"],
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": sap_p["pairs"][0]["pair_id"],
                        "account_token": sap_p["pairs"][0]["account_token"],
                        "period_start": "2026-10-01",
                        "period_end": "2026-10-31",
                        "currency": "USD",
                        "opening_balance": "0.00",
                        "closing_balance": "-300.00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(sap_res)]) == 0

    # 3. Checking statement with mismatch -> accepted manual -> reconciled via AI reconcile patch
    chk_nov = chase_dir / "chase_checking_2026-11.csv"
    chk_nov.write_text(
        "Date,Description,Amount,Opening,Closing\n2026-11-05,COFFEE SHOP,-50.00,4580.00,4515.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest", str(chk_nov), "--accept-mismatch"]) == 0
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    nov_stmt = next(
        s
        for s in store.get_statements()
        if s.account_id == "chase_checking" and s.period_end.strftime("%Y-%m") == "2026-11"
    )
    rec_md = data_dir / "ai_jobs" / "outbox" / "bt_rec.md"
    assert (
        run_cli(
            ["export-ai", "reconcile", "--statement", nov_stmt.statement_id, "--format", "md", "--output", str(rec_md)]
        )
        == 0
    )
    rec_p = json.loads(
        [b.split("```", 1)[0].strip() for b in rec_md.read_text(encoding="utf-8").split("```json\n")[1:]][-1]
    )
    rec_res = data_dir / "ai_jobs" / "inbox" / "bt_rec.json"
    rec_res.write_text(
        json.dumps(
            {
                "job_id": rec_p["job_id"],
                "job_type": "reconcile_statement",
                "statement_token": rec_p["statement_token"],
                "diagnosis_summary": "Add missing $15 fee",
                "patches": [
                    {
                        "op": "add_transaction",
                        "posted_date": "2026-11-30",
                        "amount": "-15.00",
                        "raw_description": "BANK FEE",
                        "rationale": "Exact delta",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(rec_res)]) == 0

    # 4. Multi-month Fidelity CSV reused across Oct & Nov manual pairs + PDF-only Spouse IRA extract
    fid_multi = fid_dir / "Accounts_History_Q4.csv"
    fid_multi.write_text(
        "Date,Description,Amount\n2026-10-15,PAYROLL,1000.00\n2026-11-15,UTILITY BILL,-100.00\n",
        encoding="utf-8",
    )
    fid_oct_pdf = fid_dir / "2026-10.pdf"
    fid_oct_pdf.write_bytes(_build_minimal_pdf(["Oct 1 2026 - Oct 31 2026 Beginning $10,000.00 Ending $11,000.00"]))
    fid_nov_pdf = fid_dir / "2026-11.pdf"
    fid_nov_pdf.write_bytes(_build_minimal_pdf(["Nov 1 2026 - Nov 30 2026 Beginning $11,000.00 Ending $10,900.00"]))
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(fid_multi),
                "--pdf",
                str(fid_oct_pdf),
                "--period",
                "2026-10-01..2026-10-31",
                "--opening",
                "10000.00",
                "--closing",
                "11000.00",
            ]
        )
        == 0
    )
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(fid_multi),
                "--pdf",
                str(fid_nov_pdf),
                "--period",
                "2026-11-01..2026-11-30",
                "--opening",
                "11000.00",
                "--closing",
                "10900.00",
            ]
        )
        == 0
    )

    ira_pdf = fid_dir / "ira_2026-10.pdf"
    ira_pdf.write_bytes(
        _build_minimal_pdf(["Spouse IRA 222-3344 2026-10-01 to 2026-10-31 Beginning $20,000.00 Ending $20,500.00"])
    )
    ext_ira = data_dir / "ai_jobs" / "outbox" / "bt_ira.md"
    assert (
        run_cli(
            ["export-ai", "extract", "--pdf", str(ira_pdf), "--account", "fid_spouse_ira", "--output", str(ext_ira)]
        )
        == 0
    )
    ira_p = json.loads(
        [b.split("```", 1)[0].strip() for b in ext_ira.read_text(encoding="utf-8").split("```json\n")[1:]][-1]
    )
    ira_res = data_dir / "ai_jobs" / "inbox" / "bt_ira.json"
    ira_res.write_text(
        json.dumps(
            {
                "job_id": ira_p["job_id"],
                "job_type": "extract_statement",
                "statements": [
                    {
                        "pair_id": ira_p["pairs"][0]["pair_id"],
                        "account_token": ira_p["pairs"][0]["account_token"],
                        "period_start": "2026-10-01",
                        "period_end": "2026-10-31",
                        "currency": "USD",
                        "opening_balance": "20000.00",
                        "closing_balance": "20500.00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(ira_res)]) == 0

    sap_stmt = next(s for s in store.get_statements() if s.account_id == "sapphire_card")
    db_bytes = (data_dir / "ledger" / "caspar.db").read_bytes()
    log_bytes = (data_dir / OPS_LOG_FILENAME).read_bytes()

    # Read-only backtest passes across --all and every filter option without mutating DB or ops_log
    capsys.readouterr()
    assert run_cli(["backtest", "--all"]) == 0
    bt_all_out = capsys.readouterr().out
    assert "6/6 statement(s) matched identically" in bt_all_out
    assert run_cli(["backtest", "--institution", "Chase Bank"]) == 0
    assert run_cli(["backtest", "--source-dir", "fidelity"]) == 0
    assert run_cli(["backtest", "--account", "fid_cash"]) == 0
    assert run_cli(["backtest", "--period", "2026-10"]) == 0
    assert run_cli(["backtest", "--statement", sap_stmt.statement_id]) == 0
    assert (data_dir / "ledger" / "caspar.db").read_bytes() == db_bytes
    assert (data_dir / OPS_LOG_FILENAME).read_bytes() == log_bytes

    # Drift 1: rule toggle triggers [rule_drift] exit 1 while ledger stays untouched
    assert run_cli(["rule", "toggle", rule_id, "--active", "false"]) == 0
    capsys.readouterr()
    assert run_cli(["backtest", "--all"]) == 1
    assert "[rule_drift]" in capsys.readouterr().out
    assert (data_dir / "ledger" / "caspar.db").read_bytes() == db_bytes
    assert run_cli(["rule", "toggle", rule_id, "--active", "true"]) == 0

    # Drift 2: profile change (negate_amount=True) triggers balance/txn/payment-link diffs -> exit 1
    sap_prof_path = data_dir / "config" / "csv_profiles" / "sapphire_card.yaml"
    sap_prof = CsvProfile.model_validate(yaml.safe_load(sap_prof_path.read_text(encoding="utf-8")))
    write_yaml_atomic(sap_prof_path, sap_prof.model_copy(update={"negate_amount": True}))
    assert run_cli(["backtest", "--account", "sapphire_card"]) == 1
    assert (data_dir / "ledger" / "caspar.db").read_bytes() == db_bytes
    write_yaml_atomic(sap_prof_path, sap_prof)
    assert run_cli(["backtest", "--account", "sapphire_card"]) == 0

    # Drift 3: source file mutation triggers integrity/replay diff -> exit 1 without DB mutation
    chk_oct.write_text(chk_oct_orig.replace("-120.00", "-125.00"), encoding="utf-8")
    assert run_cli(["backtest", "--account", "chase_checking"]) == 1
    assert (data_dir / "ledger" / "caspar.db").read_bytes() == db_bytes


def test_privacy_blocklist_tightened_pass2_redaction_and_audit_summary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify optional config/privacy.yaml, tightened Pass 2 regexes, false-positive safety, and exit-3 audit."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # 1. Workspace is valid when optional config/privacy.yaml is absent
    privacy_path = data_dir / "config" / "privacy.yaml"
    assert not privacy_path.exists()
    assert run_cli(["validate"]) == 0

    # 2. Malformed config/privacy.yaml (unknown key or blank entry) fails validation loudly
    privacy_path.write_text("address:\n  - 123 Oak St\n", encoding="utf-8")
    assert run_cli(["validate"]) == 1
    privacy_path.write_text("addresses:\n  - '   '\n", encoding="utf-8")
    assert run_cli(["validate"]) == 1

    # 3. Valid config/privacy.yaml passes validation and folds into Pass 1 across all AI jobs
    write_yaml_atomic(
        privacy_path,
        PrivacyConfig(
            addresses=["123 Harbor Lane, Poulsbo, WA 98370", "123 Harbor Lane"],
            employers=["Olympus BioLabs Inc."],
            contacts=["Maria Garcia"],
            sensitive_terms=["Cascade Psychiatry", "Smith Family Law"],
            extra_identifiers=["EMP-884422"],
        ),
    )
    assert run_cli(["validate"]) == 0

    # Ingest a checking statement whose rows are 100% covered by Pass 1 (household + accounts + privacy.yaml)
    chase_dir = data_dir / "statements" / "chase_bank" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    clean_csv = chase_dir / "chase_checking_2026-10.csv"
    clean_csv.write_text(
        "Date,Description,Amount,Opening,Closing,Running\n"
        "2026-10-01,DIRECT DEP OLYMPUS BIOLABS INC. ID EMP884422,4000.00,5000.00,8200.00,9000.00\n"
        "2026-10-05,ZELLE MARIA L. GARCIA 123 HARBOR LANE,-500.00,5000.00,8200.00,8500.00\n"
        "2026-10-10,CASCADE PSYCHIATRY OFFICE,-150.00,5000.00,8200.00,8350.00\n"
        "2026-10-12,TRADER JOE'S #123,-100.00,5000.00,8200.00,8250.00\n"
        "2026-10-15,5TH AVE COFFEE & MAIN ST BAKERY,-50.00,5000.00,8200.00,8200.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest"]) == 0

    # Export categorize batch: every sensitive item is caught by Pass 1 -> Pass 2 = 0 hits -> clean exit 0!
    capsys.readouterr()
    cat_clean = tmp_path / "cat_pass1_clean.md"
    assert run_cli(["export-ai", "categorize", "--format", "md", "--output", str(cat_clean)]) == 0
    clean_cap = capsys.readouterr()
    assert "Redaction audit (local-only): Pass 1 =" in clean_cap.out
    assert "Pass 2 = 0 hit(s) (NUM=0, EMAIL=0, PHONE=0, ADDR=0)" in clean_cap.out
    assert "REDACTION_PASS2_HIT" not in clean_cap.err

    clean_md = cat_clean.read_text(encoding="utf-8")
    for secret in (
        "Olympus BioLabs",
        "EMP884422",
        "EMP-884422",
        "Maria",
        "Garcia",
        "123 Harbor Lane",
        "Poulsbo",
        "98370",
        "Cascade Psychiatry",
        "Smith Family Law",
    ):
        assert secret.lower() not in clean_md.lower()
    for token in ("EMPLOYER_01", "ID_01", "PERSON_01", "ADDR_01", "SENSITIVE_01"):
        assert token in clean_md
    # Normal merchants preserved intact
    assert "TRADER JOE'S #123" in clean_md
    assert "5TH AVE COFFEE & MAIN ST BAKERY" in clean_md

    # Also test onboard start with Pass 1 privacy.yaml entries (CSV banner + PDF) -> exit 0, zero raw leaks
    onb_dir = data_dir / "statements" / "pacific_cu" / "2026"
    onb_dir.mkdir(parents=True, exist_ok=True)
    onb_csv = onb_dir / "oct_export.csv"
    onb_csv.write_text(
        "Address: 123 Harbor Lane, Poulsbo, WA 98370\n"
        "Employer: Olympus BioLabs Inc. (EMP-884422)\n"
        "Date,Description,Amount\n"
        "2026-10-05,SAFEWAY #1542,-100.00\n",
        encoding="utf-8",
    )
    onb_pdf = onb_dir / "oct_stmt.pdf"
    onb_pdf.write_bytes(
        _build_minimal_pdf(
            [
                "Pacific CU Account 2026 Summary",
                "Statement Period: 2026-10-01 to 2026-10-31",
                "Opening Balance $1,000.00",
                "Closing Balance $900.00",
            ]
        )
    )
    capsys.readouterr()
    onb_clean_md = tmp_path / "onb_pass1_clean.md"
    assert (
        run_cli(
            [
                "onboard",
                "start",
                "--account-id",
                "pacific_checking",
                "--name",
                "Pacific Checking",
                "--institution",
                "Pacific CU",
                "--type",
                "checking",
                "--currency",
                "USD",
                "--ownership",
                "alex=1.0",
                "--default-member",
                "alex",
                "--csv",
                str(onb_csv),
                "--pdf",
                str(onb_pdf),
                "--output",
                str(onb_clean_md),
            ]
        )
        == 0
    )
    onb_clean_cap = capsys.readouterr()
    assert "Pass 2 = 0 hit(s)" in onb_clean_cap.out
    assert "REDACTION_PASS2_HIT" not in onb_clean_cap.err
    onb_text = onb_clean_md.read_text(encoding="utf-8")
    assert "123 Harbor Lane" not in onb_text
    assert "Olympus BioLabs" not in onb_text
    assert "EMP-884422" not in onb_text
    assert "2026" in onb_text  # Calendar year preserved
    assert "SAFEWAY #1542" in onb_text

    # 4. Tightened Pass 2 regexes (contextual 4-digit suffixes, EIN, SSN, street addresses, PO Box, STATE ZIP)
    #    PLUS false-positive regression checks (merchants, calendar years, monetary amounts, lowercase prepositions)
    pass2_csv = chase_dir / "chase_checking_2026-11.csv"
    pass2_csv.write_text(
        "Date,Description,Amount,Opening,Closing,Running\n"
        "2026-11-01,PAYMENT CARD #7319 ENDING IN 8492 ACCT 6204 ACCOUNT ENDING 5190,-100.00,8200.00,7700.00,8100.00\n"
        "2026-11-02,TAX FILING EIN 91-1234567 SSN 123-45-6789,-100.00,8200.00,7700.00,8000.00\n"
        "2026-11-03,CHECK TO 456 PINE AVE APT 3B PO BOX 789 TACOMA WA 98402 NY 10001-2345,"
        "-100.00,8200.00,7700.00,7900.00\n"
        "2026-11-04,CHECK NO 10042 ACCOUNT 2026 CREDIT CARD 2025 PERIOD ENDING 2026-10-31,"
        "-100.00,8200.00,7700.00,7800.00\n"
        "2026-11-05,24 HOUR FITNESS ACCT 1234.56 item in 12345 or 98370 $1234.56,-100.00,8200.00,7700.00,7700.00\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest", str(pass2_csv)]) == 0

    capsys.readouterr()
    cat_pass2 = tmp_path / "cat_pass2.md"
    assert run_cli(["export-ai", "categorize", "--month", "2026-11", "--format", "md", "--output", str(cat_pass2)]) == 3
    pass2_cap = capsys.readouterr()
    assert "Redaction audit (local-only):" in pass2_cap.out
    assert "Warning [REDACTION_PASS2_HIT]:" in pass2_cap.err
    assert "config/privacy.yaml" in pass2_cap.err
    assert "account_identifiers" in pass2_cap.err

    p2_text = cat_pass2.read_text(encoding="utf-8")
    # Zero leakage of contextual 4-digit suffixes, EIN, SSN, street address, PO Box, and STATE ZIP
    for leaked in (
        "7319",
        "8492",
        "6204",
        "5190",
        "91-1234567",
        "123-45-6789",
        "456 PINE AVE",
        "PO BOX 789",
        "WA 98402",
        "NY 10001-2345",
    ):
        assert leaked not in p2_text
    # Pass 2 ADDR tokens start at ADDR_03 (continuing past Pass 1's 2 configured addresses) with zero collision!
    assert "ADDR_03" in p2_text
    assert "NUM_01" in p2_text

    # False-positive regressions: merchants, calendar years, dates, monetary figures, and lowercase prepositions survive
    assert "CHECK NO 10042" in p2_text
    assert "ACCOUNT 2026" in p2_text
    assert "CREDIT CARD 2025" in p2_text
    assert "PERIOD ENDING 2026-10-31" in p2_text
    assert "24 HOUR FITNESS" in p2_text
    assert "1234.56" in p2_text
    assert "$1234.56" in p2_text
    assert "item in 12345 or 98370" in p2_text

    # 5. Review export redacts privacy.yaml entries (including life event titles) and round-trips detokenization
    assert (
        run_cli(
            [
                "life-event",
                "add",
                "--id",
                "ev_relocation",
                "--title",
                "Relocation from 123 Harbor Lane for Olympus BioLabs Inc.",
                "--date",
                "2026-10-15",
                "--type",
                "other",
            ]
        )
        == 0
    )
    capsys.readouterr()
    rev_md = tmp_path / "rev_oct.md"
    assert run_cli(["export-ai", "review", "--month", "2026-10", "--format", "md", "--output", str(rev_md)]) == 0
    rev_text = rev_md.read_text(encoding="utf-8")
    assert "123 Harbor Lane" not in rev_text
    assert "Olympus BioLabs" not in rev_text
    assert "ADDR_01" in rev_text
    assert "EMPLOYER_01" in rev_text

    rev_payload = json.loads([b.split("```", 1)[0].strip() for b in rev_text.split("```json\n")[1:]][-1])
    rev_res = tmp_path / "rev_oct_res.json"
    rev_res.write_text(
        json.dumps(
            {
                "job_id": rev_payload["job_id"],
                "job_type": "monthly_review",
                "month": "2026-10",
                "digest_markdown": "- Payroll received from EMPLOYER_01 while living at ADDR_01.",
                "anomalies": [],
            }
        ),
        encoding="utf-8",
    )
    assert run_cli(["import-ai", str(rev_res)]) == 0
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    stored_rev = store.get_monthly_review("2026-10")
    assert stored_rev is not None
    assert "Olympus BioLabs Inc." in stored_rev.digest_markdown
    assert "123 Harbor Lane" in stored_rev.digest_markdown


def test_inspect_pdf_local_helper_without_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify `caspar inspect-pdf` works read-only without workspace config and reports SHA-256/allowlist/grounding."""
    # Ensure NO workspace is configured (verify validate exits 2)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-xdg"))
    monkeypatch.delenv("CASPAR_DATA_DIR", raising=False)
    monkeypatch.delenv("CASPAR_STATEMENTS_DIR", raising=False)
    assert run_cli(["validate"]) == 2

    pdf_path = tmp_path / "sample_statement.pdf"
    pdf_bytes = _build_minimal_pdf(
        [
            "Acme Personal Investor Statement",
            "Alex M. Rivera",
            "1234 Maple Lane",
            "Seattle, WA 98101",
            "Dear Valued Customer,",
            "Your Financial Advisor: Bob Vance",
            "999 Oak Boulevard\tValue on 09/30/2026 $10,000.00",
            "Dividends and interest $250.00",
            "Value on 10/31/2026 $10,250.00",
        ],
        rotated_lines=["742 EVERGREEN TERRACE", "SPRINGFIELD NY 99887"],
        extra_pages=[
            [
                "Page 2 Activity Summary",
                "Total Deposits $500.00",
                "As of 10/31/2026",
            ]
        ],
    )
    pdf_path.write_bytes(pdf_bytes)
    expected_sha = hashlib.sha256(pdf_bytes).hexdigest()

    # 1. Default --summary-pages 2 inspects both pages with zero workspace files created
    capsys.readouterr()
    assert run_cli(["inspect-pdf", str(pdf_path)]) == 0
    out_2 = capsys.readouterr().out
    assert expected_sha in out_2
    assert "Pages: 2 (summary pages inspected: 2)" in out_2
    assert "Allowlist line retention (pdf_lines_kept / pdf_lines_total):" in out_2
    # Financial summary lines survive; upright mailing/advisor/salutation & rotated margin lines are stripped
    summary_section = out_2.split("--- Indexed Grounding Dates", 1)[0]
    assert "Value on 09/30/2026 $10,000.00" in summary_section
    assert "Value on 10/31/2026 $10,250.00" in summary_section
    assert "Total Deposits $500.00" in summary_section
    for stripped in ("Maple Lane", "98101", "Dear Valued Customer", "Bob Vance", "Oak Boulevard", "EVERGREEN"):
        assert stripped not in summary_section
    # Grounding dates and numbers are displayed
    assert "2026-09-30" in out_2
    assert "2026-10-31" in out_2
    assert "10250.00" in out_2
    assert not (tmp_path / "no-xdg").exists()

    # 2. --summary-pages 1 restricts summary output to page 1 while still indexing full grounding dates/numbers
    capsys.readouterr()
    assert run_cli(["inspect-pdf", str(pdf_path), "--summary-pages", "1"]) == 0
    out_1 = capsys.readouterr().out
    assert "Pages: 2 (summary pages inspected: 1)" in out_1
    assert "Total Deposits $500.00" not in out_1
    assert "500.00" in out_1  # Still in full-document grounding numbers

    # 3. Sparse-yield PDF surfaces PDF_SPARSE_SUMMARY_YIELD warning
    sparse_pdf = tmp_path / "sparse.pdf"
    sparse_pdf.write_bytes(
        _build_minimal_pdf(
            [
                "Welcome to Your Quarterly Newsletter",
                "Prepared exclusively for household readers",
                "Tips for seasonal budgeting and planning",
                "Closing Balance $100.00",
            ]
        )
    )
    capsys.readouterr()
    assert run_cli(["inspect-pdf", str(sparse_pdf)]) == 0
    assert "PDF_SPARSE_SUMMARY_YIELD" in capsys.readouterr().out

    # 4. Invalid --summary-pages exits 2; encrypted and scanned PDFs fail cleanly with guidance
    assert run_cli(["inspect-pdf", str(pdf_path), "--summary-pages", "0"]) == 2

    enc_pdf = tmp_path / "locked.pdf"
    enc_pdf.write_bytes(_build_minimal_pdf(["Balance $100.00"], encrypted=True))
    capsys.readouterr()
    assert run_cli(["inspect-pdf", str(enc_pdf)]) == 1
    assert "qpdf" in capsys.readouterr().err

    scan_pdf = tmp_path / "scanned.pdf"
    scan_pdf.write_bytes(_build_minimal_pdf([]))
    capsys.readouterr()
    assert run_cli(["inspect-pdf", str(scan_pdf)]) == 1
    assert "ocrmypdf" in capsys.readouterr().err


def test_validate_fx_lossless_export_summary_pages_and_holdings_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify FX validate coverage, lossless statements.csv, uniform --summary-pages, and scan/ingest holdings."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)
    stmts_root = data_dir / "statements"
    chase_dir = stmts_root / "chase_bank" / "2026"
    vg_dir = stmts_root / "vanguard" / "2026"
    chase_dir.mkdir(parents=True, exist_ok=True)
    vg_dir.mkdir(parents=True, exist_ok=True)

    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "vanguard_positions.yaml",
        CsvProfile(
            profile_id="vanguard_positions",
            account_id="vanguard_taxable",
            kind=CsvProfileKind.HOLDINGS,
            filename_patterns=["vanguard_pos*.csv"],
            symbol_column="Symbol",
            name_column="Name",
            quantity_column="Shares",
            unit_price_column="Price",
            market_value_column="Value",
            currency_column="Currency",
        ),
    )
    write_yaml_atomic(
        data_dir / "config" / "csv_profiles" / "sapphire_fx.yaml",
        CsvProfile(
            profile_id="sapphire_fx",
            account_id="sapphire_card",
            filename_patterns=["sapphire_fx_*.csv"],
            date_column="Date",
            date_format="%Y-%m-%d",
            description_column="Description",
            amount_column="Amount",
            currency_column="Currency",
        ),
    )

    # Set a virtual CHF asset (adding temporary CHF FX rate so asset set validates, then clearing fx_rates)
    assert run_cli(["fx", "set", "--from", "CHF", "--to", "USD", "--date", "2026-01-01", "--rate", "1.12"]) == 0
    assert (
        run_cli(
            [
                "asset",
                "set",
                "swiss_watch",
                "--name",
                "Collector Watch",
                "--category",
                "other",
                "--currency",
                "CHF",
                "--value",
                "5000",
                "--date",
                "2026-10-15",
                "--ownership",
                "alex=1.0",
            ]
        )
        == 0
    )

    # Ingest standalone Vanguard positions CSV with GBP holding on historical date 2026-10-15
    vg_pos_csv = vg_dir / "vanguard_pos.csv"
    vg_pos_csv.write_text(
        "Symbol,Name,Shares,Price,Value,Currency\nVWRL,Vanguard FTSE All-World,10,100.00,1000.00,GBP\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest", str(vg_pos_csv), "--as-of", "2026-10-15"]) == 0

    # Ingest paired Chase checking CSV + PDF with explicit total_credits & total_debits
    chase_csv = chase_dir / "chase_checking_2026-10.csv"
    chase_csv.write_text(
        "Date,Description,Amount,Opening,Closing\n"
        "2026-10-05,PAYROLL,300.00,1000.00,1250.00\n"
        "2026-10-12,GROCERY,-50.00,1000.00,1250.00\n",
        encoding="utf-8",
    )
    chase_pdf = chase_dir / "chase_checking_2026-10.pdf"
    chase_pdf_bytes = _build_minimal_pdf(
        [
            "Statement Period 2026-10-01 to 2026-10-31",
            "Beginning Balance $1,000.00 Ending Balance $1,250.00",
            "Total Credits $300.00 Total Debits $50.00",
        ]
    )
    chase_pdf.write_bytes(chase_pdf_bytes)
    chase_pdf_sha = hashlib.sha256(chase_pdf_bytes).hexdigest()
    assert (
        run_cli(
            [
                "ingest",
                "--csv",
                str(chase_csv),
                "--pdf",
                str(chase_pdf),
                "--period",
                "2026-10-01..2026-10-31",
                "--opening",
                "1000.00",
                "--closing",
                "1250.00",
                "--total-credits",
                "300.00",
                "--total-debits",
                "50.00",
            ]
        )
        == 0
    )

    # Ingest foreign-currency card transactions: CAD (no settled USD) and JPY (explicit settled USD)
    assert run_cli(["fx", "set", "--from", "CAD", "--to", "USD", "--date", "2026-01-01", "--rate", "0.73"]) == 0
    assert run_cli(["fx", "set", "--from", "JPY", "--to", "USD", "--date", "2026-01-01", "--rate", "0.0067"]) == 0
    sapphire_csv = chase_dir / "sapphire_fx_2026-10.csv"
    sapphire_csv.write_text(
        "Date,Description,Amount,Currency\n2026-10-10,TORONTO CAFE,-20.00,CAD\n2026-10-12,TOKYO RAMEN,-7500,JPY\n",
        encoding="utf-8",
    )
    assert run_cli(["ingest", str(sapphire_csv)]) == 0
    with sqlite3.connect(data_dir / "ledger" / "caspar.db") as conn:
        conn.execute("UPDATE transactions SET settled_usd_amount = '-50' WHERE currency = 'JPY'")
        conn.commit()

    # 1. Complete FX coverage in caspar validate: reports ALL missing currencies across config & ledger
    write_yaml_atomic(data_dir / "config" / "fx_rates.yaml", FxRatesConfig(fx_rates=[]))
    capsys.readouterr()
    assert run_cli(["validate"]) == 1
    fx_err = capsys.readouterr().err
    for missing_cur in ("CAD", "CHF", "EUR", "GBP"):
        assert f"missing USD FX rate pair for currency '{missing_cur}'" in fx_err
    assert "JPY" not in fx_err

    # Date-aware FX check: rate dated after transaction fails with earliest needed date; adding earlier rate passes
    write_yaml_atomic(
        data_dir / "config" / "fx_rates.yaml",
        FxRatesConfig(
            fx_rates=[
                FxRate(from_currency="EUR", to_currency="USD", rate_date=date(2026, 1, 1), rate=Decimal("1.10")),
                FxRate(from_currency="CHF", to_currency="USD", rate_date=date(2026, 1, 1), rate=Decimal("1.12")),
                FxRate(from_currency="GBP", to_currency="USD", rate_date=date(2026, 1, 1), rate=Decimal("1.27")),
                FxRate(from_currency="CAD", to_currency="USD", rate_date=date(2026, 10, 20), rate=Decimal("0.73")),
            ]
        ),
    )
    capsys.readouterr()
    assert run_cli(["validate"]) == 1
    cad_err = capsys.readouterr().err
    assert "missing USD FX rate for currency 'CAD' on or before 2026-10-10" in cad_err
    assert "'EUR'" not in cad_err
    assert "'CHF'" not in cad_err
    assert "'GBP'" not in cad_err

    assert run_cli(["fx", "set", "--from", "CAD", "--to", "USD", "--date", "2026-10-01", "--rate", "0.73"]) == 0
    assert run_cli(["validate"]) == 0

    # 2. Lossless statements.csv in caspar export-csv (includes companion_files_json, total_credits, total_debits)
    csv_out = tmp_path / "exported_csv"
    assert run_cli(["export-csv", str(csv_out)]) == 0
    with (csv_out / "statements.csv").open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == [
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
        ]
        stmt_rows = list(reader)
    paired_row = next(r for r in stmt_rows if r["account_id"] == "chase_checking")
    assert paired_row["total_credits"] == "300"
    assert paired_row["total_debits"] == "50"
    assert json.loads(paired_row["companion_files_json"]) == [
        {"path": "chase_bank/2026/chase_checking_2026-10.pdf", "sha256": chase_pdf_sha}
    ]

    # 3. Uniform --summary-pages >= 1 CLI validation (exit 2 across inspect-pdf, onboard start, export-ai extract)
    for bad_pages in ("0", "-1"):
        assert run_cli(["inspect-pdf", str(chase_pdf), "--summary-pages", bad_pages]) == 2
        assert (
            run_cli(
                [
                    "onboard",
                    "start",
                    "--account",
                    "chase_checking",
                    "--csv",
                    str(chase_csv),
                    "--pdf",
                    str(chase_pdf),
                    "--summary-pages",
                    bad_pages,
                ]
            )
            == 2
        )
        assert (
            run_cli(
                [
                    "export-ai",
                    "extract",
                    "--csv",
                    str(chase_csv),
                    "--pdf",
                    str(chase_pdf),
                    "--summary-pages",
                    bad_pages,
                ]
            )
            == 2
        )

    # 4. Aligned scan vs. directory ingest holdings coverage semantics
    store = LedgerStore(data_dir / "ledger" / "caspar.db")
    stmt_count_before = len(store.get_statements())
    capsys.readouterr()
    assert run_cli(["--verbose", "scan", "--source-dir", "vanguard"]) == 0
    vg_scan = capsys.readouterr().out
    assert "[5] Already Ingested" in vg_scan
    assert "vanguard/2026/vanguard_pos.csv" in vg_scan
    assert "[4] Ready for Deterministic Ingest" not in vg_scan

    # Directory ingest without --as-of skips already-committed standalone holdings CSV (no bogus date.today() commit)
    assert run_cli(["ingest", "--source-dir", "vanguard"]) == 0
    assert len(store.get_statements()) == stmt_count_before

    # Directory ingest with same explicit --as-of skips; with a new explicit --as-of commits; explicit file rejects dup
    assert run_cli(["ingest", "--source-dir", "vanguard", "--as-of", "2026-10-15"]) == 0
    assert len(store.get_statements()) == stmt_count_before

    assert run_cli(["ingest", "--source-dir", "vanguard", "--as-of", "2026-11-15"]) == 0
    assert len(store.get_statements()) == stmt_count_before + 1

    assert run_cli(["ingest", str(vg_pos_csv), "--as-of", "2026-10-15"]) == 1
