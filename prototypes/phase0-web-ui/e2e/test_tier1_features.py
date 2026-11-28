"""Tier 1 E2E Suite — Happy-path verification of all 23 Phase 0 Caspar features.

All tests are strictly opaque-box: they interact solely with the live HTTP app via
Playwright DOM, ARIA roles/labels, and user-visible text.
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
    CompiledPromptPayload,
    assert_browser_health,
    attach_health_listeners,
    close_drawer,
    extract_currency_symbol,
    find_evidence_card,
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
    set_one_off_toggle,
    update_fx_rate,
    wait_for_drawer,
    wait_for_modal,
    wait_for_toast,
)

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page

    from helpers import DevServerFactory, MemberFilterLabel

pytestmark = pytest.mark.tier1


def test_t1_01_app_shell_and_navigation(app_page: Page) -> None:
    """Feature #1: App shell metadata, global actions, queue badge, and all 6 nav tabs."""
    expect(app_page).to_have_title(re.compile(r"Caspar"))

    sidebar = app_page.get_by_role("complementary", name="Primary navigation")
    expect(sidebar).to_be_visible()
    expect(sidebar).to_contain_text("Caspar")
    expect(sidebar).to_contain_text("3 members")
    expect(sidebar).to_contain_text("USD")
    expect(sidebar).to_contain_text("gemini-2.5-flash")

    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("5")
    expect(app_page.locator("header")).to_contain_text("As of Nov 2026")
    expect(app_page.locator("#btn-add-life-event")).to_be_visible()
    expect(app_page.locator("#btn-upload-statement")).to_be_visible()

    for tab_id, expected_title in TAB_TITLES.items():
        navigate_to(app_page, tab_id)
        expect(app_page.get_by_role("heading", level=1)).to_have_text(expected_title)


def test_t1_02_overview_kpis_and_negative_mom_delta(app_page: Page) -> None:
    """Features #2 & #21: Overview KPI summary strip, negative MoM delta, and includeOneOffs alignment."""
    nw_nov = get_kpi_value(app_page, "Household Net Worth")
    assert nw_nov == pytest.approx(720_166, abs=5)

    nw_card = get_kpi_card(app_page, "Household Net Worth")
    nw_delta_el = nw_card.locator(".kpi-delta")
    expect(nw_delta_el).to_be_visible()
    assert parse_money(nw_delta_el.inner_text()) == pytest.approx(22_403, abs=10)
    assert "delta-pos" in (nw_delta_el.get_attribute("class") or "")

    liquid_invested = get_kpi_value(app_page, "Liquid Cash & Invested")
    assert liquid_invested == pytest.approx(533_986, abs=10)

    cf_nov = get_kpi_value(app_page, re.compile(r"Cash Flow"))
    assert cf_nov == pytest.approx(3_435, abs=15)

    attention_card = get_kpi_card(app_page, "Needs Attention")
    expect(attention_card).to_contain_text("5 items")
    expect(attention_card).to_contain_text("3 category bands elevated")

    # Switch to June 2026 (home purchase month: negative MoM NW delta & $130k one-off)
    navigate_to(app_page, "cash-flow")
    app_page.get_by_label("Select month").select_option("2026-06")
    expect(app_page.locator("header")).to_contain_text("As of Jun 2026")

    navigate_to(app_page, "overview")
    nw_jun = get_kpi_value(app_page, "Household Net Worth")
    assert nw_jun == pytest.approx(608_092, abs=10)

    jun_delta_el = get_kpi_card(app_page, "Household Net Worth").locator(".kpi-delta")
    jun_delta_text = jun_delta_el.inner_text()
    assert parse_money(jun_delta_text) == pytest.approx(-833, abs=10)
    jun_delta_cls = jun_delta_el.get_attribute("class") or ""
    assert "delta-neg" in jun_delta_cls
    assert "delta-pos" not in jun_delta_cls
    expect(jun_delta_el.locator("svg")).to_have_count(1)
    expect(jun_delta_el.locator("svg.lucide-arrow-up-right")).to_have_count(0)

    cf_jun_excl = get_kpi_value(app_page, re.compile(r"Cash Flow"))
    assert cf_jun_excl == pytest.approx(6_191, abs=15)

    # Toggle Include One-Off Events ON and verify Overview Cash Flow KPI honors it
    navigate_to(app_page, "cash-flow")
    set_one_off_toggle(app_page, True)
    navigate_to(app_page, "overview")

    cf_jun_incl = get_kpi_value(app_page, re.compile(r"Cash Flow"))
    assert cf_jun_incl == pytest.approx(-123_809, abs=25)
    assert (cf_jun_excl - cf_jun_incl) == pytest.approx(130_000, abs=25)


