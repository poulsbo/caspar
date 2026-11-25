"""Shared opaque-box Playwright helpers and Vite server lifecycle utilities for Caspar E2E tests.

This module MUST NEVER import any frontend source code or inspect React internals.
All browser interactions operate strictly via visible DOM, ARIA roles/labels, and live HTTP.
"""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Final,
    Literal,
    NotRequired,
    Protocol,
    TypedDict,
    assert_never,
    assert_type,
)

from playwright.sync_api import expect

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from contextlib import AbstractContextManager

    from playwright.sync_api import ConsoleMessage, Error, Locator, Page, Response

type CurrencyCode = Literal["USD", "EUR", "GBP", "CAD"]
type TabId = Literal["overview", "net-worth", "cash-flow", "queue", "memory", "settings"]
type MemberFilterLabel = Literal["Everyone", "Shared", "Alex", "Jordan", "Maya"]
type ServerMode = Literal["preview", "dev"]


class DevServerFactory(Protocol):
    """Callable protocol for launching a managed Vite preview or dev server."""

    def __call__(
        self,
        mode: ServerMode = "preview",
        frontend_dir: Path = ...,
        timeout: float = ...,
    ) -> AbstractContextManager[str]: ...


class BrowserHealth(TypedDict):
    """Collected browser page errors, console errors, and local HTTP >= 400 failures."""

    page_errors: list[str]
    console_errors: list[str]
    http_errors: list[str]


class ViewportMetrics(TypedDict):
    """Browser viewport horizontal scroll vs inner width measurements."""

    scrollWidth: int
    innerWidth: int


class CompiledPromptMember(TypedDict):
    """Household member record inside Compiled Prompt JSON."""

    id: str
    name: str
    role: str


class CompiledPromptAccount(TypedDict):
    """Account metadata inside Compiled Prompt JSON."""

    id: str
    name: str
    currency: CurrencyCode
    card_hints: NotRequired[dict[str, str]]


class CompiledPromptRule(TypedDict):
    """Active Household Memory rule inside Compiled Prompt JSON."""

    type: str
    match: str
    category: NotRequired[str]
    members: NotRequired[str]
    expected_band: NotRequired[list[float]]


class CompiledPromptLifeEvent(TypedDict):
    """Recorded one-off life event inside Compiled Prompt JSON."""

    title: str
    date: str
    type: str


class CompiledPromptPayload(TypedDict):
    """Schema emitted by Household Memory's Compiled Prompt JSON inspector."""

    base_currency: CurrencyCode
    household_members: list[CompiledPromptMember]
    accounts: list[CompiledPromptAccount]
    active_rules: list[CompiledPromptRule]
    life_events: list[CompiledPromptLifeEvent]


E2E_DIR: Final[Path] = Path(__file__).resolve().parent
REPO_ROOT: Final[Path] = E2E_DIR.parent
FRONTEND_DIR: Final[Path] = REPO_ROOT / "frontend"
DIST_INDEX: Final[Path] = FRONTEND_DIR / "dist" / "index.html"
README_PATH: Final[Path] = REPO_ROOT / "README.md"

CURRENCY_SYMBOL_MAP: Final[Mapping[CurrencyCode, str]] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "CA$",
}

TAB_TITLES: Final[Mapping[TabId, str]] = {
    "overview": "Overview",
    "net-worth": "Net Worth & Holdings",
    "cash-flow": "Cash Flow & Behavior",
    "queue": "Confirmations & Anomalies",
    "memory": "Household Memory",
    "settings": "Models & Settings",
}

_MONEY_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:(?P<sign_pre>[+\-\u2212])[ \t]*)?"
    r"(?P<sym>CA\$|\$|€|£)"
    r"(?(sign_pre)[ \t]*|[ \t]*(?P<sign_post>[+\-\u2212])?[ \t]*)"
    r"(?P<num>(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+(?!,\d))(?:\.\d+)?)"
    r"(?P<suffix>[kKmMbB](?![A-Za-z]))?"
)

_PERCENT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<sign>[+\-\u2212])?[ \t]*"
    r"(?P<num>(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+(?!,\d))(?:\.\d+)?)"
    r"[ \t]*%"
)

_SUFFIX_MULTIPLIERS: Final[Mapping[str, float]] = {
    "k": 1_000.0,
    "m": 1_000_000.0,
    "b": 1_000_000_000.0,
}


