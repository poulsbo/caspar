"""Tier 3 E2E Suite — Cross-feature pairwise interaction tests for Caspar.

Verifies that state mutations in one feature surface propagate accurately and consistently
across all dependent screens without side-effect corruption.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from helpers import (
    close_drawer,
    find_evidence_card,
    get_kpi_card,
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
    from playwright.sync_api import Page

pytestmark = pytest.mark.tier3


def test_t3_01_member_filter_x_base_currency_x_fx_edit(app_page: Page) -> None:
    """Pairwise: Member Filter (Alex) x Base Currency (EUR) x Bidirectional FX Edit (1.09 -> 1.25)."""
    navigate_to(app_page, "net-worth")
    select_member_filter(app_page, "Alex")
    set_native_currency_toggle(app_page, True)

    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(395_883, abs=5)
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")).to_contain_text("€6,200")

    # Switch base currency to EUR and check Alex's EUR Net Worth
    switch_base_currency(app_page, "EUR")
    navigate_to(app_page, "net-worth")
    nw_alex_eur_before = get_kpi_value(app_page, re.compile(r"^Net Worth"))
    assert nw_alex_eur_before == pytest.approx(363_183, rel=0.015)

    # Edit 1 EUR -> USD from 1.09 to 1.25 (syncs inverse USD -> EUR = 0.80)
    update_fx_rate(app_page, "1 EUR → USD", "1.25", expect_success=True)

    navigate_to(app_page, "net-worth")
    set_native_currency_toggle(app_page, True)
    nw_alex_eur_after = get_kpi_value(app_page, re.compile(r"^Net Worth"))
    assert nw_alex_eur_after == pytest.approx(317_500, rel=0.005)
    assert nw_alex_eur_after < nw_alex_eur_before * 0.90

    # Native currency values remain untouched while USD base-converted value reflects 0.80 rate
    wise_row = accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")
    expect(wise_row).to_contain_text("€6,200")

    alex_401k_row = accounts_card.locator("tbody tr", has_text="Alex's 401(k)")
    expect(alex_401k_row).to_contain_text("$164,200")
    assert parse_money(alex_401k_row.locator("td").last.inner_text()) == pytest.approx(131_360, rel=0.015)


def test_t3_02_queue_confirm_to_memory_to_compiled_prompt_json(app_page: Page) -> None:
    """Pairwise: Queue confirmations propagate into Household Memory table and Compiled Prompt JSON."""
    navigate_to(app_page, "queue")

    app_page.locator(".queue-card", has_text="New recurring subscription detected").get_by_role(
        "button", name="Confirm & Save to Memory"
    ).click()
    wait_for_toast(app_page, "Equinox")

    app_page.locator(".queue-card", has_text="Confirm aggregate Costco cluster").get_by_role(
        "button", name="Confirm & Save to Memory"
    ).click()
    wait_for_toast(app_page, "Costco")

    navigate_to(app_page, "memory")
    expect(app_page.locator("table.data-table tbody tr", has_text="Equinox Fitness")).to_be_visible()
    expect(app_page.locator("table.data-table tbody tr", has_text="Costco Wholesale")).to_be_visible()

    app_page.get_by_role("button", name="Inspect Compiled Prompt JSON").click()
    payload = parse_compiled_prompt_json(app_page.locator("pre").inner_text())
    active_rules = payload["active_rules"]

    equinox_rules = [r for r in active_rules if "Equinox" in json.dumps(r)]
    costco_rules = [r for r in active_rules if "Costco" in json.dumps(r)]
    assert len(equinox_rules) == 1
    assert len(costco_rules) == 1
    assert "recurring" in json.dumps(equinox_rules[0]).lower()
    assert "Jordan" in json.dumps(equinox_rules[0])
    assert "Groceries" in json.dumps(costco_rules[0])


def test_t3_03_evidence_drawer_rule_override_to_memory_and_overview_digest(app_page: Page) -> None:
    """Pairwise: Evidence Drawer rule override updates Cash Flow bands, Memory, and Overview digest."""
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Utilities & Bills").click()
    drawer = wait_for_drawer(app_page, "Utilities & Bills")

    coned_card = find_evidence_card(drawer, "Con Edison")
    coned_card.get_by_role("button", name="Override").click()
    drawer.get_by_label("Category").select_option(label="Housing")
    drawer.get_by_label("Attribution").select_option("ALL")
    drawer.get_by_role("button", name=re.compile(r'Save Rule for All ["\u201c]Con Edison["\u201d]')).click()
    wait_for_toast(app_page, "Con Edison")
    close_drawer(app_page)

    util_card = app_page.locator("button.behavior-card", has_text="Utilities & Bills")
    housing_card = app_page.locator("button.behavior-card", has_text="Housing")
    assert parse_money(util_card.inner_text()) == pytest.approx(94, abs=5)
    expect(util_card).to_contain_text("Below typical")
    assert parse_money(housing_card.inner_text()) == pytest.approx(3_428, abs=5)

    navigate_to(app_page, "memory")
    coned_row = app_page.locator("table.data-table tbody tr", has_text="Con Edison")
    expect(coned_row).to_be_visible()
    expect(coned_row).to_contain_text("Housing")

    navigate_to(app_page, "overview")
    expect(get_kpi_card(app_page, "Needs Attention")).to_contain_text("2 category bands elevated")

    digest_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Summary$"))
    )
    bullet3_text = digest_card.locator("li").nth(2).inner_text()
    assert "utilities" not in bullet3_text.lower()
    assert "+44%" not in bullet3_text


def test_t3_04_evidence_drawer_item_oneoff_to_cash_flow_toggle_and_band(app_page: Page) -> None:
    """Pairwise: Drawer item one-off exception interacts symmetrically with Include One-Off Events."""
    navigate_to(app_page, "cash-flow")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(11_337.35, abs=5)

    app_page.locator("button.behavior-card", has_text="Shopping").click()
    drawer = wait_for_drawer(app_page, "Shopping")
    find_evidence_card(drawer, "Apple Store").get_by_role("button", name="Override").click()
    drawer.get_by_label(re.compile(r"Mark as One-Off exception", re.I)).check()
    drawer.get_by_role("button", name="Override This Item Only").click()
    wait_for_toast(app_page, "Household Memory unchanged")
    close_drawer(app_page)

    shopping_card = app_page.locator("button.behavior-card", has_text="Shopping")
    assert parse_money(shopping_card.inner_text()) == pytest.approx(365, abs=5)
    expect(shopping_card).to_contain_text("In typical band")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_938.35, abs=5)

    # Toggle Include One-Off Events ON -> Apple $2,399 returns to Shopping & Operating Spending
    set_one_off_toggle(app_page, True)
    assert parse_money(shopping_card.inner_text()) == pytest.approx(2_764, abs=5)
    expect(shopping_card).to_contain_text("above band")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(11_337.35, abs=5)

    # Toggle OFF -> cleanly excludes $2,399 again
    set_one_off_toggle(app_page, False)
    assert parse_money(shopping_card.inner_text()) == pytest.approx(365, abs=5)
    expect(shopping_card).to_contain_text("In typical band")
    expect(shopping_card).to_contain_text("$2,399")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_938.35, abs=5)


def test_t3_05_add_life_event_to_net_worth_memory_and_cash_flow(app_page: Page) -> None:
    """Pairwise: Recording a Life Event updates Net Worth & Memory while leaving Cash Flow baseline clean."""
    baseline_nw = get_kpi_value(app_page, "Household Net Worth")
    navigate_to(app_page, "cash-flow")
    baseline_op = get_kpi_value(app_page, "Operating Spending")

    app_page.locator("#btn-add-life-event").click()
    dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog).to_be_hidden()
    wait_for_toast(app_page, "Rivian R1S")

    # Net Worth increases by +$27,000 ($72,000 asset - $45,000 loan)
    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(baseline_nw + 27_000, abs=5)
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card).to_contain_text("2026 Rivian R1S")
    expect(accounts_card).to_contain_text("Auto Loan (4.9%)")

    # Household Memory lists the life event, general_fact rule, and Compiled Prompt JSON entry
    navigate_to(app_page, "memory")
    expect(app_page.locator("main")).to_contain_text("Purchase of Family EV (Rivian R1S)")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(9)
    app_page.get_by_role("button", name="Inspect Compiled Prompt JSON").click()
    payload = parse_compiled_prompt_json(app_page.locator("pre").inner_text())
    assert len(payload["life_events"]) == 2
    assert any("Rivian R1S" in json.dumps(ev) for ev in payload["life_events"])

    # Cash Flow operating spending baseline remains completely unaffected
    navigate_to(app_page, "cash-flow")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(baseline_op, abs=2)


def test_t3_06_statement_upload_to_queue_holdings_and_settings_log(app_page: Page) -> None:
    """Pairwise: Vanguard statement upload propagates to Queue, Holdings Rollup, and Settings Log."""
    ingest_sample_statement(app_page, "Vanguard Taxable Brokerage", click_review=True)

    expect(app_page.get_by_role("button", name="Pending Review (6)")).to_be_visible()
    expect(app_page.locator(".queue-card", has_text="Brokerage dividend recognized ($415 VTI)")).to_be_visible()

    navigate_to(app_page, "net-worth")
    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card).to_contain_text("Holdings Reconciled")
    expect(holdings_card.locator("tbody tr", has_text="VTI")).to_contain_text("920")
    expect(holdings_card.locator("tbody tr", has_text="VMFXX")).to_contain_text("9,905")
    assert get_kpi_value(app_page, "Invested Portfolio") == pytest.approx(458_615, abs=5)

    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    vanguard_row = accounts_card.locator("tbody tr", has_text="Joint Taxable Brokerage")
    assert parse_money(vanguard_row.locator("td").last.inner_text()) == pytest.approx(201_815, abs=5)

    navigate_to(app_page, "settings")
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    expect(log_card.locator("tbody tr")).to_have_count(5)
    expect(log_card.locator("tbody tr").first).to_contain_text("Vanguard_Brokerage_2026-11_End.pdf")


def test_t3_07_llm_model_change_to_safe_batch_rerun_preserving_overrides(app_page: Page) -> None:
    """Pairwise: Batch re-run with new LLM model updates AI rows while preserving manual overrides & rules."""
    # 1. Apply item-level manual override on Whole Foods Market ($278 -> Dining / Alex)
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Groceries").click()
    g_drawer = wait_for_drawer(app_page, "Groceries")

    find_evidence_card(g_drawer, "Whole Foods Market").get_by_role("button", name="Override").click()
    g_drawer.get_by_label("Category").select_option(label="Dining")
    g_drawer.get_by_label("Attribution").select_option(label="Alex")
    g_drawer.get_by_role("button", name="Override This Item Only").click()
    wait_for_toast(app_page, "Household Memory unchanged")
    close_drawer(app_page)

    # 2. Switch Categorization LLM to anthropic / claude-haiku-4-5 and re-run Nov batch
    navigate_to(app_page, "settings")
    stage2 = app_page.locator(".grid-3 > div", has_text="2. Categorization & Attribution")
    stage2.get_by_label("Provider").select_option("anthropic")
    stage2.get_by_label("Model").select_option("claude-haiku-4-5")
    app_page.get_by_role("button", name="Save Routing").click()
    wait_for_toast(app_page, "Saved LLM")

    app_page.get_by_role("button", name="Re-Run Nov Batch with Current Model").click()
    toast_text = wait_for_toast(app_page, "claude-haiku-4-5")
    match = re.search(r"Re-ran\s+(\d+)\s+AI-classified", toast_text)
    assert match is not None, f"Unexpected re-run toast: {toast_text!r}"
    rerun_count = int(match.group(1))
    assert 0 < rerun_count < 21
    assert rerun_count == 20

    # 3. Verify manual override is strictly preserved, AI items updated, deterministic rules untouched
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Dining").click()
    d_drawer = wait_for_drawer(app_page, "Dining")

    wf_card = find_evidence_card(d_drawer, "Whole Foods Market")
    expect(wf_card).to_contain_text("Manual Override")
    expect(wf_card).to_contain_text("Alex")

    osteria_card = find_evidence_card(d_drawer, "Osteria Morini")
    expect(osteria_card).to_contain_text("claude-haiku-4-5")
    close_drawer(app_page)

    app_page.locator("button.behavior-card", has_text="Groceries").click()
    g_drawer2 = wait_for_drawer(app_page, "Groceries")
    expect(find_evidence_card(g_drawer2, "Trader Joe's")).to_contain_text("deterministic-rule")
    close_drawer(app_page)