def test_t1_03_overview_asset_mix_and_trend_chart(app_page: Page) -> None:
    """Feature #3: Asset mix stacked bar, 5-item legend, hover-scrub trend chart, and deep link."""
    mix_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Where Your Money Lives")
    )
    expect(mix_card).to_be_visible()

    bar = mix_card.get_by_label("Asset allocation breakdown")
    expect(bar).to_be_visible()
    segments = bar.locator(":scope > div")
    assert segments.count() == 4
    for idx in range(4):
        box = segments.nth(idx).bounding_box()
        assert box is not None
        assert box["width"] > 0

    for legend_label in ("Cash", "Brokerage", "Retirement", "Real Assets", "Liabilities"):
        expect(mix_card).to_contain_text(legend_label)

    expect(mix_card).to_contain_text("Nov 2026")
    svg = mix_card.get_by_role("img", name="Net worth trend over time")
    expect(svg).to_be_visible()

    svg.locator("g", has_text="May").hover()
    expect(mix_card).to_contain_text("May 2026")
    may_readout = mix_card.locator("strong", has_text="May 2026").locator("..").inner_text()
    assert parse_money(may_readout) == pytest.approx(608_925, abs=10)

    mix_card.get_by_role("button", name="Breakdown & Holdings").click()
    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["net-worth"])


def test_t1_04_overview_calm_ai_monthly_digest(app_page: Page) -> None:
    """Feature #4: Calm AI Monthly Digest provenance badge and dynamic bullet 3 recalculation."""
    digest_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Summary$"))
    )
    expect(digest_card).to_be_visible()
    expect(digest_card).to_contain_text("gpt-4o-mini")
    expect(digest_card.locator("li")).to_have_count(3)

    # Resolve Apple $2,399 one-off confirmation inline on Overview
    panel = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Confirmations & Anomalies")
    )
    apple_card = panel.locator(".queue-list > div", has_text="Large Shopping outlier")
    apple_card.get_by_role("button", name="Mark One-Off").click()
    wait_for_toast(app_page, "One-Off")

    bullet3_text = digest_card.locator("li").nth(2).inner_text()
    assert "$2,399" not in bullet3_text
    assert "waiting for your one-off confirmation" not in bullet3_text.lower()


def test_t1_05_overview_inline_confirmations_panel(app_page: Page) -> None:
    """Feature #5: Overview inline confirmations (top 4 cards, primary action, Inspect jump, View All)."""
    panel = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Confirmations & Anomalies")
    )
    expect(panel).to_be_visible()
    expect(panel.locator(".queue-list > div")).to_have_count(4)
    expect(panel.get_by_role("button", name="View All (5)")).to_be_visible()
    expect(panel).to_contain_text("Learn")
    expect(panel).to_contain_text("Deviation")

    equinox_card = panel.locator(".queue-list > div", has_text="New recurring subscription detected")
    equinox_card.get_by_role("button", name="Confirm & Learn").click()
    wait_for_toast(app_page, "Equinox")

    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("4")
    expect(panel.get_by_role("button", name="View All (4)")).to_be_visible()
    expect(panel).to_contain_text("Suspicious")

    util_card = panel.locator(".queue-list > div", has_text="Utilities & Bills +44% above typical range")
    util_card.get_by_role("button", name="Inspect").click()
    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["queue"])


