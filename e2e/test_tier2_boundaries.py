"""Tier 2 E2E Suite — Boundary conditions, error handling, accessibility, and responsive layouts.

All tests are strictly opaque-box: interacting only through visible DOM, ARIA roles/labels,
keyboard events, and live HTTP responses.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import expect

from helpers import (
    CURRENCY_SYMBOL_MAP,
    TAB_TITLES,
    close_modal,
    currency_symbol,
    extract_currency_symbol,
    get_horizontal_overflow,
    get_kpi_card,
    get_kpi_text,
    get_kpi_value,
    get_toggle_control,
    get_toggle_label,
    ingest_sample_statement,
    navigate_to,
    parse_compiled_prompt_json,
    parse_money,
    parse_percent,
    select_member_filter,
    switch_base_currency,
    update_fx_rate,
    wait_for_modal,
    wait_for_toast,
)

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from helpers import CurrencyCode

pytestmark = pytest.mark.tier2


def test_t2_01_invalid_zero_negative_fx_rejection(app_page: Page) -> None:
    """Zero, negative, and blank FX inputs must be rejected without corrupting balances or badges."""
    baseline_nw = get_kpi_value(app_page, "Household Net Worth")
    assert baseline_nw == pytest.approx(720_166, abs=5)

    navigate_to(app_page, "settings")
    fx_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Household Reporting Currency")
    )
    eur_row = fx_card.locator("tbody tr", has_text="1 EUR → USD")
    expect(eur_row).to_contain_text(re.compile(r"auto", re.I))

    for bad_value in ("0", "-1.5", ""):
        eur_row.get_by_role("spinbutton").fill(bad_value)
        eur_row.get_by_role("button", name="Update").click()
        toast = app_page.get_by_role("status")
        if toast.is_visible():
            assert "Updated FX rate" not in toast.inner_text()
        expect(eur_row).to_contain_text(re.compile(r"auto", re.I))
        assert "manual" not in eur_row.inner_text().lower()

    navigate_to(app_page, "overview")
    main_text = app_page.locator("main").inner_text()
    assert "NaN" not in main_text
    assert "Infinity" not in main_text
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(baseline_nw, abs=2)


def test_t2_02_empty_states_queue_and_overview(app_page: Page) -> None:
    """Resolving all 5 queue items triggers clean empty states on Queue and Overview and hides badge."""
    navigate_to(app_page, "queue")

    # Initially Resolved tab is empty
    app_page.get_by_role("button", name="Resolved (0)").click()
    expect(app_page.get_by_role("heading", name="No resolved items yet")).to_be_visible()

    app_page.get_by_role("button", name="Pending Review (5)").click()

    # Resolve all 5 pending cards using representative primary actions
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
    foreign_card.get_by_role("button", name="Looks Expected").click()
    expect(foreign_card).to_have_count(0)

    expect(app_page.get_by_role("button", name="Pending Review (0)")).to_be_visible()
    expect(app_page.get_by_role("heading", name="Review queue is clear")).to_be_visible()
    expect(app_page.locator("#nav-queue .nav-badge")).to_have_count(0)

    app_page.get_by_role("button", name="Resolved (5)").click()
    expect(app_page.locator(".queue-card")).to_have_count(5)

    navigate_to(app_page, "overview")
    expect(app_page.locator("main")).to_contain_text("All caught up for Nov 2026")
    expect(get_kpi_card(app_page, "Needs Attention")).to_contain_text("0 items")


def test_t2_02b_memory_rules_pause_delete_and_empty_submit(app_page: Page) -> None:
    """Whitespace rule submit is ignored; pausing/deleting all rules leaves valid empty prompt JSON."""
    navigate_to(app_page, "memory")
    rows = app_page.locator("table.data-table tbody tr")
    expect(rows).to_have_count(8)

    # Whitespace-only pattern submit must be a no-op
    app_page.get_by_label("Merchant or Pattern").fill("    ")
    app_page.get_by_role("button", name="Add Rule").click()
    expect(rows).to_have_count(8)

    # Expand Compiled Prompt JSON
    app_page.get_by_role("button", name="Inspect Compiled Prompt JSON").click()
    pre = app_page.locator("pre")
    expect(pre).to_be_visible()

    # Pause Trader Joe's and confirm exclusion from active_rules
    tj_row = app_page.locator("table.data-table tbody tr", has_text="Trader Joe's")
    tj_row.get_by_role("button", name="Active").click()
    expect(tj_row.get_by_role("button", name="Paused")).to_be_visible()
    paused_json = parse_compiled_prompt_json(pre.inner_text())
    assert len(paused_json["active_rules"]) == 7
    assert not any("Trader Joe's" in json.dumps(r) for r in paused_json["active_rules"])

    # Delete all rules one by one (bounded loop) and confirm graceful empty state
    for _ in range(25):
        current_count = rows.count()
        if current_count == 0:
            break
        rows.first.get_by_role("button", name=re.compile(r"^Delete rule")).click()
        expect(rows).to_have_count(current_count - 1)
    expect(rows).to_have_count(0)

    empty_json = parse_compiled_prompt_json(pre.inner_text())
    assert empty_json["active_rules"] == []


def test_t2_03_maya_member_boundary(app_page: Page) -> None:
    """Dependent member Maya has $0 Net Worth, 0 accounts/holdings, $0 inflows, 0% SR, and 1 category."""
    navigate_to(app_page, "net-worth")
    select_member_filter(app_page, "Maya")

    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(0.0, abs=0.01)
    assert get_kpi_value(app_page, "Liquid Cash") == pytest.approx(0.0, abs=0.01)
    assert get_kpi_value(app_page, "Invested Portfolio") == pytest.approx(0.0, abs=0.01)

    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(holdings_card.locator("tbody tr")).to_have_count(0)
    expect(accounts_card.locator("tbody tr")).to_have_count(0)
    assert "NaN" not in app_page.locator("main").inner_text()

    navigate_to(app_page, "cash-flow")
    select_member_filter(app_page, "Maya")
    assert get_kpi_value(app_page, re.compile(r"Inflows")) == pytest.approx(0.0, abs=0.01)
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(1_945.0, abs=2.0)
    assert get_kpi_value(app_page, "Savings & Investments") == pytest.approx(0.0, abs=0.01)

    sr_text = get_kpi_text(app_page, "Effective Savings Rate")
    assert "NaN" not in sr_text
    assert "Infinity" not in sr_text
    assert parse_percent(sr_text) == pytest.approx(0.0, abs=0.1)

    cards = app_page.locator(".category-grid button.behavior-card")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Family & Childcare")


def test_t2_04_all_currencies_and_bidirectional_fx(app_page: Page) -> None:
    """All 4 currencies render accurate symbols/totals, bidirectional FX updates EUR base, and modal syncs currency."""
    expected_totals: dict[CurrencyCode, int] = {
        "USD": 720_166,
        "EUR": 660_681,
        "GBP": 567_059,
        "CAD": 1_000_239,
    }

    for currency, expected_nw in expected_totals.items():
        switch_base_currency(app_page, currency)
        navigate_to(app_page, "overview")
        val_text = get_kpi_text(app_page, "Household Net Worth")
        assert extract_currency_symbol(val_text) == currency_symbol(currency)
        assert CURRENCY_SYMBOL_MAP[currency] == currency_symbol(currency)
        assert parse_money(val_text) == pytest.approx(expected_nw, rel=0.01)

        # Native Wise EUR balance must never mutate when switching base currency
        navigate_to(app_page, "net-worth")
        accounts_card = app_page.locator(".card").filter(
            has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
        )
        expect(accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")).to_contain_text("€12,400")

    # Switch to EUR base, then edit 1 EUR -> USD from 1.09 to 1.25 (must sync inverse USD -> EUR!)
    switch_base_currency(app_page, "EUR")
    navigate_to(app_page, "overview")
    nw_eur_before = get_kpi_value(app_page, "Household Net Worth")
    assert nw_eur_before == pytest.approx(660_681, rel=0.01)

    # Feature #4: Calm AI Monthly Digest bullet 3 must reflect active EUR baseCurrency (no hardcoded USD "$2,399")
    digest_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Summary$"))
    )
    expect(digest_card).to_be_visible()
    bullet3_text = digest_card.locator("li").nth(2).inner_text()
    assert "$2,399" not in bullet3_text
    assert "$" not in bullet3_text
    if any(sym in bullet3_text for sym in CURRENCY_SYMBOL_MAP.values()):
        assert extract_currency_symbol(bullet3_text) == "€"

    update_fx_rate(app_page, "1 EUR → USD", "1.25", expect_success=True)
    navigate_to(app_page, "overview")
    nw_eur_after = get_kpi_value(app_page, "Household Net Worth")
    assert nw_eur_after == pytest.approx(577_720, rel=0.015)
    assert nw_eur_after < nw_eur_before * 0.92

    # Open AddLifeEventModal while base currency is EUR and verify default currency synced to EUR
    app_page.locator("#btn-add-life-event").click()
    dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    expect(dialog.get_by_label("Currency")).to_have_value("EUR")
    close_modal(dialog)


def test_t2_05_historical_life_event_without_and_with_asset(app_page: Page) -> None:
    """Historical life event without asset leaves NW intact; with asset stamps eventDate monthKey (2026-08)."""
    # (A) Historical life event WITHOUT asset or loan
    app_page.locator("#btn-add-life-event").click()
    dialog_a = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog_a.get_by_label("Event Title").fill("Family Reunion Gift")
    dialog_a.get_by_label("Event Type").select_option("other")
    dialog_a.get_by_label("Date").fill("2026-08-10")
    dialog_a.get_by_label("Asset Created (Optional)").fill("")
    dialog_a.get_by_label("Initial Valuation").fill("")
    dialog_a.get_by_label("Linked Loan / Liability (Optional)").fill("")
    dialog_a.get_by_label("Loan Balance").fill("")
    dialog_a.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog_a).to_be_hidden()
    wait_for_toast(app_page, "Family Reunion Gift")

    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(720_166, abs=5)
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr")).to_have_count(9)

    navigate_to(app_page, "memory")
    expect(app_page.locator("main")).to_contain_text("Family Reunion Gift")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(9)

    # (B) Historical life event WITH $50,000 asset stamped on 2026-08-10 (no loan)
    app_page.locator("#btn-add-life-event").click()
    dialog_b = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog_b.get_by_label("Event Title").fill("Summer Cabin Purchase")
    dialog_b.get_by_label("Event Type").select_option("home_purchase")
    dialog_b.get_by_label("Date").fill("2026-08-10")
    dialog_b.get_by_label("Asset Created (Optional)").fill("Lake Cabin")
    dialog_b.get_by_label("Initial Valuation").fill("50000")
    dialog_b.get_by_label("Linked Loan / Liability (Optional)").fill("")
    dialog_b.get_by_label("Loan Balance").fill("")
    dialog_b.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog_b).to_be_hidden()
    wait_for_toast(app_page, "Summer Cabin Purchase")

    # Verify Jul 2026 unaffected, Aug 2026 +$50k, and Nov 2026 +$50k
    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(770_166, abs=10)

    traj_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Net Worth Trajectory")
    )
    svg = traj_card.get_by_role("img", name="Net worth trend over time")

    svg.locator("g", has_text="Jul").hover()
    jul_nw = parse_money(traj_card.locator("strong", has_text="Jul 2026").locator("..").inner_text())
    assert jul_nw == pytest.approx(630_509, abs=15)

    svg.locator("g", has_text="Aug").hover()
    aug_nw = parse_money(traj_card.locator("strong", has_text="Aug 2026").locator("..").inner_text())
    assert aug_nw == pytest.approx(702_025, abs=15)


def test_t2_06_upload_modal_close_mid_simulation(app_page: Page) -> None:
    """Closing UploadStatementModal mid-simulation cancels timers and causes zero state mutation."""
    baseline_nw = get_kpi_value(app_page, "Household Net Worth")
    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("5")

    app_page.locator("#btn-upload-statement").click()
    dialog = wait_for_modal(app_page, "Ingest Periodic Statement")
    dialog.get_by_role("button", name=re.compile("Chase Sapphire Reserve")).click()
    dialog.get_by_role("button", name="Run Simulated Ingest").click()

    expect(dialog).to_contain_text("Processing")
    app_page.wait_for_timeout(350)
    close_modal(dialog)

    # Wait past the full ~1.82s simulated pipeline duration to verify timers were cancelled
    app_page.wait_for_timeout(2_500)

    toast = app_page.get_by_role("status")
    if toast.is_visible():
        assert "Ingested" not in toast.inner_text()

    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("5")
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(baseline_nw, abs=2)

    navigate_to(app_page, "settings")
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    expect(log_card.locator("tbody tr")).to_have_count(4)


def test_t2_07_duplicate_statement_upload_idempotency(app_page: Page) -> None:
    """Re-uploading the same Vanguard statement is idempotent and preserves holdings reconciliation."""
    ingest_sample_statement(app_page, "Vanguard Taxable Brokerage", click_review=False)

    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("6")
    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(723_531, abs=5)
    assert get_kpi_value(app_page, "Invested Portfolio") == pytest.approx(458_615, abs=5)

    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card.locator("tbody tr", has_text="VTI")).to_contain_text("920")
    expect(holdings_card.locator("tbody tr", has_text="VMFXX")).to_contain_text("9,905")

    # Attempt duplicate upload of the exact same Vanguard statement
    app_page.locator("#btn-upload-statement").click()
    dialog = wait_for_modal(app_page, "Ingest Periodic Statement")
    dialog.get_by_role("button", name=re.compile("Vanguard Taxable Brokerage")).click()
    dialog.get_by_role("button", name="Run Simulated Ingest").click()

    dup_status = dialog.get_by_role("status")
    expect(dup_status).to_be_visible(timeout=15_000)
    expect(dup_status).to_contain_text("Already Ingested — Duplicate Skipped")
    expect(dialog).to_contain_text("Already Ingested · Skipped")
    expect(dialog.get_by_role("button", name="Review New Confirmation")).to_have_count(0)
    expect(dialog).not_to_contain_text("Verified & Committed")

    dialog.get_by_role("button", name="Close", exact=True).click()
    expect(dialog).to_be_hidden()

    # Confirm zero double-counting of shares, balances, confirmations, or statement rows
    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("6")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(723_531, abs=5)
    assert get_kpi_value(app_page, "Invested Portfolio") == pytest.approx(458_615, abs=5)
    expect(holdings_card).to_contain_text("Holdings Reconciled")
    expect(holdings_card.locator("tbody tr", has_text="VTI")).to_contain_text("920")
    expect(holdings_card.locator("tbody tr", has_text="VMFXX")).to_contain_text("9,905")

    navigate_to(app_page, "settings")
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    expect(log_card.locator("tbody tr")).to_have_count(5)


def test_t2_08_llm_provider_switch_ollama_baseurl(app_page: Page) -> None:
    """Switching a stage provider to Ollama mounts Local Base URL and auto-selects an Ollama model."""
    navigate_to(app_page, "settings")
    stage1 = app_page.locator(".grid-3 > div", has_text="1. PDF Statement Extraction")

    expect(stage1.get_by_label("Local Base URL")).to_have_count(0)

    stage1.get_by_label("Provider").select_option("ollama")
    expect(stage1.get_by_label("Model")).to_have_value("qwen2.5:14b")
    base_url_input = stage1.get_by_label("Local Base URL")
    expect(base_url_input).to_be_visible()
    expect(base_url_input).to_have_value("http://localhost:11434/v1")

    base_url_input.fill("http://127.0.0.1:1234/v1")
    app_page.get_by_role("button", name="Save Routing").click()
    wait_for_toast(app_page, "Saved LLM")
    expect(base_url_input).to_have_value("http://127.0.0.1:1234/v1")

    stage1.get_by_label("Provider").select_option("anthropic")
    expect(stage1.get_by_label("Model")).to_have_value("claude-sonnet-4-5")
    expect(stage1.get_by_label("Local Base URL")).to_have_count(0)


def test_t2_09_toggle_accessibility_keyboard_and_label(app_page: Page) -> None:
    """Both Show native currency (default ON) and Include One-Off Events support label click & Space key."""
    # 1. Net Worth: Show native currency (defaults ON)
    navigate_to(app_page, "net-worth")
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    native_header = accounts_card.get_by_role("columnheader", name="Native Balance")
    wise_row = accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")

    expect(native_header).to_have_count(1)
    expect(wise_row).to_contain_text("€12,400")

    # Click visible label text -> toggles OFF
    get_toggle_label(app_page, "Show native currency").click()
    expect(native_header).to_have_count(0)

    # Focus accessible switch/checkbox control and press Space -> toggles ON
    native_ctrl = get_toggle_control(app_page, "Show native currency")
    native_ctrl.focus()
    app_page.keyboard.press("Space")
    expect(native_header).to_have_count(1)
    expect(wise_row).to_contain_text("€12,400")

    # 2. Cash Flow (Jun 2026): Include One-Off Events (defaults OFF)
    navigate_to(app_page, "cash-flow")
    app_page.get_by_label("Select month").select_option("2026-06")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_309, abs=5)

    # Click visible label text -> toggles ON (+$130,000)
    get_toggle_label(app_page, "Include One-Off Events").click()
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(138_309, abs=10)

    # Focus accessible switch/checkbox control and press Space -> toggles OFF
    oneoff_ctrl = get_toggle_control(app_page, "Include One-Off Events")
    oneoff_ctrl.focus()
    app_page.keyboard.press("Space")
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_309, abs=5)


def test_t2_10_responsive_viewports(app_page: Page) -> None:
    """App adapts cleanly across desktop (1440x900), tablet (900x800), and mobile (390x844)."""
    sidebar = app_page.get_by_role("complementary", name="Primary navigation")
    mobile_nav = app_page.get_by_label("Navigate pages")

    # Desktop 1440x900
    app_page.set_viewport_size({"width": 1440, "height": 900})
    expect(sidebar).to_be_visible()
    expect(mobile_nav).to_be_hidden()

    # Tablet 900x800
    app_page.set_viewport_size({"width": 900, "height": 800})
    expect(sidebar).to_be_visible()
    expect(mobile_nav).to_be_hidden()
    navigate_to(app_page, "net-worth")
    tablet_overflow = get_horizontal_overflow(app_page)
    assert tablet_overflow <= 24, f"Unexpected horizontal overflow at 900x800: {tablet_overflow}px"

    # Mobile 390x844
    app_page.set_viewport_size({"width": 390, "height": 844})
    expect(sidebar).to_be_hidden()
    expect(mobile_nav).to_be_visible()

    mobile_nav.select_option("cash-flow")
    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["cash-flow"])

    mobile_nav.select_option("overview")
    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["overview"])

    mobile_overflow = get_horizontal_overflow(app_page)
    assert mobile_overflow <= 24, f"Unexpected horizontal overflow at 390x844: {mobile_overflow}px"