def currency_symbol(currency: CurrencyCode) -> str:
    """Return the formatted currency symbol for ``currency`` (statically exhaustive)."""
    match currency:
        case "USD":
            return "$"
        case "EUR":
            return "€"
        case "GBP":
            return "£"
        case "CAD":
            return "CA$"
        case _ as unreachable:
            assert_never(unreachable)


def tab_title(tab_id: TabId) -> str:
    """Return the H1 page title for ``tab_id`` (statically exhaustive)."""
    match tab_id:
        case "overview":
            return "Overview"
        case "net-worth":
            return "Net Worth & Holdings"
        case "cash-flow":
            return "Cash Flow & Behavior"
        case "queue":
            return "Confirmations & Anomalies"
        case "memory":
            return "Household Memory"
        case "settings":
            return "Models & Settings"
        case _ as unreachable:
            assert_never(unreachable)


def _parse_currency_code(value: object, field_name: str) -> CurrencyCode:
    match value:
        case "USD" | "EUR" | "GBP" | "CAD":
            return value
        case _:
            raise ValueError(f"Expected CurrencyCode for {field_name}, got {value!r}")


def _require_str(mapping: Mapping[object, object], key: str, context: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str):
        raise ValueError(f"Expected str for {context}.{key}, got {value!r}")
    return value


def _require_dict_list(mapping: Mapping[object, object], key: str) -> list[dict[object, object]]:
    raw_list = mapping.get(key)
    if not isinstance(raw_list, list):
        raise ValueError(f"Expected list for compiled prompt field {key!r}, got {raw_list!r}")
    items: list[dict[object, object]] = []
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise ValueError(f"Expected object at {key}[{idx}], got {item!r}")
        items.append(item)
    return items


def parse_compiled_prompt_json(raw: str) -> CompiledPromptPayload:
    """Parse and runtime-validate Household Memory's Compiled Prompt JSON payload."""
    decoded: object = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError(f"Expected top-level JSON object for compiled prompt, got {type(decoded).__name__}")

    base_currency = _parse_currency_code(decoded.get("base_currency"), "base_currency")
    assert_type(base_currency, CurrencyCode)

    members: list[CompiledPromptMember] = [
        {
            "id": _require_str(m, "id", "household_members"),
            "name": _require_str(m, "name", "household_members"),
            "role": _require_str(m, "role", "household_members"),
        }
        for m in _require_dict_list(decoded, "household_members")
    ]

    accounts: list[CompiledPromptAccount] = []
    for acct_raw in _require_dict_list(decoded, "accounts"):
        acct: CompiledPromptAccount = {
            "id": _require_str(acct_raw, "id", "accounts"),
            "name": _require_str(acct_raw, "name", "accounts"),
            "currency": _parse_currency_code(acct_raw.get("currency"), "accounts.currency"),
        }
        if "card_hints" in acct_raw:
            raw_hints = acct_raw["card_hints"]
            if not isinstance(raw_hints, dict):
                raise ValueError(f"Expected dict for accounts.card_hints, got {raw_hints!r}")
            hints: dict[str, str] = {}
            for k, v in raw_hints.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise ValueError(f"Expected str->str in accounts.card_hints, got {k!r}: {v!r}")
                hints[k] = v
            acct["card_hints"] = hints
        accounts.append(acct)

    active_rules: list[CompiledPromptRule] = []
    for rule_raw in _require_dict_list(decoded, "active_rules"):
        rule: CompiledPromptRule = {
            "type": _require_str(rule_raw, "type", "active_rules"),
            "match": _require_str(rule_raw, "match", "active_rules"),
        }
        if "category" in rule_raw:
            rule["category"] = _require_str(rule_raw, "category", "active_rules")
        if "members" in rule_raw:
            rule["members"] = _require_str(rule_raw, "members", "active_rules")
        if "expected_band" in rule_raw:
            raw_band = rule_raw["expected_band"]
            if not isinstance(raw_band, list):
                raise ValueError(f"Expected list for active_rules.expected_band, got {raw_band!r}")
            band: list[float] = []
            for bound in raw_band:
                if isinstance(bound, bool) or not isinstance(bound, int | float):
                    raise ValueError(f"Expected numeric bound in expected_band, got {bound!r}")
                band.append(float(bound))
            rule["expected_band"] = band
        active_rules.append(rule)

    life_events: list[CompiledPromptLifeEvent] = [
        {
            "title": _require_str(ev, "title", "life_events"),
            "date": _require_str(ev, "date", "life_events"),
            "type": _require_str(ev, "type", "life_events"),
        }
        for ev in _require_dict_list(decoded, "life_events")
    ]

    payload: CompiledPromptPayload = {
        "base_currency": base_currency,
        "household_members": members,
        "accounts": accounts,
        "active_rules": active_rules,
        "life_events": life_events,
    }
    assert_type(payload, CompiledPromptPayload)
    return payload