def test_t1_06_net_worth_ownership_slicing_and_native_toggle(app_page: Page) -> None:
    """Feature #6: Proportional member ownership slicing and default-ON native currency toggle."""
    navigate_to(app_page, "net-worth")

    nw_everyone = get_kpi_value(app_page, re.compile(r"^Net Worth"))
    assert nw_everyone == pytest.approx(720_166, abs=5)

    select_member_filter(app_page, "Shared")
    nw_shared = get_kpi_value(app_page, re.compile(r"^Net Worth"))
    assert nw_shared == pytest.approx(463_366, abs=5)

    select_member_filter(app_page, "Alex")
    nw_alex = get_kpi_value(app_page, re.compile(r"^Net Worth"))
    assert nw_alex == pytest.approx(395_883, abs=5)

    select_member_filter(app_page, "Jordan")
    nw_jordan = get_kpi_value(app_page, re.compile(r"^Net Worth"))
    assert nw_jordan == pytest.approx(324_283, abs=5)

    assert abs((nw_alex + nw_jordan) - nw_everyone) <= 2.0

    select_member_filter(app_page, "Everyone")
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    native_header = accounts_card.get_by_role("columnheader", name="Native Balance")
    wise_row = accounts_card.locator("tbody tr", has_text="Euro Reserve & Travel")

    # Show native currency defaults to ON (true)
    expect(native_header).to_have_count(1)
    expect(wise_row).to_contain_text("€12,400")

    # Toggle OFF via clicking the visible label
    get_toggle_label(app_page, "Show native currency").click()
    expect(native_header).to_have_count(0)

    # Toggle ON via keyboard Space on the accessible control
    toggle_ctrl = get_toggle_control(app_page, "Show native currency")
    toggle_ctrl.focus()
    app_page.keyboard.press("Space")
    expect(native_header).to_have_count(1)
    expect(wise_row).to_contain_text("€12,400")


def test_t1_07_net_worth_trajectory_chart(app_page: Page) -> None:
    """Feature #7: Full-width Net Worth Trajectory SVG renders 8 months with smooth Jun transition."""
    navigate_to(app_page, "net-worth")
    traj_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Net Worth Trajectory")
    )
    svg = traj_card.get_by_role("img", name="Net worth trend over time")
    expect(svg).to_be_visible()

    for short_month in ("Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov"):
        expect(svg).to_contain_text(short_month)

    assert svg.locator("circle").count() == 8
    assert svg.locator("path").count() >= 1

    svg.locator("g", has_text="May").hover()
    may_text = traj_card.locator("strong", has_text="May 2026").locator("..").inner_text()
    nw_may = parse_money(may_text)

    svg.locator("g", has_text="Jun").hover()
    jun_text = traj_card.locator("strong", has_text="Jun 2026").locator("..").inner_text()
    nw_jun = parse_money(jun_text)

    assert abs(nw_jun - nw_may) < 5_000


def test_t1_08_cross_brokerage_holdings_rollup(app_page: Page) -> None:
    """Feature #8: Cross-brokerage GROUP BY symbol rollup, share aggregation, and reconciliation."""
    navigate_to(app_page, "net-worth")
    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card).to_be_visible()
    expect(holdings_card).to_contain_text(re.compile(r"Holdings Reconciled"))
    expect(holdings_card).to_contain_text("$0.00 Delta")

    rows = holdings_card.locator("tbody tr")
    expect(rows).to_have_count(7)

    expected_symbols = ["VTI", "VXUS", "AAPL", "BND", "MSFT", "VMFXX", "SPAXX"]
    actual_symbols: list[str] = []
    total_value = 0.0
    total_weight = 0.0

    for idx in range(7):
        cells = rows.nth(idx).locator("td")
        actual_symbols.append(cells.nth(0).inner_text().strip())
        total_weight += parse_percent(cells.nth(5).inner_text())
        total_value += parse_money(cells.nth(6).inner_text())

    assert actual_symbols == expected_symbols

    vti_row = holdings_card.locator("tbody tr", has_text="VTI")
    expect(vti_row).to_contain_text("910")
    vti_accounts_cell = vti_row.locator("td").nth(3)
    for acct_name in ("Joint Taxable Brokerage", "Alex's 401(k)", "Jordan's Roth IRA"):
        expect(vti_accounts_cell).to_contain_text(acct_name)
    assert parse_money(vti_row.locator("td").nth(6).inner_text()) == pytest.approx(268_450, abs=10)
    assert parse_percent(vti_row.locator("td").nth(5).inner_text()) == pytest.approx(59.0, abs=0.5)

    invested_kpi = get_kpi_value(app_page, "Invested Portfolio")
    assert total_value == pytest.approx(455_250, abs=10)
    assert total_value == pytest.approx(invested_kpi, abs=10)
    assert total_weight == pytest.approx(100.0, abs=0.6)


