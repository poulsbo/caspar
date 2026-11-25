"""Tier 4 E2E Suite — Realistic multi-step household end-to-end workloads.

Exercises full user journeys across multiple screens, modals, drawers, currency/FX switches,
AI model migrations, and README-driven onboarding against live servers.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, assert_type

import pytest
from playwright.sync_api import expect

from helpers import (
    README_PATH,
    TAB_TITLES,
    assert_browser_health,
    attach_health_listeners,
    close_drawer,
    close_modal,
    extract_currency_symbol,
    find_evidence_card,
    get_kpi_card,
    get_kpi_text,
    get_kpi_value,
    ingest_sample_statement,
    navigate_to,
    parse_compiled_prompt_json,
    parse_money,
    select_member_filter,
    set_native_currency_toggle,
    set_one_off_toggle,
    switch_base_currency,
    update_fx_rate,
    wait_for_drawer,
    wait_for_modal,
    wait_for_toast,
)

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page

    from helpers import DevServerFactory, MemberFilterLabel

pytestmark = pytest.mark.tier4


def test_t4_01_five_minute_monthly_review_ritual(app_page: Page) -> None:
    """Workload 1: Complete monthly review ritual — Overview -> Upload -> Queue -> Memory -> Caught Up."""
    # Step 1: Review Overview KPIs & Calm AI Digest
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(720_166, abs=5)
    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("5")

    # Step 2: Ingest Chase Sapphire Reserve supplemental PDF (3 new charges, $512.00)
    ingest_sample_statement(app_page, "Chase Sapphire Reserve", click_review=True)
    expect(app_page.get_by_role("button", name="Pending Review (6)")).to_be_visible()

    # Step 3: Resolve all 6 confirmations in the Queue (asserting card detachment & decremented count)
    peloton_card = app_page.locator(".queue-card", has_text="Peloton Membership")
    peloton_card.get_by_role("button", name="Confirm & Save to Memory").click()
    expect(peloton_card).to_have_count(0)
    expect(app_page.get_by_role("button", name="Pending Review (5)")).to_be_visible()

    equinox_card = app_page.locator(".queue-card", has_text="New recurring subscription detected")
    equinox_card.get_by_role("button", name="Confirm & Save to Memory").click()
    expect(equinox_card).to_have_count(0)
    expect(app_page.get_by_role("button", name="Pending Review (4)")).to_be_visible()

    costco_card = app_page.locator(".queue-card", has_text="Confirm aggregate Costco cluster")
    costco_card.get_by_role("button", name="Confirm & Save to Memory").click()
    expect(costco_card).to_have_count(0)
    expect(app_page.get_by_role("button", name="Pending Review (3)")).to_be_visible()

    apple_card = app_page.locator(".queue-card", has_text="Large Shopping outlier")
    apple_card.get_by_role("button", name="Mark as One-Off (Exclude from Baseline)").click()
    expect(apple_card).to_have_count(0)
    expect(app_page.get_by_role("button", name="Pending Review (2)")).to_be_visible()

    util_card = app_page.locator(".queue-card", has_text="Utilities & Bills +44% above typical range")
    util_card.get_by_role("button", name="Looks Expected").click()
    expect(util_card).to_have_count(0)
    expect(app_page.get_by_role("button", name="Pending Review (1)")).to_be_visible()

    foreign_card = app_page.locator(".queue-card", has_text="Possible duplicate & unfamiliar foreign charge")
    foreign_card.get_by_role("button", name="Flag to Investigate / Dispute").click()
    expect(foreign_card).to_have_count(0)

    expect(app_page.get_by_role("button", name="Pending Review (0)")).to_be_visible()
    expect(app_page.get_by_role("heading", name="Review queue is clear")).to_be_visible()
    expect(app_page.locator("#nav-queue .nav-badge")).to_have_count(0)

    # Step 4: Verify Household Memory absorbed all 5 learned rules (8 -> 13) & Compiled Prompt JSON
    navigate_to(app_page, "memory")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(13)
    app_page.get_by_role("button", name="Inspect Compiled Prompt JSON").click()
    payload = parse_compiled_prompt_json(app_page.locator("pre").inner_text())
    assert len(payload["active_rules"]) == 13
    rules_blob = json.dumps(payload["active_rules"])
    for keyword in ("Peloton", "Equinox", "Costco"):
        assert keyword in rules_blob

    # Step 5: Return to Overview — Net Worth reflects -$512 Sapphire charges & all caught up
    navigate_to(app_page, "overview")
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(719_654, abs=10)
    expect(get_kpi_card(app_page, "Needs Attention")).to_contain_text("0 items")
    expect(app_page.locator("main")).to_contain_text("All caught up for Nov 2026")

    digest_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Summary$"))
    )
    bullet3_text = digest_card.locator("li").nth(2).inner_text()
    assert "$2,399" not in bullet3_text


def test_t4_02_multi_currency_european_trip_and_fx_edit(app_page: Page) -> None:
    """Workload 2: Wise EUR CSV ingest -> Queue confirmation -> EUR base switch -> FX edit."""
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(720_166, abs=5)

    # Ingest Wise EUR CSV (-€420 Lisbon Travel Deposit, +€800 EU Advisory Income -> +€380 net)
    ingest_sample_statement(app_page, "Wise Euro Reserve", click_review=True)

    # Confirm the new EUR travel deposit card in Queue
    eur_card = app_page.locator(".queue-card", has_text="Confirm EUR travel deposit")
    expect(eur_card).to_be_visible()
    eur_card.get_by_role("button", name="Confirm & Save to Memory").click()
    expect(eur_card).to_have_count(0)

    # Verify USD Net Worth updated by +$414.20 (~$720,580)
    navigate_to(app_page, "overview")
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(720_580, abs=10)

    # Verify Settings provenance log recorded deterministic CSV parser
    navigate_to(app_page, "settings")
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    expect(log_card.locator("tbody tr").first).to_contain_text("Wise_EUR_2026-11_Update.csv")
    expect(log_card.locator("tbody tr").first).to_contain_text("csv-parser")

    # Switch base currency to EUR and check Overview + Wise native €12,780
    switch_base_currency(app_page, "EUR")
    navigate_to(app_page, "overview")
    nw_eur_text = get_kpi_text(app_page, "Household Net Worth")
    assert extract_currency_symbol(nw_eur_text) == "€"
    nw_eur_before = parse_money(nw_eur_text)
    assert nw_eur_before == pytest.approx(661_061, rel=0.015)

    navigate_to(app_page, "net-worth")
    set_native_currency_toggle(app_page, True)
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")).to_contain_text("€12,780")

    # Edit 1 EUR -> USD from 1.09 to 1.20 -> EUR Net Worth drops while Wise native €12,780 stays intact
    update_fx_rate(app_page, "1 EUR → USD", "1.20", expect_success=True)
    navigate_to(app_page, "overview")
    nw_eur_after = get_kpi_value(app_page, "Household Net Worth")
    assert nw_eur_after == pytest.approx(601_655, rel=0.005)
    assert nw_eur_after < nw_eur_before * 0.93

    navigate_to(app_page, "net-worth")
    expect(accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")).to_contain_text("€12,780")


def test_t4_03_major_oneoff_life_event_and_baseline_isolation(app_page: Page) -> None:
    """Workload 3: Audit June Home Purchase baseline isolation, then record Rivian R1S EV + loan."""
    # Step 1: Inspect June 2026 Home Purchase with and without Include One-Off Events
    navigate_to(app_page, "cash-flow")
    app_page.get_by_label("Select month").select_option("2026-06")
    expect(app_page.locator("header")).to_contain_text("As of Jun 2026")

    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_309, abs=5)
    set_one_off_toggle(app_page, True)
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(138_309, abs=10)
    set_one_off_toggle(app_page, False)
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_309, abs=5)

    # Step 2: Return to Nov 2026 and capture clean operating baseline
    app_page.get_by_label("Select month").select_option("2026-11")
    baseline_op_nov = get_kpi_value(app_page, "Operating Spending")
    assert baseline_op_nov == pytest.approx(11_337.35, abs=5)

    # Step 3: Record Rivian R1S EV purchase + loan ($72,000 asset, $45,000 loan -> +$27,000 Net Worth)
    app_page.locator("#btn-add-life-event").click()
    dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    expect(dialog.get_by_label("Event Title")).to_have_value("Purchase of Family EV (Rivian R1S)")
    expect(dialog.get_by_label("Initial Valuation")).to_have_value("72000")
    expect(dialog.get_by_label("Loan Balance")).to_have_value("45000")
    dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog).to_be_hidden()
    wait_for_toast(app_page, "Rivian R1S")

    # Step 4: Verify Net Worth (+$27,000) & Balance Sheet reflect the new asset and auto loan
    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(747_166, abs=5)
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr")).to_have_count(11)
    ev_row = accounts_card.locator("tbody tr", has_text="2026 Rivian R1S")
    loan_row = accounts_card.locator("tbody tr", has_text="Auto Loan (4.9%)")
    expect(ev_row).to_be_visible()
    expect(loan_row).to_be_visible()
    assert parse_money(ev_row.locator("td").last.inner_text()) == pytest.approx(72_000, abs=5)
    assert parse_money(loan_row.locator("td").last.inner_text()) == pytest.approx(-45_000, abs=5)

    # Step 5: Verify Household Memory recorded both the Life Event and a general_fact rule
    navigate_to(app_page, "memory")
    expect(app_page.locator("main")).to_contain_text("Purchase of Family EV (Rivian R1S)")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(9)

    # Step 6: Confirm Nov 2026 operating spending baseline remains untouched
    navigate_to(app_page, "cash-flow")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(baseline_op_nov, abs=2)


def test_t4_04_ai_provider_model_migration_with_override_preservation(app_page: Page) -> None:
    """Workload 4: Manual override + Ollama/Gemini LLM migration + safe Nov batch re-run."""
    # Step 1: Add custom Household Memory rule & apply a manual override in Evidence Drawer
    navigate_to(app_page, "memory")
    app_page.get_by_label("Merchant or Pattern").fill("Osteria Morini")
    app_page.get_by_label("Category").select_option(label="Travel")
    app_page.get_by_label("Member Attribution").select_option(label="Jordan")
    app_page.get_by_role("button", name="Add Rule").click()
    wait_for_toast(app_page, "Osteria Morini")

    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Dining").click()
    d_drawer = wait_for_drawer(app_page, "Dining")
    find_evidence_card(d_drawer, "Sweetgreen").get_by_role("button", name="Override").click()
    d_drawer.get_by_label("Category").select_option(label="Groceries")
    d_drawer.get_by_label("Attribution").select_option("ALL")
    d_drawer.get_by_role("button", name="Override This Item Only").click()
    wait_for_toast(app_page, "Household Memory unchanged")
    close_drawer(app_page)

    # Step 2: Migrate LLM routing to Ollama (qwen2.5:14b) + Gemini (gemini-2.5-pro) + Claude Sonnet
    navigate_to(app_page, "settings")
    stage1 = app_page.locator(".grid-3 > div", has_text="1. PDF Statement Extraction")
    stage1.get_by_label("Provider").select_option("ollama")
    stage1.get_by_label("Model").select_option("qwen2.5:14b")
    expect(stage1.get_by_label("Local Base URL")).to_have_value("http://localhost:11434/v1")

    stage2 = app_page.locator(".grid-3 > div", has_text="2. Categorization & Attribution")
    stage2.get_by_label("Provider").select_option("gemini")
    stage2.get_by_label("Model").select_option("gemini-2.5-pro")

    stage3 = app_page.locator(".grid-3 > div", has_text="3. Semantic Anomaly & Digest")
    stage3.get_by_label("Provider").select_option("anthropic")
    stage3.get_by_label("Model").select_option("claude-sonnet-4-5")

    app_page.get_by_role("button", name="Save Routing").click()
    wait_for_toast(app_page, "Saved LLM")
    expect(app_page.get_by_role("complementary", name="Primary navigation")).to_contain_text("gemini-2.5-pro")

    # Step 3: Re-run Nov batch — must report 20 AI-classified txns (> 0 and < 21)
    app_page.get_by_role("button", name="Re-Run Nov Batch with Current Model").click()
    toast_text = wait_for_toast(app_page, "gemini-2.5-pro")
    match = re.search(r"Re-ran\s+(\d+)\s+AI-classified", toast_text)
    assert match is not None, f"Unexpected re-run toast: {toast_text!r}"
    rerun_count = int(match.group(1))
    assert 0 < rerun_count < 21
    assert rerun_count == 20

    # Step 4: Confirm manual override preserved, AI items updated to gemini-2.5-pro, rules intact
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Groceries").click()
    g_drawer = wait_for_drawer(app_page, "Groceries")

    sweetgreen_card = find_evidence_card(g_drawer, "Sweetgreen")
    expect(sweetgreen_card).to_contain_text("Manual Override")
    expect(sweetgreen_card).to_contain_text("Shared")

    wf_card = find_evidence_card(g_drawer, "Whole Foods Market")
    expect(wf_card).to_contain_text("gemini-2.5-pro")

    tj_card = find_evidence_card(g_drawer, "Trader Joe's")
    expect(tj_card).to_contain_text("deterministic-rule")
    close_drawer(app_page)

    # Step 5: Verify Compiled Prompt JSON preserved custom rules & Overview reflects claude-sonnet-4-5
    navigate_to(app_page, "memory")
    app_page.get_by_role("button", name="Inspect Compiled Prompt JSON").click()
    payload = parse_compiled_prompt_json(app_page.locator("pre").inner_text())
    assert any("Osteria Morini" in json.dumps(r) for r in payload["active_rules"])

    navigate_to(app_page, "overview")
    digest_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Summary$"))
    )
    expect(digest_card).to_contain_text("claude-sonnet-4-5")


def test_t4_05_individual_member_spending_and_ownership_deep_dive(app_page: Page) -> None:
    """Workload 5: Multi-member Net Worth, Holdings, Cash Flow conservation & drawer audit."""
    navigate_to(app_page, "net-worth")
    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )

    nw_by_member: dict[MemberFilterLabel, float] = {}
    all_members: tuple[MemberFilterLabel, ...] = ("Everyone", "Shared", "Alex", "Jordan", "Maya")
    for member in all_members:
        select_member_filter(app_page, member)
        nw_by_member[member] = get_kpi_value(app_page, re.compile(r"^Net Worth"))
        if member == "Alex":
            expect(holdings_card).to_contain_text("MSFT")
            expect(holdings_card).to_contain_text("SPAXX")
            expect(holdings_card.locator("tbody tr")).to_have_count(7)
        elif member == "Jordan":
            assert "MSFT" not in holdings_card.inner_text()
            assert "SPAXX" not in holdings_card.inner_text()
            expect(holdings_card.locator("tbody tr")).to_have_count(5)
        elif member == "Maya":
            assert nw_by_member["Maya"] == pytest.approx(0.0, abs=0.01)
            expect(holdings_card.locator("tbody tr")).to_have_count(0)
            expect(accounts_card.locator("tbody tr")).to_have_count(0)

    assert (nw_by_member["Alex"] + nw_by_member["Jordan"] + nw_by_member["Maya"]) == pytest.approx(
        nw_by_member["Everyone"], abs=3.0
    )

    # Audit Cash Flow conservation & drill into Alex's Dining and Maya's Family & Childcare
    navigate_to(app_page, "cash-flow")
    select_member_filter(app_page, "Everyone")
    inflows_everyone = get_kpi_value(app_page, re.compile(r"Inflows"))
    op_everyone = get_kpi_value(app_page, "Operating Spending")

    inflows_parts = 0.0
    op_parts = 0.0
    part_members: tuple[MemberFilterLabel, ...] = ("Shared", "Alex", "Jordan", "Maya")
    for member in part_members:
        select_member_filter(app_page, member)
        inflows_parts += get_kpi_value(app_page, re.compile(r"Inflows"))
        op_parts += get_kpi_value(app_page, "Operating Spending")

    assert inflows_parts == pytest.approx(inflows_everyone, abs=5.0)
    assert op_parts == pytest.approx(op_everyone, abs=5.0)

    # Drill into Alex's Dining drawer
    select_member_filter(app_page, "Alex")
    app_page.locator("button.behavior-card", has_text="Dining").click()
    alex_drawer = wait_for_drawer(app_page, "Dining")
    expect(alex_drawer).to_contain_text("Sweetgreen")
    expect(alex_drawer).to_contain_text("Blue Bottle Coffee")
    close_drawer(app_page)

    # Drill into Maya's sole spending category (Family & Childcare)
    select_member_filter(app_page, "Maya")
    expect(app_page.locator(".category-grid button.behavior-card")).to_have_count(1)
    app_page.locator("button.behavior-card", has_text="Family & Childcare").click()
    maya_drawer = wait_for_drawer(app_page, "Family & Childcare")
    expect(maya_drawer).to_contain_text("Bright Horizons")
    expect(maya_drawer).to_contain_text("Westside Youth Soccer")
    close_drawer(app_page)


def test_t4_06_end_user_onboarding_from_readme(
    context: BrowserContext,
    dev_server_factory: DevServerFactory,
) -> None:
    """Workload 6: Brand-new user follows root README.md to run dev server and walk the full SPA."""
    assert README_PATH.is_file(), f"Missing root README.md at {README_PATH}"
    readme = README_PATH.read_text(encoding="utf-8")
    assert "frontend" in readme
    assert re.search(r"npm\s+(install|ci)", readme)
    assert "npm run dev" in readme
    assert "npm run build" in readme

    with dev_server_factory(mode="dev") as dev_url:
        assert_type(dev_url, str)
        dev_page = context.new_page()
        dev_page.set_default_timeout(15_000)
        health = attach_health_listeners(dev_page, dev_url)
        try:
            resp = dev_page.goto(dev_url + "/", wait_until="domcontentloaded")
            assert resp is not None
            assert resp.status == 200
            expect(dev_page.get_by_role("heading", level=1)).to_have_text("Overview")

            # Walk all 6 primary screens
            for tab_id, title in TAB_TITLES.items():
                navigate_to(dev_page, tab_id)
                expect(dev_page.get_by_role("heading", level=1)).to_have_text(title)

            # Open and close both global modals
            dev_page.locator("#btn-upload-statement").click()
            upload_modal = wait_for_modal(dev_page, "Ingest Periodic Statement")
            close_modal(upload_modal)

            dev_page.locator("#btn-add-life-event").click()
            event_modal = wait_for_modal(dev_page, "Record One-Off Life Event")
            close_modal(event_modal)

            # Open and close CategoryEvidenceDrawer on Cash Flow
            navigate_to(dev_page, "cash-flow")
            dev_page.locator("button.behavior-card", has_text="Groceries").click()
            wait_for_drawer(dev_page, "Groceries")
            close_drawer(dev_page)
        finally:
            try:
                assert_browser_health(health, label=dev_url)
            finally:
                if not dev_page.is_closed():
                    dev_page.close()