def eval_bool(target: Page | Locator, expression: str, arg: object = None) -> bool:
    """Evaluate a JS expression expected to return a boolean, validating the runtime type."""
    result: object = target.evaluate(expression) if arg is None else target.evaluate(expression, arg)
    if not isinstance(result, bool):
        raise TypeError(f"Expected bool from JS evaluation, got {type(result).__name__}: {result!r}")
    return result


def get_viewport_metrics(page: Page) -> ViewportMetrics:
    """Measure ``document.documentElement.scrollWidth`` and ``window.innerWidth`` as validated ints."""
    raw: object = page.evaluate(
        "() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth })"
    )
    if not isinstance(raw, dict):
        raise TypeError(f"Expected dict for viewport metrics, got {type(raw).__name__}")
    scroll_width = raw.get("scrollWidth")
    inner_width = raw.get("innerWidth")
    if (
        isinstance(scroll_width, bool)
        or not isinstance(scroll_width, int | float)
        or isinstance(inner_width, bool)
        or not isinstance(inner_width, int | float)
    ):
        raise TypeError(f"Invalid viewport metrics payload: {raw!r}")
    metrics: ViewportMetrics = {
        "scrollWidth": int(scroll_width),
        "innerWidth": int(inner_width),
    }
    assert_type(metrics, ViewportMetrics)
    return metrics


def get_horizontal_overflow(page: Page) -> int:
    """Return horizontal document overflow in pixels (``scrollWidth - innerWidth``)."""
    metrics = get_viewport_metrics(page)
    return metrics["scrollWidth"] - metrics["innerWidth"]


def eval_str_list(page: Page, expression: str) -> list[str]:
    """Evaluate a JS expression expected to return a list of strings, validating every element."""
    raw: object = page.evaluate(expression)
    if not isinstance(raw, list):
        raise TypeError(f"Expected list[str] from JS evaluation, got {type(raw).__name__}")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError(f"Expected str element in JS list result, got {type(item).__name__}: {item!r}")
        out.append(item)
    return out


def _match_to_float(match: re.Match[str]) -> float:
    sign_raw = match.group("sign_pre") or match.group("sign_post") or ""
    sign = -1.0 if sign_raw in ("-", "\u2212") else 1.0
    value = float(match.group("num").replace(",", ""))
    suffix = match.group("suffix")
    if suffix:
        value *= _SUFFIX_MULTIPLIERS[suffix.lower()]
    return 0.0 if value == 0.0 else sign * value


def parse_money(text: str) -> float:
    """Parse the first formatted monetary figure in ``text`` into a signed float."""
    match = _MONEY_RE.search(text)
    if not match:
        raise ValueError(f"Could not parse monetary amount from text: {text!r}")
    return _match_to_float(match)


def parse_all_money(text: str) -> list[float]:
    """Parse all formatted monetary figures appearing in ``text`` into signed floats."""
    return [_match_to_float(m) for m in _MONEY_RE.finditer(text)]


def extract_currency_symbol(text: str) -> str:
    """Extract the first currency prefix ('CA$', '$', '€', or '£') from ``text``."""
    match = _MONEY_RE.search(text)
    if not match:
        raise ValueError(f"Could not extract currency symbol from text: {text!r}")
    return match.group("sym")


def parse_percent(text: str) -> float:
    """Parse the first signed percentage number in ``text``."""
    match = _PERCENT_RE.search(text)
    if not match:
        raise ValueError(f"Could not parse percentage from text: {text!r}")
    sign_raw = match.group("sign") or ""
    sign = -1.0 if sign_raw in ("-", "\u2212") else 1.0
    value = float(match.group("num").replace(",", ""))
    return 0.0 if value == 0.0 else sign * value