def test_t1_09_accounts_and_balance_sheet_table(app_page: Page) -> None:
    """Feature #9: Balance Sheet table renders all 9 accounts, ownership badges, notes, and liabilities."""
    navigate_to(app_page, "net-worth")
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    rows = accounts_card.locator("tbody tr")
    expect(rows).to_have_count(9)

    home_row = accounts_card.locator("tbody tr", has_text="Primary Residence — 123 Oak St")
    expect(home_row).to_contain_text(re.compile(r"One-Off|appraisal", re.I))
    assert parse_money(home_row.locator("td").last.inner_text()) == pytest.approx(685_000, abs=5)

    mortgage_row = accounts_card.locator("tbody tr", has_text="Home Mortgage")
    assert parse_money(mortgage_row.locator("td").last.inner_text()) == pytest.approx(-492_400, abs=5)

    sapphire_row = accounts_card.locator("tbody tr", has_text="Sapphire Reserve")
    assert parse_money(sapphire_row.locator("td").last.inner_text()) == pytest.approx(-6_420, abs=5)

    table_text = accounts_card.inner_text()
    for badge in ("Joint", "Alex", "Jordan"):
        assert badge in table_text


def test_t1_10_cash_flow_member_and_oneoff_controls(app_page: Page) -> None:
    """Feature #10: Cash Flow transfer exclusion, member conservation, month selector, and one-off toggle."""
    navigate_to(app_page, "cash-flow")

    inflows_all = get_kpi_value(app_page, re.compile(r"Inflows"))
    op_all = get_kpi_value(app_page, "Operating Spending")
    # $3,980 Chase Autopay internal transfer must be excluded
    assert inflows_all == pytest.approx(14_772.5, abs=5)
    assert inflows_all < 15_500
    assert op_all == pytest.approx(11_337.35, abs=5)

    # Cross-member conservation across Shared + Alex + Jordan + Maya == Everyone
    inflows_sum = 0.0
    op_sum = 0.0
    members: tuple[MemberFilterLabel, ...] = ("Shared", "Alex", "Jordan", "Maya")
    for member in members:
        select_member_filter(app_page, member)
        inflows_sum += get_kpi_value(app_page, re.compile(r"Inflows"))
        op_sum += get_kpi_value(app_page, "Operating Spending")

    assert inflows_sum == pytest.approx(inflows_all, abs=5)
    assert op_sum == pytest.approx(op_all, abs=5)

    # June 2026 one-off down payment isolation ($130,000)
    select_member_filter(app_page, "Everyone")
    app_page.get_by_label("Select month").select_option("2026-06")
    expect(app_page.locator("header")).to_contain_text("As of Jun 2026")

    assert get_kpi_value(app_page, re.compile(r"Inflows")) == pytest.approx(14_500, abs=5)
    op_jun_off = get_kpi_value(app_page, "Operating Spending")
    assert op_jun_off == pytest.approx(8_309, abs=5)
    expect(get_kpi_card(app_page, "Operating Spending")).to_contain_text("$130,000")
    sr_off = parse_percent(get_kpi_text(app_page, "Effective Savings Rate"))
    assert sr_off == pytest.approx(42.7, abs=0.5)

    set_one_off_toggle(app_page, True)
    op_jun_on = get_kpi_value(app_page, "Operating Spending")
    assert op_jun_on == pytest.approx(138_309, abs=10)
    assert (op_jun_on - op_jun_off) == pytest.approx(130_000, abs=10)
    sr_on = parse_percent(get_kpi_text(app_page, "Effective Savings Rate"))
    assert sr_on == pytest.approx(0.0, abs=0.1)

    set_one_off_toggle(app_page, False)
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_309, abs=5)


def test_t1_11_cash_flow_chart_and_kpis(app_page: Page) -> None:
    """Feature #11: Cash Flow KPIs and clickable 8-month CashFlowBarChart month selection."""
    navigate_to(app_page, "cash-flow")
    expect(get_kpi_card(app_page, re.compile(r"Inflows \(Nov 2026\)"))).to_be_visible()
    expect(get_kpi_card(app_page, "Savings & Investments")).to_be_visible()
    assert get_kpi_value(app_page, "Savings & Investments") == pytest.approx(2_500, abs=5)

    chart = app_page.get_by_role("img", name="Monthly cash flow inflows versus outflows")
    expect(chart).to_be_visible()
    chart.locator("g", has_text="Oct").locator("text").click()

    expect(app_page.locator("header")).to_contain_text("As of Oct 2026")
    expect(app_page.get_by_label("Select month")).to_have_value("2026-10")
    expect(get_kpi_card(app_page, re.compile(r"Inflows \(Oct 2026\)"))).to_be_visible()
    assert get_kpi_value(app_page, re.compile(r"Inflows")) == pytest.approx(14_500, abs=5)
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(8_241, abs=5)


