"""Pytest fixtures and strict browser-health harness for Caspar opaque-box E2E tests."""

from __future__ import annotations

import glob
import importlib.util
import os
import sys
from typing import TYPE_CHECKING, assert_type

# Transparently bridge pipx pytest (Python 3.12) to pyenv Python 3.12 site-packages
# where playwright is installed, without requiring extra installs or shell env vars.
if importlib.util.find_spec("playwright") is None:
    _py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    _pattern = (
        f"/opt/pyenv/versions/"
        f"{sys.version_info.major}.{sys.version_info.minor}*/lib/{_py_ver}/site-packages"
    )
    for _candidate in sorted(glob.glob(_pattern), reverse=True):
        if _candidate not in sys.path:
            sys.path.append(_candidate)

import pytest
from playwright.sync_api import expect, sync_playwright

from helpers import (
    TAB_TITLES,
    BrowserHealth,
    assert_browser_health,
    attach_health_listeners,
    managed_vite_server,
    wait_for_http_200,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Browser, BrowserContext, Page, Playwright, Route

    from helpers import DevServerFactory


def pytest_configure(config: pytest.Config) -> None:
    """Register tier markers as defense-in-depth when pytest runs without e2e/pytest.ini."""
    for marker_line in (
        "tier1: Tier 1 - Individual Phase 0 feature verification (all 23 features + README launch)",
        "tier2: Tier 2 - Boundary, corner case, error handling, accessibility, and responsive layout tests",
        "tier3: Tier 3 - Cross-feature pairwise interaction tests",
        "tier4: Tier 4 - Realistic multi-step household end-to-end workloads",
        "tier5: Tier 5 - White-box adversarial hardening tests (Final Milestone Phase 2)",
    ):
        config.addinivalue_line("markers", marker_line)


def _stub_google_fonts_css(route: Route) -> None:
    route.fulfill(status=200, content_type="text/css; charset=utf-8", body="")


def _stub_google_fonts_binary(route: Route) -> None:
    route.fulfill(status=200, content_type="font/woff2", body=b"")


@pytest.fixture(scope="session")
def base_url() -> Iterator[str]:
    """Resolve CASPAR_BASE_URL or launch an auto-built Vite preview server on 127.0.0.1."""
    override = os.environ.get("CASPAR_BASE_URL", "").strip()
    if override:
        normalized = override.rstrip("/")
        wait_for_http_200(normalized + "/", timeout=30.0)
        yield normalized
        return

    with managed_vite_server(mode="preview") as url:
        yield url


@pytest.fixture(scope="session")
def playwright_instance() -> Iterator[Playwright]:
    """Session-scoped Playwright driver instance."""
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def browser(playwright_instance: Playwright) -> Iterator[Browser]:
    """Session-scoped Chromium browser (headless by default; set CASPAR_HEADED=1 to observe)."""
    headless = os.environ.get("CASPAR_HEADED", "").lower() not in ("1", "true", "yes")
    launched = playwright_instance.chromium.launch(headless=headless)
    try:
        yield launched
    finally:
        launched.close()


@pytest.fixture
def context(browser: Browser) -> Iterator[BrowserContext]:
    """Fresh per-test browser context with deterministic viewport and offline-safe font stubs."""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    ctx.route("**fonts.googleapis.com/**", _stub_google_fonts_css)
    ctx.route("**fonts.gstatic.com/**", _stub_google_fonts_binary)
    try:
        yield ctx
    finally:
        ctx.close()


@pytest.fixture
def page(context: BrowserContext, base_url: str) -> Iterator[Page]:
    """Fresh Playwright page enforcing zero pageerror, console.error, and local HTTP >= 400."""
    pg = context.new_page()
    pg.set_default_timeout(10_000)
    health = assert_type(attach_health_listeners(pg, base_url), BrowserHealth)
    try:
        yield pg
    finally:
        try:
            assert_browser_health(health, label=base_url)
        finally:
            if not pg.is_closed():
                pg.close()


@pytest.fixture
def app_page(page: Page, base_url: str) -> Page:
    """Navigate to Caspar's root route and wait for the hydrated Overview workspace."""
    page.goto(base_url + "/", wait_until="domcontentloaded")
    expect(page.get_by_role("heading", level=1)).to_have_text(TAB_TITLES["overview"])
    expect(page.locator("#nav-overview")).to_be_visible()
    return page


@pytest.fixture(scope="session")
def dev_server_factory() -> DevServerFactory:
    """Provide the managed Vite server context manager for live README / dev-server tests."""
    return managed_vite_server
