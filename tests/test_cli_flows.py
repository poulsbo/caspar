"""Minimal behavioral CLI test suite covering Caspar's core user flows and invariants."""

from __future__ import annotations

import json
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
    FxRate,
    FxRatesConfig,
    FxSource,
    HouseholdConfig,
    HouseholdMember,
    MemberRole,
)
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


def test_ingest_csv_ofx_transfers_dedup_and_ambiguous_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ingest verifies CSV/OFX parsing, multi-profile failure, SHA-256 & txn dedup, transfer pairing, and PDF notice."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Create a checking CSV with 2 identical legitimate same-day coffees, payroll, and a card payment transfer
    checking_csv = data_dir / "inbox" / "chase_checking_2026-11.csv"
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
    assert "multiple profiles" in capsys.readouterr().err.lower()
    ambig_path.unlink()

    # Add credit-card OFX (SGML 1.x) containing the matching +500 payment + Trader Joe's grocery spend
    cc_ofx = data_dir / "inbox" / "sapphire_2026-11.ofx"
    cc_ofx.write_text(
        "OFXHEADER:100\n\n<OFX><CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS>"
        "<CURDEF>USD<CCACCTFROM><ACCTID>44556677</CCACCTFROM>"
        "<BANKTRANLIST><DTSTART>20261101<DTEND>20261130"
        "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261110<TRNAMT>-120.00<NAME>TRADER JOE'S #124</STMTTRN>"
        "<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261116<TRNAMT>500.00<NAME>PAYMENT THANK YOU</STMTTRN>"
        "</BANKTRANLIST><LEDGERBAL><BALAMT>-120.00<DTASOF>20261130</LEDGERBAL>"
        "</CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1></OFX>\n",
        encoding="utf-8",
    )

    # Add brokerage OFX (holdings with omitted UNITPRICE on VTI to test derived statement pricing + cash sweep)
    brok_ofx = data_dir / "inbox" / "vanguard_2026-11.qfx"
    brok_ofx.write_text(
        "<OFX><SECLISTMSGSRSV1><SECLIST><STOCKINFO><SECINFO>"
        "<SECID><UNIQUEID>922908769</SECID><SECNAME>Vanguard Total Stock ETF</SECNAME><TICKER>VTI</TICKER>"
        "</SECINFO></STOCKINFO></SECLIST></SECLISTMSGSRSV1>"
        "<INVSTMTMSGSRSV1><INVSTMTTRNRS><INVSTMTRS><DTASOF>20261130<CURDEF>USD"
        "<INVACCTFROM><ACCTID>VG-778899</INVACCTFROM>"
        "<INVPOSLIST><POSSTOCK><INVPOS><SECID><UNIQUEID>922908769</SECID>"
        "<UNITS>100<MKTVAL>28500.00</INVPOS></POSSTOCK></INVPOSLIST>"
        "<INVBAL><AVAILCASH>1500.00</INVBAL>"
        "</INVSTMTRS></INVSTMTTRNRS></INVSTMTMSGSRSV1></OFX>\n",
        encoding="utf-8",
    )

    # Also place a dummy PDF in inbox/ to confirm ingest reports it cleanly without crashing
    (data_dir / "inbox" / "wise_2026-11.pdf").write_bytes(b"%PDF-1.4 dummy pdf")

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

    # Duplicate SHA-256 re-ingest must fail cleanly
    archived_csv = data_dir / "archive" / "2026-11" / "chase_checking_2026-11.csv"
    assert archived_csv.exists()
    assert run_cli(["ingest", str(archived_csv)]) == 1
    assert run_cli(["validate"]) == 0


def test_reconciliation_diagnostics_and_ai_reconcile_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Mismatch triggers diagnostics, blocks default commit, and AI reconcile job verifies patches deterministically."""
    data_dir = _setup_household_clean_fx(tmp_path, monkeypatch)

    # Statement has a $15.00 missing bank fee: opening 1000 - 100 = 900, closing = 885 -> delta = -15.00
    bad_csv = data_dir / "inbox" / "chase_checking_2026-11.csv"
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
    csv_file = data_dir / "inbox" / "chase_checking_2026-11.csv"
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

    # Export categorize job as zip
    cat_zip = data_dir / "ai_jobs" / "outbox" / "cat1.zip"
    assert run_cli(["export-ai", "categorize", "--format", "zip", "--output", str(cat_zip)]) == 0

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
    assert run_cli(["export-ai", "categorize", "--format", "zip", "--output", str(cat_zip_2)]) == 0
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

    # Seed 4 months of checking history (Aug-Nov) so Nov has 3 prior months for Median +/- MAD
    months_data = [
        ("2026-08", "100000.00", "103800.00", "5000.00", "-1200.00", None),
        ("2026-09", "103800.00", "107550.00", "5000.00", "-1250.00", None),
        ("2026-10", "107550.00", "111350.00", "5000.00", "-1200.00", None),
        # Nov has an anomalous $2,400 grocery spike + $50,000 one-off home down payment wire
        ("2026-11", "111350.00", "63950.00", "5000.00", "-2400.00", "-50000.00"),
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

    for m_key, ob, cb, pay, groc, wire in months_data:
        rows = [
            "Date,Description,Amount,Opening,Closing",
            f"{m_key}-01,ACME PAYROLL,{pay},{ob},{cb}",
            f"{m_key}-10,WHOLE FOODS,{groc},{ob},{cb}",
        ]
        if wire is not None:
            rows.append(f"{m_key}-15,ESCROW WIRE HOME DOWN PAYMENT,{wire},{ob},{cb}")
        p = data_dir / "inbox" / f"chase_checking_{m_key}.csv"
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

    # Export CSV backup
    csv_out = tmp_path / "csv_backup"
    assert run_cli(["export-csv", str(csv_out)]) == 0
    assert (csv_out / "transactions.csv").exists()
    assert (csv_out / "statements.csv").exists()
    assert run_cli(["validate"]) == 0