def test_t1_12_category_behavior_cards_and_bands(app_page: Page) -> None:
    """Feature #12: Anomalies-first ordering, median/MAD band statuses, and member splits."""
    navigate_to(app_page, "cash-flow")
    cards = app_page.locator(".category-grid button.behavior-card")
    expect(cards).to_have_count(10)

    top3_texts = [cards.nth(i).inner_text() for i in range(3)]
    for card_text in top3_texts:
        assert "above band" in card_text.lower()
        assert parse_percent(card_text) > 0
    combined_top3 = " ".join(top3_texts)
    for elevated_cat in ("Shopping", "Health & Fitness", "Utilities & Bills"):
        assert elevated_cat in combined_top3

    travel_card = app_page.locator("button.behavior-card", has_text="Travel")
    expect(travel_card).to_contain_text("New / Variable")

    groceries_card = app_page.locator("button.behavior-card", has_text="Groceries")
    expect(groceries_card).to_contain_text("In typical band")
    expect(groceries_card).to_contain_text("5 items")
    assert parse_money(groceries_card.inner_text()) == pytest.approx(1_182, abs=5)

    dining_card = app_page.locator("button.behavior-card", has_text="Dining")
    for member_label in ("Shared", "Alex", "Jordan"):
        expect(dining_card).to_contain_text(member_label)


def test_t1_13_evidence_drawer_rule_and_item_overrides(app_page: Page) -> None:
    """Feature #13: CategoryEvidenceDrawer item-only one-off override vs rule-level merchant override."""
    navigate_to(app_page, "cash-flow")

    # 1. Item-only one-off override on Apple Store ($2,399)
    app_page.locator("button.behavior-card", has_text="Shopping").click()
    drawer = wait_for_drawer(app_page, "Shopping")

    apple_row = find_evidence_card(drawer, "Apple Store")
    apple_row.get_by_role("button", name="Override").click()
    drawer.get_by_label(re.compile(r"Mark as One-Off exception", re.I)).check()
    drawer.get_by_role("button", name="Override This Item Only").click()
    wait_for_toast(app_page, "Household Memory unchanged")

    # Drawer Current total aligns with non-excluded $365 Amazon spend (not $2,764)
    expect(drawer).to_contain_text("$365")
    expect(drawer).to_contain_text("One-Off (Excluded from Baseline)")
    # Verify Items readout aligns accurately (does not falsely report bare "2" for $365)
    items_val_el = drawer.locator(".kpi-label", has_text="Items").locator("..").locator(".kpi-value-sm")
    items_text = items_val_el.inner_text().strip()
    assert re.search(r"\b1\b", items_text), f"Expected counted item count 1 in drawer summary, got: {items_text!r}"

    close_drawer(app_page)

    shopping_card = app_page.locator("button.behavior-card", has_text="Shopping")
    expect(shopping_card).to_contain_text("In typical band")
    expect(shopping_card).to_contain_text("$365")
    expect(shopping_card).to_contain_text("Excludes")

    # Memory rule count remains 8 after single-item override
    navigate_to(app_page, "memory")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(8)

    # 2. Rule-level override on Whole Foods Market ($278): Groceries -> Dining
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Groceries").click()
    g_drawer = wait_for_drawer(app_page, "Groceries")

    wf_row = find_evidence_card(g_drawer, "Whole Foods Market")
    wf_row.get_by_role("button", name="Override").click()
    g_drawer.get_by_label("Category").select_option(label="Dining")
    g_drawer.get_by_role("button", name=re.compile(r'Save Rule for All ["\u201c]Whole Foods Market["\u201d]')).click()
    wait_for_toast(app_page, "Whole Foods Market")
    close_drawer(app_page)

    groceries_card = app_page.locator("button.behavior-card", has_text="Groceries")
    dining_card = app_page.locator("button.behavior-card", has_text="Dining")
    assert parse_money(groceries_card.inner_text()) == pytest.approx(904, abs=5)
    assert parse_money(dining_card.inner_text()) == pytest.approx(1_195, abs=5)

    navigate_to(app_page, "memory")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(9)
    wf_mem_row = app_page.locator("table.data-table tbody tr", has_text="Whole Foods Market")
    expect(wf_mem_row).to_be_visible()
    expect(wf_mem_row).to_contain_text("Dining")


