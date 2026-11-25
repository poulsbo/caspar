"""Tier 5 E2E Suite — White-box adversarial hardening & edge-case regressions.

Strictly opaque-box browser execution: drives real headless Chromium over live HTTP
against the Vite server via visible DOM controls, ARIA roles/labels, and keyboard events.
Never imports frontend source code or inspects React internals.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, assert_type

import pytest
from playwright.sync_api import expect

from helpers import (
    TAB_TITLES,
    CompiledPromptPayload,
    close_drawer,
    close_modal,
    eval_bool,
    eval_str_list,
    find_evidence_card,
    get_kpi_card,
    get_kpi_value,
    get_toggle_control,
    get_viewport_metrics,
    ingest_sample_statement,
    is_toggle_on,
    navigate_to,
    parse_compiled_prompt_json,
    parse_money,
    parse_percent,
    select_member_filter,
    set_one_off_toggle,
    switch_base_currency,
    wait_for_drawer,
    wait_for_modal,
    wait_for_toast,
)

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.sync_api import Dialog, Page

    from helpers import CurrencyCode, TabId

pytestmark = pytest.mark.tier5


def _assert_no_horizontal_overflow(page: Page, context_label: str) -> None:
    metrics = get_viewport_metrics(page)
    assert metrics["scrollWidth"] <= metrics["innerWidth"], (
        f"Horizontal document overflow on {context_label}: "
        f"scrollWidth={metrics['scrollWidth']} > innerWidth={metrics['innerWidth']}"
    )


def _assert_all_svgs_finite(page: Page, context_label: str) -> None:
    bad_attrs = eval_str_list(
        page,
        """() => {
            const bad = [];
            const attrs = ['d', 'cx', 'cy', 'x', 'y', 'x1', 'x2', 'y1', 'y2', 'width', 'height'];
            for (const svg of document.querySelectorAll('svg')) {
                for (const el of svg.querySelectorAll('*')) {
                    for (const attr of attrs) {
                        const val = el.getAttribute(attr);
                        if (val && /(NaN|Infinity|undefined)/i.test(val)) {
                            bad.push(`${el.tagName}[${attr}=${val}]`);
                        }
                    }
                }
            }
            return bad;
        }""",
    )
    assert not bad_attrs, f"Non-finite SVG attributes on {context_label}: {bad_attrs}"


@pytest.mark.tier5
def test_t5_01_hostile_xss_unicode_and_long_strings(app_page: Page, tmp_path: Path) -> None:
    """Hostile XSS payloads, quotes, backslashes, emoji, and 300-char strings must escape safely."""
    dialogs: list[str] = []

    def _on_dialog(dialog: Dialog) -> None:
        dialogs.append(dialog.message)
        dialog.dismiss()

    app_page.on("dialog", _on_dialog)

    hostile_base = '<img src=x onerror="window.__xss_hit=1;alert(1)"> "quotes" \\slash\\ 🔥🏠'
    long_hostile = f"{hostile_base} {'X' * 300}"

    # 1. Inject into Household Memory Quick Add Rule
    navigate_to(app_page, "memory")
    memory_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Transparent Household Memory")
    )
    memory_card.get_by_label("Merchant or Pattern").fill(long_hostile)
    memory_card.get_by_label("Category").select_option(label="Dining")
    memory_card.get_by_label("Member Attribution").select_option(label="Alex")
    memory_card.get_by_role("button", name="Add Rule").click()
    wait_for_toast(app_page, "Household Memory")

    # Verify Compiled Prompt JSON parses cleanly and contains exact verbatim escaped string
    app_page.get_by_role("button", name=re.compile(r"Inspect Compiled Prompt JSON", re.I)).click()
    pre = app_page.locator("pre").first
    expect(pre).to_be_visible()
    compiled = assert_type(parse_compiled_prompt_json(pre.inner_text()), CompiledPromptPayload)
    active_matches = assert_type([r["match"] for r in compiled["active_rules"]], list[str])
    assert long_hostile in active_matches
    _assert_no_horizontal_overflow(app_page, "memory with hostile 300-char rule")

    # 2. Inject into AddLifeEventModal fields
    app_page.locator("#btn-add-life-event").click()
    le_dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    le_dialog.get_by_label("Event Title").fill(long_hostile)
    le_dialog.get_by_label("Asset Created (Optional)").fill(hostile_base)
    le_dialog.get_by_label("Initial Valuation").fill("1000")
    le_dialog.get_by_label("Linked Loan / Liability (Optional)").fill(hostile_base)
    le_dialog.get_by_label("Loan Balance").fill("500")
    le_dialog.get_by_label(re.compile(r"Context Note", re.I)).fill(long_hostile)
    le_dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(le_dialog).to_be_hidden()
    wait_for_toast(app_page, "updated Net Worth")

    # 3. Inject into Settings Ollama Local Base URL
    navigate_to(app_page, "settings")
    stage2 = app_page.locator("div").filter(
        has_text="2. Categorization & Attribution"
    ).filter(has=app_page.get_by_label("Provider")).last
    stage2.get_by_label("Provider").select_option("ollama")
    stage2.get_by_label("Local Base URL").fill(hostile_base)
    app_page.get_by_role("button", name="Save Routing").click()
    wait_for_toast(app_page, "Saved LLM")

    # 4. Inject hostile filename via file chooser in UploadStatementModal
    safe_hostile_name = '<img src=x onerror="window.__xss_hit=1"> "quotes" 🔥.csv'
    csv_file = tmp_path / safe_hostile_name
    csv_file.write_text("date,merchant,amount\n2026-11-24,Test,-10\n", encoding="utf-8")

    app_page.locator("#btn-upload-statement").click()
    up_dialog = wait_for_modal(app_page, "Ingest Periodic Statement")
    with app_page.expect_file_chooser() as fc_info:
        up_dialog.locator(".dropzone").click()
    fc_info.value.set_files(str(csv_file))
    expect(up_dialog).to_contain_text("Verified & Committed", timeout=15_000)
    up_dialog.get_by_role("button", name="Done").click()
    expect(up_dialog).to_be_hidden()

    # Verify filename rendered as escaped text in Settings provenance log and no XSS executed
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    expect(log_card.locator("tbody tr").first).to_contain_text(safe_hostile_name)
    _assert_no_horizontal_overflow(app_page, "settings with hostile filename")

    assert dialogs == [], f"Unexpected JavaScript dialog triggered: {dialogs}"
    assert eval_bool(app_page, "() => Boolean(window.__xss_hit)") is False


@pytest.mark.tier5
def test_t5_02_extreme_fx_and_valuation_overflow_rejection(app_page: Page) -> None:
    """Extreme FX rates and huge Life Event valuations must reject cleanly without Infinity/NaN or SVG errors."""
    baseline_nw = get_kpi_value(app_page, "Household Net Worth")
    assert baseline_nw == pytest.approx(720_166, abs=5)

    # 1. Extreme FX rates rejected cleanly on Settings
    navigate_to(app_page, "settings")
    fx_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Household Reporting Currency")
    )
    eur_row = fx_card.locator("tbody tr", has_text="1 EUR → USD")
    rate_input = eur_row.get_by_role("spinbutton")

    for extreme_rate in ("1e-309", "1e-305", "1e305", "1e15", "1e7", "1e-7"):
        rate_input.fill(extreme_rate)
        eur_row.get_by_role("button", name="Update").click()
        toast_text = wait_for_toast(app_page)
        assert "Updated FX rate" not in toast_text
        expect(eur_row).to_contain_text(re.compile(r"auto", re.I))
        assert "manual" not in eur_row.inner_text().lower()

    # 2. Extreme Life Event valuations rejected cleanly without closing modal or creating accounts
    app_page.locator("#btn-add-life-event").click()
    dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog.get_by_label("Initial Valuation").fill("1.5e308")
    dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("alert")).to_contain_text("1,000,000,000,000")

    dialog.get_by_label("Initial Valuation").fill("50000")
    dialog.get_by_label("Loan Balance").fill("2e12")
    dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("alert")).to_contain_text("1,000,000,000,000")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()

    # 3. Verify Overview, Net Worth, and Cash Flow across USD, EUR, CAD have zero NaN/Infinity/SVG issues
    currencies: tuple[CurrencyCode, ...] = ("EUR", "CAD", "USD")
    tabs: tuple[TabId, ...] = ("overview", "net-worth", "cash-flow")
    for currency in currencies:
        switch_base_currency(app_page, currency)
        for tab in tabs:
            navigate_to(app_page, tab)
            main_text = app_page.locator("main").inner_text()
            for forbidden in ("NaN", "Infinity", "∞"):
                assert forbidden not in main_text, f"Found {forbidden!r} on {tab} ({currency})"
            _assert_all_svgs_finite(app_page, f"{tab} ({currency})")

    # 4. Verify Maya's all-$0 Net Worth chart renders clean whole-dollar Y-axis ticks (no $0.33/$0.66)
    navigate_to(app_page, "net-worth")
    select_member_filter(app_page, "Maya")
    _assert_all_svgs_finite(app_page, "net-worth (Maya)")
    svg_text = app_page.locator('svg[aria-label="Net worth trend over time"]').text_content() or ""
    assert "$0.33" not in svg_text
    assert "$0.66" not in svg_text
    select_member_filter(app_page, "Everyone")

    navigate_to(app_page, "overview")
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(baseline_nw, abs=5)


@pytest.mark.tier5
def test_t5_03_drawer_emptying_and_no_phantom_reopen(app_page: Page) -> None:
    """Emptying a category with history shows empty state; emptying zero-history Travel never phantom-reopens."""
    navigate_to(app_page, "cash-flow")

    # (a) Category WITH prior history (Subscriptions): emptying keeps drawer open cleanly at $0 / 0 items
    app_page.locator("button.behavior-card", has_text="Subscriptions").click()
    sub_drawer = wait_for_drawer(app_page, "Subscriptions")
    find_evidence_card(sub_drawer, "Digital Subscriptions").get_by_role("button", name="Override").click()
    sub_drawer.get_by_label("Category").select_option(label="Shopping")
    sub_drawer.get_by_role("button", name="Override This Item Only").click()

    expect(sub_drawer).to_be_visible()
    expect(sub_drawer).to_contain_text("No transactions in Nov 2026")
    expect(sub_drawer).to_contain_text("$0")
    close_drawer(app_page)

    # (b) Zero-history Travel under Alex: re-attributing Europcar to Jordan closes drawer
    # and never phantom-reopens on filter switch
    select_member_filter(app_page, "Alex")
    app_page.locator("button.behavior-card", has_text="Travel").click()
    tr_drawer = wait_for_drawer(app_page, "Travel")
    find_evidence_card(tr_drawer, "Europcar Paris").get_by_role("button", name="Override").click()
    tr_drawer.get_by_label("Attribution").select_option(label="Jordan")
    tr_drawer.get_by_role("button", name="Override This Item Only").click()

    expect(app_page.locator("aside.drawer")).to_have_count(0)

    select_member_filter(app_page, "Jordan")
    expect(app_page.locator("button.behavior-card", has_text="Travel")).to_be_visible()
    expect(app_page.locator("aside.drawer")).to_have_count(0)

    select_member_filter(app_page, "Everyone")
    expect(app_page.locator("aside.drawer")).to_have_count(0)

    # (c) Empty Travel under Everyone -> ingest Sapphire (adds Delta Air Lines) & Wise EUR
    # -> drawer MUST stay closed
    app_page.locator("button.behavior-card", has_text="Travel").click()
    tr_drawer2 = wait_for_drawer(app_page, "Travel")
    find_evidence_card(tr_drawer2, "Europcar Paris").get_by_role("button", name="Override").click()
    tr_drawer2.get_by_label("Category").select_option(label="Transport")
    tr_drawer2.get_by_role("button", name="Override This Item Only").click()

    expect(app_page.locator("aside.drawer")).to_have_count(0)
    expect(app_page.locator("button.behavior-card", has_text="Travel")).to_have_count(0)

    ingest_sample_statement(app_page, "Chase Sapphire Reserve", click_review=False)
    expect(app_page.locator("button.behavior-card", has_text="Travel")).to_be_visible()
    expect(app_page.locator("aside.drawer")).to_have_count(0)

    ingest_sample_statement(app_page, "Wise Euro Reserve", click_review=False)
    expect(app_page.locator("aside.drawer")).to_have_count(0)


@pytest.mark.tier5
def test_t5_04_override_sign_and_category_kind_consistency(app_page: Page) -> None:
    """Outflows cannot be mapped to Income and inflows cannot double-count into expense behavior cards."""
    navigate_to(app_page, "cash-flow")
    baseline_inflows = get_kpi_value(app_page, re.compile(r"Inflows"))
    baseline_spending = get_kpi_value(app_page, "Operating Spending")

    # Verify sum of expense Category Behavior cards reconciles with Operating Spending
    behavior_amounts = [
        parse_money(card.locator(".behavior-amount").inner_text())
        for card in app_page.locator("button.behavior-card").all()
    ]
    assert sum(behavior_amounts) == pytest.approx(baseline_spending, abs=5)

    # Outflow transaction (Apple Store -$2,399) must NOT offer Income or Transfer in Category select
    app_page.locator("button.behavior-card", has_text="Shopping").click()
    drawer = wait_for_drawer(app_page, "Shopping")
    find_evidence_card(drawer, "Apple Store").get_by_role("button", name="Override").click()
    outflow_options = drawer.get_by_label("Category").locator("option").all_inner_texts()
    assert "Income" not in outflow_options
    assert "Transfer" not in outflow_options
    assert "Dining" in outflow_options
    assert "Shopping" in outflow_options
    close_drawer(app_page)

    # Ingest Vanguard (+$415 dividend inflow) -> Queue Edit must only offer Income (no expense categories)
    ingest_sample_statement(app_page, "Vanguard Taxable Brokerage", click_review=True)
    div_card = app_page.locator(".queue-card", has_text="Brokerage dividend recognized")
    expect(div_card).to_be_visible()
    div_card.get_by_role("button", name="Edit Category / Member").click()
    inflow_options = div_card.get_by_label("Assign Category").locator("option").all_inner_texts()
    assert inflow_options == ["Income"]
    div_card.get_by_role("button", name="Save Edited Rule").click()
    expect(div_card).to_have_count(0)

    # Confirm Cash Flow reflects +$415 inflow with $0 added to Operating Spending or Shopping
    navigate_to(app_page, "cash-flow")
    assert get_kpi_value(app_page, re.compile(r"Inflows")) == pytest.approx(baseline_inflows + 415, abs=2)
    assert get_kpi_value(app_page, "Operating Spending") == pytest.approx(baseline_spending, abs=2)
    shopping_amt = parse_money(
        app_page.locator("button.behavior-card", has_text="Shopping").locator(".behavior-amount").inner_text()
    )
    assert shopping_amt == pytest.approx(2_764, abs=2)

    behavior_amounts_after = [
        parse_money(card.locator(".behavior-amount").inner_text())
        for card in app_page.locator("button.behavior-card").all()
    ]
    assert sum(behavior_amounts_after) == pytest.approx(baseline_spending, abs=5)


@pytest.mark.tier5
def test_t5_05_custom_file_upload_chooser_drop_and_dedup(app_page: Page, tmp_path: Path) -> None:
    """File chooser and drag-and-drop share unified extension/filename routing and enforce dedup."""
    csv_path = tmp_path / "my_wise_export.csv"
    csv_path.write_text("Date,Merchant,Amount\n2026-11-24,Lisbon,-420\n", encoding="utf-8")

    # 1. File chooser with .csv (while default sample is Sapphire PDF!) must route to Wise CSV parser
    app_page.locator("#btn-upload-statement").click()
    dialog = wait_for_modal(app_page, "Ingest Periodic Statement")
    with app_page.expect_file_chooser() as fc_info:
        dialog.locator(".dropzone").click()
    fc_info.value.set_files(str(csv_path))
    expect(dialog).to_contain_text("Verified & Committed", timeout=15_000)
    dialog.get_by_role("button", name="Done").click()
    expect(dialog).to_be_hidden()

    navigate_to(app_page, "settings")
    log_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Recent Statements & Reconciliation Log")
    )
    first_row = log_card.locator("tbody tr").first
    expect(first_row).to_contain_text("my_wise_export.csv")
    expect(first_row).to_contain_text("Euro Reserve & Travel")
    expect(first_row).to_contain_text("csv-parser")
    expect(first_row).to_contain_text("Verified")
    rows_after_csv = log_card.locator("tbody tr").count()

    # 2. Re-uploading the exact same filename (even after clicking Sapphire sample) is blocked as duplicate
    app_page.locator("#btn-upload-statement").click()
    dialog2 = wait_for_modal(app_page, "Ingest Periodic Statement")
    dialog2.get_by_role("button", name=re.compile("Chase Sapphire Reserve")).click()
    with app_page.expect_file_chooser() as fc_dup:
        dialog2.locator(".dropzone").click()
    fc_dup.value.set_files(str(csv_path))
    expect(dialog2.get_by_role("status")).to_contain_text("Already Ingested — Duplicate Skipped", timeout=15_000)
    dialog2.get_by_role("button", name="Close", exact=True).click()
    expect(dialog2).to_be_hidden()
    expect(log_card.locator("tbody tr")).to_have_count(rows_after_csv)

    # 3. Synthetic DragEvent("drop") with vanguard filename routes to Vanguard Taxable Brokerage
    app_page.locator("#btn-upload-statement").click()
    dialog3 = wait_for_modal(app_page, "Ingest Periodic Statement")
    dialog3.locator(".dropzone").evaluate(
        """(el) => {
            const dt = new DataTransfer();
            dt.items.add(new File(['%PDF-1.4'], 'vanguard_q4_statement.pdf', { type: 'application/pdf' }));
            el.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
        }"""
    )
    expect(dialog3).to_contain_text("Verified & Committed", timeout=15_000)
    dialog3.get_by_role("button", name="Done").click()
    expect(dialog3).to_be_hidden()

    expect(log_card.locator("tbody tr").first).to_contain_text("vanguard_q4_statement.pdf")
    expect(log_card.locator("tbody tr").first).to_contain_text("Joint Taxable Brokerage")

    # 4. Unknown extension (.ofx) dropped on dropzone falls back to selected sample cleanly
    app_page.locator("#btn-upload-statement").click()
    dialog4 = wait_for_modal(app_page, "Ingest Periodic Statement")
    dialog4.locator(".dropzone").evaluate(
        """(el) => {
            const dt = new DataTransfer();
            dt.items.add(new File(['OFXHEADER:100'], 'holiday_charges.ofx', { type: 'application/octet-stream' }));
            el.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: dt }));
        }"""
    )
    expect(dialog4).to_contain_text("Verified & Committed", timeout=15_000)
    dialog4.get_by_role("button", name="Done").click()
    expect(dialog4).to_be_hidden()

    expect(log_card.locator("tbody tr").first).to_contain_text("holiday_charges.ofx")
    expect(log_card.locator("tbody tr").first).to_contain_text("Sapphire Reserve")


@pytest.mark.tier5
def test_t5_06_life_event_decimals_non_usd_underwater_mom_and_dates(app_page: Page) -> None:
    """Decimal valuations, EUR underwater loans with non-zero MoM %, SVG scrub, blank & future dates."""
    # (a) Decimal valuations submit cleanly (no step="1" rejection)
    app_page.locator("#btn-add-life-event").click()
    dialog = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog.get_by_label("Event Title").fill("Decimal EV Purchase")
    dialog.get_by_label("Asset Created (Optional)").fill("Rivian Decimal")
    dialog.get_by_label("Initial Valuation").fill("72000.50")
    dialog.get_by_label("Linked Loan / Liability (Optional)").fill("Decimal Auto Loan")
    dialog.get_by_label("Loan Balance").fill("45000.25")
    dialog.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog).to_be_hidden()
    wait_for_toast(app_page, "Decimal EV Purchase")

    # (b) Non-USD (EUR) underwater liability-heavy Life Event dated 2026-08-10 while baseCurrency == USD
    # €10,000 asset - €900,000 loan = -€890,000 * 1.09 = -$970,100 USD from Aug..Nov
    app_page.locator("#btn-add-life-event").click()
    dialog2 = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog2.get_by_label("Event Title").fill("European Villa Loan")
    dialog2.get_by_label("Date").fill("2026-08-10")
    dialog2.get_by_label("Currency").select_option("EUR")
    dialog2.get_by_label("Asset Created (Optional)").fill("Villa Deposit")
    dialog2.get_by_label("Initial Valuation").fill("10000")
    dialog2.get_by_label("Linked Loan / Liability (Optional)").fill("Euro Mortgage")
    dialog2.get_by_label("Loan Balance").fill("900000")
    dialog2.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog2).to_be_hidden()
    wait_for_toast(app_page, "European Villa Loan")

    # Overview: negative Net Worth, positive MoM delta AND non-zero signed MoM % (not 0.0%!)
    # Oct NW = 697,763 - 970,100 = -272,337; Nov NW = 720,166 + 27,000.25 - 970,100 = -222,933.75
    # Delta = +49,403.25; % = 49,403.25 / 272,337 * 100 = +18.1%
    nw_card = get_kpi_card(app_page, "Household Net Worth")
    nw_val = get_kpi_value(app_page, "Household Net Worth")
    assert nw_val < -200_000
    assert nw_val == pytest.approx(720_166 + 27_000.25 - 970_100, abs=5)
    delta_text = nw_card.locator(".kpi-delta").inner_text()
    delta_pct = parse_percent(delta_text)
    assert delta_pct > 15.0, f"Expected positive non-zero MoM % for underwater recovery, got {delta_text!r}"
    assert "(0.0%)" not in delta_text

    # Negative NW SVG integrity + full 8-month hover-scrub + mouseleave reset
    _assert_all_svgs_finite(app_page, "overview underwater negative NW")
    svg = app_page.locator('svg[aria-label="Net worth trend over time"]')
    trend_card = app_page.locator(".card").filter(has=svg)
    hit_rects = svg.locator('rect[fill="transparent"]')
    expect(hit_rects).to_have_count(8)
    for idx, expected_month in enumerate(
        ("Apr 2026", "May 2026", "Jun 2026", "Jul 2026", "Aug 2026", "Sep 2026", "Oct 2026", "Nov 2026")
    ):
        hit_rects.nth(idx).hover()
        expect(trend_card).to_contain_text(expected_month)
    # Move mouse away from chart to verify reset back to Nov 2026
    app_page.get_by_role("heading", level=1).hover()
    expect(trend_card).to_contain_text("Nov 2026")

    # (c) Blank-date fallback stamps activeMonth (2026-11) & future-dated (2027-03-15) isolates Nov 2026 NW
    app_page.locator("#btn-add-life-event").click()
    dialog3 = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog3.get_by_label("Event Title").fill("Blank Date Event")
    dialog3.get_by_label("Date").fill("")
    dialog3.get_by_label("Asset Created (Optional)").fill("Blank Date Asset")
    dialog3.get_by_label("Initial Valuation").fill("5000")
    dialog3.get_by_label("Linked Loan / Liability (Optional)").fill("")
    dialog3.get_by_label("Loan Balance").fill("")
    dialog3.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog3).to_be_hidden()
    wait_for_toast(app_page, "Blank Date Event")

    nw_after_blank = get_kpi_value(app_page, "Household Net Worth")
    assert nw_after_blank == pytest.approx(nw_val + 5_000, abs=5)

    app_page.locator("#btn-add-life-event").click()
    dialog4 = wait_for_modal(app_page, "Record One-Off Life Event")
    dialog4.get_by_label("Event Title").fill("Future Home Remodel")
    dialog4.get_by_label("Date").fill("2027-03-15")
    dialog4.get_by_label("Asset Created (Optional)").fill("Future Remodel Asset")
    dialog4.get_by_label("Initial Valuation").fill("50000")
    dialog4.get_by_label("Linked Loan / Liability (Optional)").fill("")
    dialog4.get_by_label("Loan Balance").fill("")
    dialog4.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(dialog4).to_be_hidden()
    wait_for_toast(app_page, "Future Home Remodel")

    # Nov 2026 Net Worth must be unaffected by a 2027-03 future snapshot
    assert get_kpi_value(app_page, "Household Net Worth") == pytest.approx(nw_after_blank, abs=5)
    navigate_to(app_page, "net-worth")
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card).to_contain_text("Blank Date Asset")
    expect(accounts_card).not_to_contain_text("Future Remodel Asset")


@pytest.mark.tier5
def test_t5_07_rule_reoverride_quickadd_upsert_pause_unsaved_llm_and_earliest_month(app_page: Page) -> None:
    """Rule re-override, Quick Add case-insensitive upsert, pause, unsaved LLM rerun, and earliest month."""
    # 1. Rule-override Whole Foods Market -> Dining/Alex, then re-override -> Shopping/Jordan
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Groceries").click()
    g_drawer = wait_for_drawer(app_page, "Groceries")
    find_evidence_card(g_drawer, "Whole Foods Market").get_by_role("button", name="Override").click()
    g_drawer.get_by_label("Category").select_option(label="Dining")
    g_drawer.get_by_label("Attribution").select_option(label="Alex")
    g_drawer.get_by_role("button", name=re.compile(r"Save Rule for All")).click()
    close_drawer(app_page)

    app_page.locator("button.behavior-card", has_text="Dining").click()
    d_drawer = wait_for_drawer(app_page, "Dining")
    find_evidence_card(d_drawer, "Whole Foods Market").get_by_role("button", name="Override").click()
    d_drawer.get_by_label("Category").select_option(label="Shopping")
    d_drawer.get_by_label("Attribution").select_option(label="Jordan")
    d_drawer.get_by_role("button", name=re.compile(r"Save Rule for All")).click()
    close_drawer(app_page)

    # 2. Household Memory: exactly 1 Whole Foods rule; pause it; Quick Add case-insensitive upsert Trader Joe's
    navigate_to(app_page, "memory")
    rules_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Transparent Household Memory")
    )
    wf_rows = rules_card.locator("tbody tr", has_text="Whole Foods Market")
    expect(wf_rows).to_have_count(1)
    expect(wf_rows.first).to_contain_text("Shopping")
    expect(wf_rows.first).to_contain_text("Jordan")

    wf_rows.first.get_by_role("button", name="Active").click()
    expect(wf_rows.first).to_contain_text("Paused")

    rule_count_before = rules_card.locator("tbody tr").count()
    rules_card.get_by_label("Merchant or Pattern").fill("trader joe's")
    rules_card.get_by_label("Category").select_option(label="Dining")
    rules_card.get_by_label("Member Attribution").select_option(label="Alex")
    rules_card.get_by_role("button", name="Add Rule").click()
    wait_for_toast(app_page, "Updated")

    # Upsert must NOT increase total rule count or emit conflicting active rules in Compiled Prompt JSON
    expect(rules_card.locator("tbody tr")).to_have_count(rule_count_before)
    app_page.get_by_role("button", name=re.compile(r"Inspect Compiled Prompt JSON", re.I)).click()
    compiled = assert_type(
        parse_compiled_prompt_json(app_page.locator("pre").first.inner_text()),
        CompiledPromptPayload,
    )
    active_rules = compiled["active_rules"]
    assert not any(r["match"] == "Whole Foods Market" for r in active_rules)
    tj_rules = [r for r in active_rules if r["match"].lower() == "trader joe's"]
    assert len(tj_rules) == 1
    assert tj_rules[0].get("category") == "Dining"
    assert tj_rules[0].get("members") == "Alex"

    # 3. Unsaved LLM Stage 2 draft + Re-Run Nov Batch preserves overrides & sidebar saved model
    navigate_to(app_page, "settings")
    stage2 = app_page.locator("div").filter(
        has_text="2. Categorization & Attribution"
    ).filter(has=app_page.get_by_label("Provider")).last
    stage2.get_by_label("Provider").select_option("openai")
    expect(stage2.get_by_label("Model")).to_have_value("gpt-4o")
    # Deliberately do NOT click Save Routing
    app_page.get_by_role("button", name="Re-Run Nov Batch with Current Model").click()
    rerun_toast = wait_for_toast(app_page, "gpt-4o")
    match = re.search(r"Re-ran\s+(\d+)\s+AI-classified", rerun_toast)
    assert match is not None
    assert 0 < int(match.group(1)) < 21
    expect(app_page.locator(".sidebar-footer")).to_contain_text("gemini-2.5-flash")

    # Navigating away and back restores saved Stage 2 model
    navigate_to(app_page, "overview")
    navigate_to(app_page, "settings")
    stage2_again = app_page.locator("div").filter(
        has_text="2. Categorization & Attribution"
    ).filter(has=app_page.get_by_label("Provider")).last
    expect(stage2_again.get_by_label("Model")).to_have_value("gemini-2.5-flash")

    # 4. Earliest tracked month (2026-04) across Cash Flow, Overview, and Net Worth
    navigate_to(app_page, "cash-flow")
    app_page.get_by_label("Select month").select_option("2026-04")
    apr_cards = app_page.locator("button.behavior-card")
    expect(apr_cards).to_have_count(9)
    for card in apr_cards.all():
        expect(card).to_contain_text("New / Variable")
    assert "NaN" not in app_page.locator("main").inner_text()

    navigate_to(app_page, "overview")
    expect(get_kpi_card(app_page, "Household Net Worth")).to_contain_text("Earliest tracked period (Apr 2026)")

    navigate_to(app_page, "net-worth")
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr")).to_have_count(7)
    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card).to_contain_text("Latest Statement Holdings (as of Nov 2026)")


@pytest.mark.tier5
def test_t5_08_escape_and_backdrop_cancellation_and_modal_reset(app_page: Page) -> None:
    """Escape/backdrop cancellation, mid-sim timer abort, full modal form reset, and double-submit guard."""
    # 1. CategoryEvidenceDrawer: Escape exits edit mode; inside click stays open; backdrop closes
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Groceries").click()
    drawer = wait_for_drawer(app_page, "Groceries")
    find_evidence_card(drawer, "Whole Foods Market").get_by_role("button", name="Override").click()
    expect(drawer.get_by_role("button", name="Cancel")).to_have_count(1)
    app_page.keyboard.press("Escape")
    expect(app_page.locator("aside.drawer")).to_have_count(0)

    app_page.locator("button.behavior-card", has_text="Groceries").click()
    drawer2 = wait_for_drawer(app_page, "Groceries")
    expect(drawer2.get_by_role("button", name="Cancel")).to_have_count(0)
    drawer2.locator("h2").click()
    expect(drawer2).to_be_visible()
    app_page.mouse.click(10, 10)
    expect(app_page.locator("aside.drawer")).to_have_count(0)

    # 2. UploadStatementModal: inside click stays open; Escape & backdrop mid-sim abort cleanly with 0 mutations
    app_page.locator("#btn-upload-statement").click()
    up = wait_for_modal(app_page, "Ingest Periodic Statement")
    up.locator("h2").click()
    expect(up).to_be_visible()
    app_page.keyboard.press("Escape")
    expect(up).to_be_hidden()

    for cancel_mode in ("escape", "backdrop"):
        app_page.locator("#btn-upload-statement").click()
        up_sim = wait_for_modal(app_page, "Ingest Periodic Statement")
        up_sim.get_by_role("button", name=re.compile("Chase Sapphire Reserve")).click()
        up_sim.get_by_role("button", name="Run Simulated Ingest").click()
        expect(up_sim).to_contain_text("Processing")
        if cancel_mode == "escape":
            app_page.keyboard.press("Escape")
        else:
            app_page.mouse.click(10, 10)
        expect(up_sim).to_be_hidden()
        app_page.wait_for_timeout(2_200)
        expect(app_page.locator("#nav-queue .nav-badge")).to_have_text("5")

    # Reopen UploadStatementModal -> cleanly reset to picker stage
    app_page.locator("#btn-upload-statement").click()
    up_reset = wait_for_modal(app_page, "Ingest Periodic Statement")
    expect(up_reset.get_by_role("button", name="Run Simulated Ingest")).to_be_visible()
    close_modal(up_reset)

    # 3. AddLifeEventModal: cancelled dirty edits AND prior submission reset cleanly on reopen
    app_page.locator("#btn-add-life-event").click()
    le1 = wait_for_modal(app_page, "Record One-Off Life Event")
    le1.get_by_label("Event Title").fill("CANCELLED DIRTY TITLE")
    le1.get_by_label("Event Type").select_option("renovation")
    le1.get_by_label("Asset Created (Optional)").fill("")
    le1.get_by_label("Initial Valuation").fill("999")
    app_page.keyboard.press("Escape")
    expect(le1).to_be_hidden()

    app_page.locator("#btn-add-life-event").click()
    le2 = wait_for_modal(app_page, "Record One-Off Life Event")
    expect(le2.get_by_label("Event Title")).to_have_value("Purchase of Family EV (Rivian R1S)")
    expect(le2.get_by_label("Event Type")).to_have_value("vehicle")
    expect(le2.get_by_label("Asset Created (Optional)")).to_have_value("2026 Rivian R1S")
    expect(le2.get_by_label("Initial Valuation")).to_have_value("72000")
    expect(le2.get_by_label("Loan Balance")).to_have_value("45000")

    # Submit custom event, then verify reopen resets back to clean defaults
    le2.get_by_label("Event Title").fill("Submitted Custom Event")
    le2.get_by_role("button", name="Record Event & Update Net Worth").click()
    expect(le2).to_be_hidden()
    wait_for_toast(app_page, "Submitted Custom Event")

    app_page.locator("#btn-add-life-event").click()
    le3 = wait_for_modal(app_page, "Record One-Off Life Event")
    expect(le3.get_by_label("Event Title")).to_have_value("Purchase of Family EV (Rivian R1S)")

    # 4. Same-tick double submit guard on AddLifeEventModal creates only 1 event/account pair
    le3.get_by_label("Event Title").fill("Double Submit Guard Event")
    le3.get_by_label("Asset Created (Optional)").fill("Guard Asset")
    le3.get_by_label("Linked Loan / Liability (Optional)").fill("")
    le3.get_by_label("Loan Balance").fill("")
    le3.locator('button[type="submit"]').evaluate("(btn) => { btn.click(); btn.click(); }")
    expect(le3).to_be_hidden()

    navigate_to(app_page, "net-worth")
    accounts_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    expect(accounts_card.locator("tbody tr", has_text="Guard Asset")).to_have_count(1)


@pytest.mark.tier5
def test_t5_09_drawer_jun_life_event_lock_oneoff_toggle_and_uncheck_guard(app_page: Page) -> None:
    """Jun 2026 Housing life-event lock, one-off toggle flip, and rule-save disable on both check & uncheck."""
    navigate_to(app_page, "cash-flow")
    app_page.get_by_label("Select month").select_option("2026-06")
    set_one_off_toggle(app_page, False)

    # June Housing with one-offs OFF
    app_page.locator("button.behavior-card", has_text="Housing").click()
    drawer_off = wait_for_drawer(app_page, "Housing")
    expect(drawer_off).to_contain_text("$3,180")
    expect(drawer_off).to_contain_text("+ 1 excluded one-off ($130,000)")
    escrow_card = find_evidence_card(drawer_off, "First American Title Escrow")
    expect(escrow_card).to_contain_text("One-Off (Excluded from Baseline)")
    escrow_card.get_by_role("button", name="Override").click()
    checkbox = escrow_card.locator('input[type="checkbox"]')
    expect(checkbox).to_be_checked()
    expect(checkbox).to_be_disabled()
    expect(escrow_card).to_contain_text("Linked to a Life Event")
    expect(escrow_card.get_by_role("button", name=re.compile(r"Save Rule for All"))).to_be_disabled()
    close_drawer(app_page)

    # June Housing with one-offs ON
    set_one_off_toggle(app_page, True)
    app_page.locator("button.behavior-card", has_text="Housing").click()
    drawer_on = wait_for_drawer(app_page, "Housing")
    expect(drawer_on).to_contain_text("$133,180")
    expect(drawer_on).to_contain_text("Includes one-off events")
    expect(find_evidence_card(drawer_on, "First American Title Escrow")).to_contain_text("One-Off (Included)")
    close_drawer(app_page)

    # Return to Nov 2026 Shopping -> verify Save Rule disabled during BOTH checking AND unchecking one-off
    set_one_off_toggle(app_page, False)
    app_page.get_by_label("Select month").select_option("2026-11")
    app_page.locator("button.behavior-card", has_text="Shopping").click()
    s_drawer = wait_for_drawer(app_page, "Shopping")
    apple_card = find_evidence_card(s_drawer, "Apple Store")
    apple_card.get_by_role("button", name="Override").click()

    rule_btn = apple_card.get_by_role("button", name=re.compile(r"Save Rule for All"))
    oneoff_chk = apple_card.locator('input[type="checkbox"]')
    expect(rule_btn).to_be_enabled()
    oneoff_chk.check()
    expect(rule_btn).to_be_disabled()
    apple_card.get_by_role("button", name="Override This Item Only").click()
    expect(apple_card).to_contain_text("One-Off (Excluded from Baseline)")

    # Re-open edit and UNCHECK one-off -> Save Rule must STILL be disabled (oneOffChanged), Cancel aborts cleanly
    apple_card.get_by_role("button", name="Override").click()
    oneoff_chk2 = apple_card.locator('input[type="checkbox"]')
    expect(oneoff_chk2).to_be_checked()
    oneoff_chk2.uncheck()
    expect(apple_card.get_by_role("button", name=re.compile(r"Save Rule for All"))).to_be_disabled()
    apple_card.get_by_role("button", name="Cancel").click()
    expect(apple_card).to_contain_text("One-Off (Excluded from Baseline)")
    close_drawer(app_page)


@pytest.mark.tier5
def test_t5_10_queue_all_secondary_actions_and_edit_cancel(app_page: Page) -> None:
    """Overview Inspect jump, Queue Edit->Cancel reset, One-Off Only, Keep in Regular, and Flag to Investigate."""
    # 1. Overview -> Inspect jump to Queue
    app_page.get_by_role("button", name="Inspect").first.click()
    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["queue"])

    # 2. Costco Edit -> modify -> Cancel -> reopen verifies proposed defaults restored
    costco_card = app_page.locator(".queue-card", has_text="Confirm aggregate Costco cluster")
    costco_card.get_by_role("button", name="Edit Category / Member").click()
    costco_card.get_by_label("Assign Category").select_option(label="Dining")
    costco_card.get_by_label("Assign Member Attribution").select_option(label="Alex")
    costco_card.get_by_role("button", name="Cancel").click()
    expect(costco_card.get_by_label("Assign Category")).to_have_count(0)

    costco_card.get_by_role("button", name="Edit Category / Member").click()
    expect(costco_card.get_by_label("Assign Category")).to_have_value("cat-groceries")
    expect(costco_card.get_by_label("Assign Member Attribution")).to_have_value("ALL")
    costco_card.get_by_role("button", name="Cancel").click()

    # 3. Equinox -> One-Off Only (excludes $185 from Health baseline without adding recurring rule)
    eq_card = app_page.locator(".queue-card", has_text="New recurring subscription detected")
    eq_card.get_by_role("button", name="One-Off Only").click()
    expect(eq_card).to_have_count(0)

    # 4. Apple Store -> Keep in Regular Shopping
    apple_card = app_page.locator(".queue-card", has_text="Large Shopping outlier")
    apple_card.get_by_role("button", name="Keep in Regular Shopping").click()
    expect(apple_card).to_have_count(0)

    # 5. Suspicious Activity -> Flag to Investigate / Dispute (excludes $234.35 Europcar + duplicate coffee)
    susp_card = app_page.locator(".queue-card", has_text="Possible duplicate & unfamiliar foreign charge")
    susp_card.get_by_role("button", name="Flag to Investigate / Dispute").click()
    expect(susp_card).to_have_count(0)

    # 6. Verify Resolved tab shows all 3 outcomes accurately
    app_page.get_by_role("button", name="Resolved (3)").click()
    resolved_text = app_page.locator(".queue-list").inner_text()
    assert "Treated as one-off without saving a recurring rule." in resolved_text
    assert "Kept inside normal Shopping category total." in resolved_text
    assert "Flagged for follow-up & excluded from baseline." in resolved_text

    # 7. Verify Cash Flow category totals reflect all secondary queue outcomes
    navigate_to(app_page, "cash-flow")
    shopping_card = app_page.locator("button.behavior-card", has_text="Shopping")
    health_card = app_page.locator("button.behavior-card", has_text="Health & Fitness")
    travel_card = app_page.locator("button.behavior-card", has_text="Travel")

    assert parse_money(shopping_card.locator(".behavior-amount").inner_text()) == pytest.approx(2_764, abs=2)
    assert parse_money(health_card.locator(".behavior-amount").inner_text()) == pytest.approx(118, abs=2)
    assert parse_money(travel_card.locator(".behavior-amount").inner_text()) == pytest.approx(0, abs=1)
    expect(travel_card).to_contain_text("Excludes $234 one-off exception")


@pytest.mark.tier5
def test_t5_11_net_worth_holdings_currency_and_historical_month_consistency(app_page: Page) -> None:
    """Holdings reconciliation badge uses active baseCurrency and reports truthfully for Maya & past months."""
    expected_badges: dict[CurrencyCode, str] = {
        "EUR": "Holdings Reconciled · €0.00 Delta",
        "GBP": "Holdings Reconciled · £0.00 Delta",
        "CAD": "Holdings Reconciled · CA$0.00 Delta",
        "USD": "Holdings Reconciled · $0.00 Delta",
    }

    for currency, expected_badge in expected_badges.items():
        switch_base_currency(app_page, currency)
        navigate_to(app_page, "net-worth")
        holdings_card = app_page.locator(".card").filter(
            has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
        )
        expect(holdings_card).to_contain_text(expected_badge)
        if currency != "USD":
            assert "· $0.00 Delta" not in holdings_card.inner_text()

    # Maya (zero holdings) shows neutral badge and clean empty state (0 tbody rows)
    select_member_filter(app_page, "Maya")
    holdings_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card).to_contain_text("No Holdings for Selection")
    assert "$0.00 Delta" not in holdings_card.inner_text()
    expect(holdings_card.locator("tbody tr")).to_have_count(0)
    select_member_filter(app_page, "Everyone")

    # Historical month (Jun 2026) shows June Invested Portfolio ($415,300) and truthful latest-holdings badge
    navigate_to(app_page, "cash-flow")
    app_page.get_by_label("Select month").select_option("2026-06")
    navigate_to(app_page, "net-worth")

    assert get_kpi_value(app_page, "Invested Portfolio") == pytest.approx(415_300, abs=5)
    holdings_card_jun = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name=re.compile(r"Individual Equity & ETF Holdings"))
    )
    expect(holdings_card_jun).to_contain_text("Latest Statement Holdings (as of Nov 2026)")
    assert "$0.00 Delta" not in holdings_card_jun.inner_text()


@pytest.mark.tier5
def test_t5_12_responsive_zero_overflow_and_keyboard_aria_modal_focus(app_page: Page) -> None:
    """Zero horizontal overflow across 390/768/1440 viewports and full keyboard/ARIA/modal focus contract."""
    # Part A: Responsive zero-overflow audit across mobile, tablet, and desktop
    for width, height in ((390, 844), (768, 1024), (1440, 900)):
        app_page.set_viewport_size({"width": width, "height": height})
        for tab_id in TAB_TITLES:
            navigate_to(app_page, tab_id)
            _assert_no_horizontal_overflow(app_page, f"{tab_id} @ {width}x{height}")

    # Mobile-specific overlay & mobile-nav sync checks at 390x844
    app_page.set_viewport_size({"width": 390, "height": 844})
    navigate_to(app_page, "overview")
    app_page.get_by_role("button", name="Inspect").first.click()
    expect(app_page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["queue"])
    expect(app_page.get_by_label("Navigate pages")).to_have_value("queue")
    _assert_no_horizontal_overflow(app_page, "queue after mobile Inspect @ 390x844")

    # Open CategoryEvidenceDrawer in edit mode and Jun excluded-one-off mode at 390x844
    navigate_to(app_page, "cash-flow")
    app_page.locator("button.behavior-card", has_text="Shopping").click()
    m_drawer = wait_for_drawer(app_page, "Shopping")
    find_evidence_card(m_drawer, "Apple Store").get_by_role("button", name="Override").click()
    _assert_no_horizontal_overflow(app_page, "drawer edit mode @ 390x844")
    close_drawer(app_page)

    app_page.get_by_label("Select month").select_option("2026-06")
    app_page.locator("button.behavior-card", has_text="Housing").click()
    jun_drawer = wait_for_drawer(app_page, "Housing")
    expect(jun_drawer).to_contain_text("+ 1 excluded one-off")
    _assert_no_horizontal_overflow(app_page, "drawer Jun one-off @ 390x844")
    close_drawer(app_page)
    app_page.get_by_label("Select month").select_option("2026-11")

    # Open both modals at 390x844
    app_page.locator("#btn-upload-statement").click()
    m_up = wait_for_modal(app_page, "Ingest Periodic Statement")
    _assert_no_horizontal_overflow(app_page, "UploadStatementModal @ 390x844")
    close_modal(m_up)

    app_page.locator("#btn-add-life-event").click()
    m_le = wait_for_modal(app_page, "Record One-Off Life Event")
    _assert_no_horizontal_overflow(app_page, "AddLifeEventModal @ 390x844")
    close_modal(m_le)

    # Part B: Full keyboard & ARIA contract audit at desktop 1440x900
    app_page.set_viewport_size({"width": 1440, "height": 900})
    navigate_to(app_page, "overview")
    expect(app_page.locator("#nav-overview")).to_have_attribute("aria-current", "page")

    # MemberFilterBar aria-selected + Net Worth switch keyboard Space & Enter
    navigate_to(app_page, "net-worth")
    expect(app_page.locator("#nav-net-worth")).to_have_attribute("aria-current", "page")
    select_member_filter(app_page, "Alex")
    native_switch = get_toggle_control(app_page, "Show native currency")
    assert is_toggle_on(native_switch) is True
    native_switch.focus()
    app_page.keyboard.press("Space")
    assert is_toggle_on(native_switch) is False
    app_page.keyboard.press("Enter")
    assert is_toggle_on(native_switch) is True
    select_member_filter(app_page, "Everyone")

    # Queue aria-pressed & Memory aria-expanded
    navigate_to(app_page, "queue")
    expect(app_page.get_by_role("button", name=re.compile(r"Pending Review"))).to_have_attribute("aria-pressed", "true")
    expect(app_page.get_by_role("button", name=re.compile(r"Resolved"))).to_have_attribute("aria-pressed", "false")

    navigate_to(app_page, "memory")
    prompt_btn = app_page.get_by_role("button", name=re.compile(r"(Inspect|Hide) Compiled Prompt JSON", re.I))
    expect(prompt_btn).to_have_attribute("aria-expanded", "false")
    prompt_btn.click()
    expect(prompt_btn).to_have_attribute("aria-expanded", "true")

    # Settings currency buttons aria-pressed
    navigate_to(app_page, "settings")
    fx_card = app_page.locator(".card").filter(
        has=app_page.get_by_role("heading", name="Household Reporting Currency")
    )
    usd_btn = fx_card.locator(".segmented").get_by_role("button", name="USD", exact=True)
    eur_btn = fx_card.locator(".segmented").get_by_role("button", name="EUR", exact=True)
    expect(usd_btn).to_have_attribute("aria-pressed", "true")
    expect(eur_btn).to_have_attribute("aria-pressed", "false")
    eur_btn.click()
    expect(eur_btn).to_have_attribute("aria-pressed", "true")
    expect(usd_btn).to_have_attribute("aria-pressed", "false")
    usd_btn.click()
    expect(usd_btn).to_have_attribute("aria-pressed", "true")

    # Modal accessible names (aria-labelledby), initial focus inside, Shift+Tab/Tab focus trap,
    # and focus restore on Escape
    for trigger_sel, dialog_name in (
        ("#btn-add-life-event", "Record One-Off Life Event"),
        ("#btn-upload-statement", "Ingest Periodic Statement"),
    ):
        trigger = app_page.locator(trigger_sel)
        trigger.focus()
        app_page.keyboard.press("Enter")

        named_dialog = app_page.get_by_role("dialog", name=dialog_name)
        expect(named_dialog).to_be_visible()
        labelled_by = named_dialog.get_attribute("aria-labelledby")
        assert labelled_by, f"Dialog {dialog_name!r} missing aria-labelledby"

        # Initial focus MUST be inside dialog
        assert eval_bool(named_dialog, "(el) => el.contains(document.activeElement)") is True

        # Shift+Tab MUST wrap inside dialog and NOT escape to background sidebar
        app_page.keyboard.press("Shift+Tab")
        assert eval_bool(named_dialog, "(el) => el.contains(document.activeElement)") is True

        # Tab MUST wrap back inside dialog
        app_page.keyboard.press("Tab")
        assert eval_bool(named_dialog, "(el) => el.contains(document.activeElement)") is True

        # Escape closes dialog and restores focus to triggering button
        app_page.keyboard.press("Escape")
        expect(named_dialog).to_be_hidden()
        assert (
            eval_bool(
                app_page,
                "(sel) => document.activeElement === document.querySelector(sel)",
                trigger_sel,
            )
            is True
        )

    # CategoryEvidenceDrawer focus containment & focus restore on Escape
    navigate_to(app_page, "cash-flow")
    shopping_btn = app_page.locator("button.behavior-card", has_text="Shopping")
    shopping_btn.focus()
    app_page.keyboard.press("Enter")
    drawer_dialog = wait_for_drawer(app_page, "Shopping")
    assert eval_bool(drawer_dialog, "(el) => el.contains(document.activeElement)") is True
    app_page.keyboard.press("Shift+Tab")
    assert eval_bool(drawer_dialog, "(el) => el.contains(document.activeElement)") is True
    app_page.keyboard.press("Escape")
    expect(app_page.locator("aside.drawer")).to_have_count(0)
    assert eval_bool(shopping_btn, "(el) => document.activeElement === el") is True