# ---------------------------------------------------------------------------
# Server & build lifecycle management
# ---------------------------------------------------------------------------


def allocate_free_port(host: str = "127.0.0.1") -> int:
    """Bind an ephemeral TCP socket on ``host`` and return the free port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _is_dist_stale(frontend_dir: Path) -> bool:
    dist_index = frontend_dir / "dist" / "index.html"
    if not dist_index.is_file():
        return True
    dist_mtime = dist_index.stat().st_mtime
    watch_paths = [
        frontend_dir / "index.html",
        frontend_dir / "package.json",
        frontend_dir / "vite.config.ts",
        *sorted(frontend_dir.glob("tsconfig*.json")),
    ]
    for path in watch_paths:
        if path.is_file() and path.stat().st_mtime > dist_mtime:
            return True
    for watch_dir in (frontend_dir / "src", frontend_dir / "public"):
        if watch_dir.is_dir():
            for root, _, files in os.walk(watch_dir):
                for filename in files:
                    if Path(root, filename).stat().st_mtime > dist_mtime:
                        return True
    return False


def ensure_frontend_built(frontend_dir: Path = FRONTEND_DIR, force: bool = False) -> None:
    """Build ``frontend/dist`` if missing or stale, validating ``node_modules`` first."""
    node_modules = frontend_dir / "node_modules"
    if not node_modules.is_dir():
        raise RuntimeError(
            f"frontend/node_modules not found at {node_modules}. "
            "Run 'cd frontend && npm ci' (or 'npm install') first, or set CASPAR_BASE_URL."
        )

    skip_build = os.environ.get("CASPAR_SKIP_BUILD", "").lower() in ("1", "true", "yes")
    if skip_build and (frontend_dir / "dist" / "index.html").is_file() and not force:
        return

    if not force and not _is_dist_stale(frontend_dir):
        return

    result = subprocess.run(
        ["npm", "run", "build"],
        cwd=str(frontend_dir),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if result.returncode != 0:
        stdout_tail = (result.stdout or "")[-2000:]
        stderr_tail = (result.stderr or "")[-2000:]
        raise RuntimeError(
            f"'npm run build' failed with exit code {result.returncode}.\n"
            f"--- stdout tail ---\n{stdout_tail}\n"
            f"--- stderr tail ---\n{stderr_tail}"
        )


def _read_log_tail(log_file: Path | None, max_chars: int = 3000) -> str:
    if log_file is None or not log_file.is_file():
        return ""
    try:
        return log_file.read_text(encoding="utf-8", errors="replace")[-max_chars:]
    except OSError:
        return ""


def wait_for_http_200(
    url: str,
    timeout: float = 30.0,
    proc: subprocess.Popen[bytes] | None = None,
    log_file: Path | None = None,
) -> None:
    """Poll ``url`` with a proxy-immune opener until HTTP 200 or timeout/process exit."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    last_error: str = "no response yet"

    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            log_tail = _read_log_tail(log_file)
            raise RuntimeError(
                f"Server process exited prematurely with code {proc.returncode} "
                f"before {url} became ready.\n--- server log ---\n{log_tail}"
            )
        try:
            with opener.open(url, timeout=2.0) as response:
                if response.status == 200:
                    return
                last_error = f"HTTP {response.status}"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_error = str(exc)
        time.sleep(0.15)

    log_tail = _read_log_tail(log_file)
    raise TimeoutError(
        f"Timed out after {timeout:.1f}s waiting for HTTP 200 from {url} "
        f"(last error: {last_error}).\n--- server log ---\n{log_tail}"
    )


def _pgid_alive(pgid: int) -> bool:
    """Return True if at least one process in ``pgid`` still exists."""
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_process_group(proc: subprocess.Popen[bytes], timeout: float = 5.0) -> None:
    """Cleanly terminate an entire subprocess group (including surviving children) via SIGTERM then SIGKILL."""
    pgid = proc.pid
    if proc.poll() is None:
        try:
            pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            pgid = proc.pid

    # Never signal the test runner's own process group if proc wasn't started in a new session.
    if pgid == os.getpgrp():
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=3.0)
        return

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        if proc.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=1.0)
        return

    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if proc.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=0.05)
        if not _pgid_alive(pgid):
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)

    with suppress(ProcessLookupError):
        os.killpg(pgid, signal.SIGKILL)

    kill_deadline = time.monotonic() + 3.0
    while time.monotonic() < kill_deadline:
        if proc.poll() is None:
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=0.05)
        if not _pgid_alive(pgid):
            break
        time.sleep(0.05)