def test_t1_14_confirmation_and_anomaly_queue(app_page: Page) -> None:
    """Feature #14: Queue confirm, inline edit, dismiss, supporting evidence, and Resolved tab."""
    navigate_to(app_page, "queue")
    expect(app_page.get_by_role("button", name="Pending Review (5)")).to_be_visible()
    expect(app_page.get_by_role("button", name="Resolved (0)")).to_be_visible()

    # Confirm Equinox
    equinox_card = app_page.locator(".queue-card", has_text="New recurring subscription detected")
    expect(equinox_card).to_contain_text("$185")
    equinox_card.get_by_role("button", name="Confirm & Save to Memory").click()
    wait_for_toast(app_page, "Equinox")

    # Inline edit Costco -> Shopping
    costco_card = app_page.locator(".queue-card", has_text="Confirm aggregate Costco cluster")
    expect(costco_card).to_contain_text("Costco Wholesale")
    costco_card.get_by_role("button", name="Edit Category / Member").click()
    costco_card.get_by_label("Assign Category").select_option(label="Shopping")
    costco_card.get_by_role("button", name="Save Edited Rule").click()
    wait_for_toast(app_page, "Costco")

    # Dismiss Utilities drift
    util_card = app_page.locator(".queue-card", has_text="Utilities & Bills +44% above typical range")
    util_card.get_by_role("button", name="Looks Expected").click()
    expect(util_card).to_have_count(0)

    expect(app_page.get_by_role("button", name="Pending Review (2)")).to_be_visible()
    expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("2")

    app_page.get_by_role("button", name="Resolved (3)").click()
    resolved_cards = app_page.locator(".queue-card")
    expect(resolved_cards).to_have_count(3)
    resolved_text = app_page.locator("main").inner_text().lower()
    for status_word in ("confirmed", "edited", "dismissed", "outcome:"):
        assert status_word in resolved_text


def test_t1_15_household_memory_rules_and_prompt_json(app_page: Page) -> None:
    """Feature #15: Transparent Household Memory table, quick-add rule, pause, and Compiled Prompt JSON."""
    navigate_to(app_page, "memory")
    rows = app_page.locator("table.data-table tbody tr")
    expect(rows).to_have_count(8)

    app_page.get_by_label("Merchant or Pattern").fill("Sweetgreen")
    app_page.get_by_label("Category").select_option(label="Dining")
    app_page.get_by_label("Member Attribution").select_option(label="Alex")
    app_page.get_by_role("button", name="Add Rule").click()
    wait_for_toast(app_page, "Sweetgreen")
    expect(rows).to_have_count(9)

    app_page.get_by_role("button", name="Inspect Compiled Prompt JSON").click()
    pre = app_page.locator("pre")
    expect(pre).to_be_visible()
    payload = assert_type(parse_compiled_prompt_json(pre.inner_text()), CompiledPromptPayload)

    assert payload["base_currency"] == "USD"
    assert len(payload["household_members"]) == 3
    assert len(payload["accounts"]) == 9
    assert len(payload["life_events"]) == 1
    assert any("Sweetgreen" in json.dumps(r) for r in payload["active_rules"])
    assert "4421" in json.dumps(payload["accounts"])
    assert "8812" in json.dumps(payload["accounts"])

    # Pause Sweetgreen and confirm it is excluded from active_rules in compiled JSON
    sg_row = app_page.locator("table.data-table tbody tr", has_text="Sweetgreen")
    sg_row.get_by_role("button", name="Active").click()
    expect(sg_row.get_by_role("button", name="Paused")).to_be_visible()

    payload_after_pause = parse_compiled_prompt_json(pre.inner_text())
    assert not any("Sweetgreen" in json.dumps(r) for r in payload_after_pause["active_rules"])


def test_t1_16_life_events_list_and_modal(app_page: Page) -> None:
    """Feature #16: One-Off Life Events list and AddLifeEventModal creating asset + loan."""
    navigate_to(app_page, "memory")
    expect(app_page.locator("main")).to_contain_text("Purchase of 123 Oak St")
    expect(app_page.locator("main")).to_contain_text("2026-06-15")

    app_page.locator("#btn-add-life-event").click()
    dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    expect(dialog.get_by_label("Event Title")).to_have_value("Purchase of Family EV (Rivian R1S)")
    dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog).to_be_hidden()
    wait_for_toast(app_page, "Rivian R1S")

    expect(app_page.locator("main")).to_contain_text("Purchase of Family EV (Rivian R1S)")
    expect(app_page.locator("table.data-table tbody tr")).to_have_count(9)

    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(747_166, abs=5)
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr")).to_have_count(11)
    expect(accounts_card).to_contain_text("2026 Rivian R1S")
    expect(accounts_card).to_contain_text("Auto Loan (4.9%)")


def test_t1_17_statement_upload_simulated_pipeline(app_page: Page) -> None:
    """Feature #17: Simulated statement upload 4-stage pipeline, Sapphire copy fix, and Vanguard reconciliation."""
    app_page.locator("#btn-upload-statement").click()
    dialog = wait_for_modal(app_page, "Ingest Periodic Statement")

    # Verify all 3 sample options & M1 fix: Chase Sapphire reports 3 new charges ($512.00)
    sapphire_btn = dialog.get_by_role("button", name=re.compile("Chase Sapphire Reserve"))
    expect(sapphire_btn).to_be_visible()
    expect(sapphire_btn).to_contain_text("3 new charges")
    expect(dialog.get_by_role("button", name=re.compile("Wise Euro Reserve"))).to_be_visible()

    vanguard_btn = dialog.get_by_role("button", name=re.compile("Vanguard Taxable Brokerage"))
    vanguard_btn.click()
    dialog.get_by_role("button", name="Run Simulated Ingest").click()

    expect(dialog).to_contain_text("Verified & Committed", timeout=15_000)
    dialog.get_by_role("button", name="Review New Confirmation").click()
    expect(dialog).to_be_hidden()

    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["queue"])
    expect(app_page.get_by_role("button", name="Pending Review (6)")).to_be_visible()
    expect(app_page.locator(".queue-card", has_text="Brokerage dividend recognized ($415 VTI)")).to_be_visible()

    navigate_to(app_page, "net-worth")
    assert get_kpi_value(app_page, re.compile(r"^Net Worth")) == pytest.approx(723_531, abs=5)
    assert get_kpi_value(app_page, "Invested Portfolio") == pytest.approx(458_615, abs=5)

    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card).to_contain_text("Holdings Reconciled")
    expect(holdings_card.locator("tbody tr", has_text="VTI")).to_contain_text("920")
    expect(holdings_card.locator("tbody tr", has_text="VMFXX")).to_contain_text("9,905")


def test_t1_18_llm_routing_and_safe_batch_rerun(app_page: Page) -> None:
    """Feature #18: Pluggable LLM routing update and deterministic non-zero override-safe batch re-run."""
    navigate_to(app_page, "settings")
    stage2 = app_page.locator(".grid-3 > div", has_text="2. Categorization & Attribution")
    stage2.get_by_label("Provider").select_option("openai")
    stage2.get_by_label("Model").select_option("gpt-4o")

    app_page.get_by_role("button", name="Save Routing").click()
    wait_for_toast(app_page, "Saved LLM")
    expect(app_page.get_by_role("complementary", name="Primary navigation")).to_contain_text("gpt-4o")

    app_page.get_by_role("button", name="Re-Run Nov Batch with Current Model").click()
    toast_text = wait_for_toast(app_page, "gpt-4o")
    match = re.search(r"Re-ran\s+(\d+)\s+AI-classified", toast_text)
    assert match is not None, f"Unexpected batch re-run toast: {toast_text!r}"
    rerun_count = int(match.group(1))
    assert rerun_count == 21, f"Expected 21 AI-classified Nov transactions re-run, got {rerun_count}"

    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Groceries").click()
    drawer = wait_for_drawer(app_page, "Groceries")
    expect(find_evidence_card(drawer, "Whole Foods Market")).to_contain_text("gpt-4o")
    expect(find_evidence_card(drawer, "Trader Joe's")).to_contain_text("deterministic-rule")
    close_drawer(app_page)