@contextmanager
def managed_vite_server(
    mode: ServerMode = "preview",
    frontend_dir: Path = FRONTEND_DIR,
    timeout: float = 30.0,
) -> Iterator[str]:
    """Launch a Vite preview or dev server on an ephemeral 127.0.0.1 port and tear it down cleanly."""
    node_modules = frontend_dir / "node_modules"
    if not node_modules.is_dir():
        raise RuntimeError(
            f"frontend/node_modules not found at {node_modules}. "
            "Run 'cd frontend && npm ci' (or 'npm install') first."
        )

    if mode == "preview":
        ensure_frontend_built(frontend_dir)

    port = allocate_free_port("127.0.0.1")
    url = f"http://127.0.0.1:{port}"
    vite_bin = frontend_dir / "node_modules" / ".bin" / "vite"

    if mode == "preview":
        if vite_bin.is_file() and os.access(vite_bin, os.X_OK):
            cmd = [str(vite_bin), "preview", "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
        else:
            cmd = ["npx", "--no-install", "vite", "preview", "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    elif mode == "dev":
        cmd = ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    else:
        assert_never(mode)

    proc: subprocess.Popen[bytes] | None = None
    log_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f"caspar_vite_{mode}_", suffix=".log", delete=False) as tmp:
            log_path = Path(tmp.name)
            proc = subprocess.Popen(
                cmd,
                cwd=str(frontend_dir),
                stdout=tmp,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        wait_for_http_200(url + "/", timeout=timeout, proc=proc, log_file=log_path)
        yield url
    finally:
        if proc is not None:
            terminate_process_group(proc)
        if log_path is not None:
            with suppress(OSError):
                log_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Browser health listeners & assertions
# ---------------------------------------------------------------------------


def attach_health_listeners(page: Page, base_url: str) -> BrowserHealth:
    """Attach strict pageerror, console.error, and local HTTP >= 400 listeners to ``page``."""
    health: BrowserHealth = {
        "page_errors": [],
        "console_errors": [],
        "http_errors": [],
    }
    normalized_base = base_url.rstrip("/")

    def _on_pageerror(exc: Error) -> None:
        assert_type(exc.message, str)
        health["page_errors"].append(str(exc))

    def _on_console(msg: ConsoleMessage) -> None:
        if msg.type == "error":
            loc = msg.location
            url_part = assert_type(loc["url"], str)
            line_part = assert_type(loc["lineNumber"], int)
            text = assert_type(msg.text, str)
            health["console_errors"].append(f"[{url_part}:{line_part}] {text}")

    def _on_response(res: Response) -> None:
        res_url = assert_type(res.url, str)
        status = assert_type(res.status, int)
        is_local = (
            res_url == normalized_base
            or res_url.startswith(normalized_base + "/")
            or res_url.startswith(normalized_base + "?")
        )
        if is_local and status >= 400:
            health["http_errors"].append(f"HTTP {status} {res_url}")

    page.on("pageerror", _on_pageerror)
    page.on("console", _on_console)
    page.on("response", _on_response)
    return assert_type(health, BrowserHealth)


def assert_browser_health(health: BrowserHealth, label: str = "browser") -> None:
    """Fail with a clear diagnostic report if any uncaught error or HTTP >= 400 occurred."""
    problems: list[str] = []
    if health["page_errors"]:
        problems.append("Uncaught page errors:\n  - " + "\n  - ".join(health["page_errors"]))
    if health["console_errors"]:
        problems.append("Console errors:\n  - " + "\n  - ".join(health["console_errors"]))
    if health["http_errors"]:
        problems.append("Local HTTP >= 400 responses:\n  - " + "\n  - ".join(health["http_errors"]))
    if problems:
        raise AssertionError(f"Browser health check failed ({label}):\n" + "\n".join(problems))


# ---------------------------------------------------------------------------
# Opaque-box UI helpers
# ---------------------------------------------------------------------------


def navigate_to(page: Page, tab_id: TabId) -> None:
    """Navigate to one of Caspar's 6 top-level tabs on desktop or mobile viewports."""
    expected_title = tab_title(tab_id)

    desktop_btn = page.locator(f"#nav-{tab_id}")
    if desktop_btn.is_visible():
        desktop_btn.click()
    else:
        mobile_select = page.get_by_label("Navigate pages")
        expect(mobile_select).to_be_visible()
        mobile_select.select_option(tab_id)

    expect(page.get_by_role("heading", level=1)).to_have_text(expected_title)


def select_member_filter(page: Page, label: MemberFilterLabel) -> None:
    """Select a member pill in ``MemberFilterBar`` and wait for active ARIA state."""
    tablist = page.get_by_role("tablist", name="Filter by household member")
    tab = tablist.get_by_role("tab", name=label, exact=True)
    tab.click()
    expect(tab).to_have_attribute("aria-selected", "true")


def wait_for_toast(page: Page, contains: str | None = None, timeout: float = 5000) -> str:
    """Wait for a visible status toast (optionally matching ``contains``) and return its text."""
    toast = page.get_by_role("status")
    expect(toast).to_be_visible(timeout=timeout)
    if contains is not None:
        expect(toast).to_contain_text(contains, timeout=timeout)
    return toast.inner_text().strip()


def wait_for_modal(page: Page, heading: str | None = None, timeout: float = 5000) -> Locator:
    """Wait for a visible modal dialog, optionally scoped by its heading text."""
    dialog = page.get_by_role("dialog")
    if heading is not None:
        dialog = dialog.filter(has=page.get_by_role("heading", name=heading))
    expect(dialog).to_be_visible(timeout=timeout)
    return dialog


def close_modal(dialog: Locator) -> None:
    """Close a modal dialog via its accessible Close button or icon ghost button."""
    close_btn = (
        dialog.get_by_role("button", name=re.compile(r"close", re.I))
        .or_(dialog.locator("button.btn-ghost").first)
        .first
    )
    close_btn.click()
    expect(dialog).to_be_hidden()


def wait_for_drawer(page: Page, heading: str | None = None, timeout: float = 5000) -> Locator:
    """Wait for the CategoryEvidenceDrawer slide-over to appear and return its locator."""
    drawer = page.locator("aside.drawer, [role='dialog'].drawer")
    if heading is not None:
        drawer = drawer.filter(has=page.get_by_role("heading", name=heading))
    expect(drawer.first).to_be_visible(timeout=timeout)
    return drawer.first


def close_drawer(page: Page) -> None:
    """Close the open CategoryEvidenceDrawer and wait for it to disappear."""
    page.get_by_role("button", name="Close drawer").click()
    expect(page.locator("aside.drawer, [role='dialog'].drawer")).to_have_count(0)


def get_kpi_card(page: Page, title_pattern: str | re.Pattern[str]) -> Locator:
    """Return a KPI card inside the top 4-card KPI strip matching ``title_pattern``."""
    return page.locator(".grid-4 .card", has_text=title_pattern).first


def get_kpi_text(page: Page, title_pattern: str | re.Pattern[str]) -> str:
    """Read the primary text from a KPI card's ``.kpi-value`` or ``.kpi-value-sm`` element."""
    card = get_kpi_card(page, title_pattern)
    expect(card).to_be_visible()
    return card.locator(".kpi-value, .kpi-value-sm").first.inner_text()


def get_kpi_value(page: Page, title_pattern: str | re.Pattern[str]) -> float:
    """Parse the primary numeric value from a KPI card's ``.kpi-value`` or ``.kpi-value-sm`` element."""
    return parse_money(get_kpi_text(page, title_pattern))


def get_toggle_control(page: Page, label_pattern: str | re.Pattern[str]) -> Locator:
    """Locate an accessible switch or checkbox control by its accessible name."""
    pat = re.compile(label_pattern, re.I) if isinstance(label_pattern, str) else label_pattern
    return page.get_by_role("switch", name=pat).or_(page.get_by_role("checkbox", name=pat)).first


def get_toggle_label(page: Page, label_pattern: str | re.Pattern[str]) -> Locator:
    """Locate the visible label or switch control matching ``label_pattern``."""
    pat = re.compile(label_pattern, re.I) if isinstance(label_pattern, str) else label_pattern
    return page.locator("label", has_text=pat).or_(page.get_by_role("switch", name=pat)).first


def is_toggle_on(control: Locator) -> bool:
    """Check whether a switch or checkbox control is currently active/checked."""
    aria_checked = control.get_attribute("aria-checked")
    if aria_checked is not None:
        return aria_checked.lower() == "true"
    return control.is_checked()


def set_native_currency_toggle(page: Page, desired_on: bool) -> None:
    """Ensure ``Show native currency`` on Net Worth & Holdings matches ``desired_on``."""
    accounts_card = page.locator(".card").filter(
        has=page.get_by_role("heading", name="Accounts & Balance Sheet")
    )
    native_header = accounts_card.get_by_role("columnheader", name="Native Balance")
    currently_on = native_header.count() > 0
    if currently_on != desired_on:
        get_toggle_label(page, "Show native currency").click()
    if desired_on:
        expect(native_header).to_have_count(1)
    else:
        expect(native_header).to_have_count(0)


def set_one_off_toggle(page: Page, desired_on: bool) -> None:
    """Ensure ``Include One-Off Events`` on Cash Flow & Behavior matches ``desired_on``."""
    legend_indicator = page.get_by_text("Includes One-Off Events", exact=True)
    currently_on = legend_indicator.is_visible()
    if currently_on != desired_on:
        get_toggle_label(page, "Include One-Off Events").click()
    if desired_on:
        expect(legend_indicator).to_be_visible()
    else:
        expect(legend_indicator).to_be_hidden()


def find_evidence_card(drawer: Locator, merchant: str) -> Locator:
    """Locate the innermost transaction evidence card for ``merchant`` inside ``drawer``."""
    return (
        drawer.locator("div")
        .filter(has_text=merchant)
        .filter(has=drawer.page.get_by_role("button", name=re.compile(r"^(Override|Cancel)$")))
        .last
    )


def switch_base_currency(page: Page, currency: CurrencyCode) -> None:
    """Switch reporting base currency on Models & Settings and confirm the toast."""
    assert_type(currency_symbol(currency), str)
    if page.get_by_role("heading", level=1).inner_text().strip() != tab_title("settings"):
        navigate_to(page, "settings")
    fx_card = page.locator(".card").filter(
        has=page.get_by_role("heading", name="Household Reporting Currency")
    )
    btn = fx_card.locator(".segmented").get_by_role("button", name=currency, exact=True)
    btn.click()
    wait_for_toast(page, f"switched to {currency}")


def update_fx_rate(
    page: Page,
    pair_label: str,
    new_rate: str,
    expect_success: bool = True,
) -> Locator:
    """Fill and submit an FX rate row on Models & Settings and return the row locator."""
    if page.get_by_role("heading", level=1).inner_text().strip() != tab_title("settings"):
        navigate_to(page, "settings")
    fx_card = page.locator(".card").filter(
        has=page.get_by_role("heading", name="Household Reporting Currency")
    )
    row = fx_card.locator("tbody tr", has_text=pair_label)
    expect(row).to_be_visible()
    row.get_by_role("spinbutton").fill(new_rate)
    row.get_by_role("button", name="Update").click()
    if expect_success:
        wait_for_toast(page, "Updated FX rate")
    return row


def ingest_sample_statement(
    page: Page,
    sample_pattern: str | re.Pattern[str],
    click_review: bool = False,
    timeout: float = 15000,
) -> Locator:
    """Open UploadStatementModal, run a simulated sample statement, and finish or jump to Queue."""
    page.locator("#btn-upload-statement").click()
    dialog = wait_for_modal(page, "Ingest Periodic Statement")
    pat = re.compile(sample_pattern, re.I) if isinstance(sample_pattern, str) else sample_pattern
    dialog.get_by_role("button", name=pat).click()
    dialog.get_by_role("button", name="Run Simulated Ingest").click()

    done_btn = dialog.get_by_role("button", name="Done")
    review_btn = dialog.get_by_role("button", name="Review New Confirmation")
    expect(done_btn.or_(review_btn).first).to_be_visible(timeout=timeout)

    if click_review:
        review_btn.click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_role("heading", level=1)).to_have_text(tab_title("queue"))
    else:
        done_btn.click()
        expect(dialog).to_be_hidden()
    return dialog