def test_t1_19_base_currency_and_fx_rates_editor(app_page: Page) -> None:
    """Feature #19: Fixed USD reporting currency (no switcher) and editable cached FX rates recalculating totals."""
    navigate_to(app_page, "settings")
    expect(app_page.get_by_role("complementary", name="Primary navigation")).to_contain_text("USD")
    expect(app_page.get_by_role("heading", name="Household Reporting Currency")).to_have_count(0)

    fx_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Cached FX Rates (vs. USD Pivot)")
    )
    expect(fx_card.locator(".segmented")).to_have_count(0)

    eur_row = update_fx_rate(app_page, "1 EUR → USD", "1.25", expect_success=True)
    expect(eur_row).to_contain_text(re.compile(r"manual", re.I))

    navigate_to(app_page, "overview")
    nw_text = get_kpi_text(app_page, "Household Net Worth")
    assert extract_currency_symbol(nw_text) == "$"
    assert parse_money(nw_text) == pytest.approx(722_150, abs=10)


def test_t1_20_statement_reconciliation_provenance_log(app_page: Page) -> None:
    """Feature #20: Statement reconciliation provenance log updates after ingest."""
    navigate_to(app_page, "settings")
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    rows = log_card.locator("tbody tr")
    expect(rows).to_have_count(4)
    for filename in (
        "Chase_Checking_2026-11.pdf",
        "Chase_Sapphire_2026-11.pdf",
        "Vanguard_Brokerage_2026-11.pdf",
        "Wise_EUR_2026-11.csv",
    ):
        expect(log_card).to_contain_text(filename)
    expect(rows.first).to_contain_text(re.compile(r"Verified", re.I))

    ingest_sample_statement(app_page, "Wise Euro Reserve", click_review=False)

    expect(rows).to_have_count(5)
    expect(rows.first).to_contain_text("Wise_EUR_2026-11_Update.csv")
    expect(rows.first).to_contain_text("csv-parser")
    expect(rows.first).to_contain_text(re.compile(r"Verified", re.I))


def test_t1_21_seed_fixture_completeness_and_categories(app_page: Page) -> None:
    """Feature #22: Seed fixture includes Giving/Gifts category, 8 months, and 3 household members."""
    navigate_to(app_page, "memory")
    cat_select = app_page.get_by_label("Category")
    option_labels = [opt.inner_text().strip() for opt in cat_select.locator("option").all()]
    assert "Giving/Gifts" in option_labels
    assert len(option_labels) == 13  # 14 total categories minus Internal Transfer

    navigate_to(app_page, "cash-flow")
    month_options = [
        opt.get_attribute("value")
        for opt in app_page.get_by_label("Select month").locator("option").all()
    ]
    assert month_options == [
        "2026-04",
        "2026-05",
        "2026-06",
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
    ]

    tablist = app_page.get_by_role("tablist", name="Filter by household member")
    for label in ("Everyone", "Shared", "Alex", "Jordan", "Maya"):
        expect(tablist.get_by_role("tab", name=label, exact=True)).to_be_visible()


def test_t1_22_readme_instructions_and_live_dev_server(
    context: BrowserContext,
    dev_server_factory: DevServerFactory,
) -> None:
    """Feature #23: Root README documents mock-up launch and live Vite dev server serves hydrated UI."""
    assert README_PATH.is_file(), f"Expected root README.md at {README_PATH}"
    readme_text = README_PATH.read_text(encoding="utf-8")
    assert len(readme_text.strip()) > 100
    assert "frontend" in readme_text
    assert re.search(r"npm\s+(install|ci)", readme_text)
    assert "npm run dev" in readme_text

    with dev_server_factory(mode="dev") as dev_url:
        assert_type(dev_url, str)
        dev_page = context.new_page()
        dev_page.set_default_timeout(15_000)
        health = attach_health_listeners(dev_page, dev_url)
        try:
            response = dev_page.goto(dev_url + "/", wait_until="domcontentloaded")
            assert response is not None
            assert response.status == 200
            expect(dev_page.get_by_role("heading", level=1)).to_have_text("Overview")
            assert get_kpi_value(dev_page, "Household Net Worth") == pytest.approx(720_166, abs=5)
        finally:
            try:
                assert_browser_health(health, label=dev_url)
            finally:
                if not dev_page.is_closed():
                    dev_page.close()
