# Caspar — Engineering & Agent Workflow Guide

> **Role:** Coding philosophy, workflow rules, and static verification gates (*how* Caspar is built and evolved).  
> **Behavioral Source of Truth:** [`SPEC.md`](SPEC.md) defines *what* Caspar does.

---

## 1. Spec-First Workflow

1. **Edit `SPEC.md` first:** Every behavioral change, new CLI option, data-contract tweak, or mathematical rule change MUST be made in [`SPEC.md`](SPEC.md) first, then propagated faithfully to `src/` and `tests/`.
2. **Keep `SPEC.md` strictly behavioral:** Do NOT put internal module layouts, class hierarchies, function/method names, internal SQL DDL, or third-party library choices in `SPEC.md`. The implementation should realize every idea in `SPEC.md` faithfully, while internal implementation details remain free to vary as long as `SPEC.md` is satisfied.
3. **Keep companion docs lean and synced:**
   - Update [`README.md`](README.md) only when public CLI commands or the top-level workflow change.
   - Update [`TESTING.md`](TESTING.md) briefly when behavioral tests are added or changed.

---

## 2. Coding Philosophy

- **Do not over-engineer:** Choose the simplest, clearest implementation that faithfully satisfies `SPEC.md`. Avoid speculative hooks, plugin frameworks, or abstractions for hypothetical future requirements.
- **Pragmatic code reuse:** Encapsulate logic into functions or classes **only** when the end result is genuinely cleaner and simpler. Avoid encapsulation, indirection, or wrapper layers for their own sake that increase structural complexity.
- **Exact financial arithmetic:** All monetary amounts, share quantities, unit prices, ownership weights, and FX rates MUST use exact fixed-point `Decimal` arithmetic—never binary `float`.
- **Documentation integrity:** Preserve existing comments and docstrings unrelated to your changes unless asked otherwise.

---

## 3. Toolchain, Type Safety & Static Gates

- **Runtime & Environment:** Python 3.12+, managed exclusively with **`uv`** (`pyproject.toml` + committed `uv.lock`).
- **Authoritative Static Type Checker:** **`mypy` in strict mode** (`strict = true`, `disallow_any_explicit = true`, `warn_unreachable = true`, `strict_equality = true`, plus `pydantic.mypy`).
  - Use **standard Python typing PEPs** (PEP 484, 585, 604, 695, 735) so other conformant checkers (`basedpyright`, `pyrefly`, `ty`) stay drop-in compatible.
  - Use `typing.assert_never` for closed-domain exhaustiveness checks and `typing.assert_type` at critical boundary decoding / reconciliation outputs.
- **Zero Escape Hatches:** `src/` MUST contain **0** explicit `Any`, **0** unchecked `cast()`, and **0** inline `# type: ignore` or `# noqa` suppressions. Isolate any untyped third-party parser library inside a thin boundary adapter that immediately validates parsed output into strict domain types.
- **Formatting & Linting:** `ruff format --check` and `ruff check` MUST pass with `0` errors and `0` warnings.

---

## 4. Minimal Behavioral Testing

- Keep the test suite intentionally **minimal and purely behavioral**—exercising the public CLI entrypoint against isolated temporary workspaces and real YAML/SQLite files ([`tests/test_cli_flows.py`](tests/test_cli_flows.py)).
- Avoid brittle "change-detection" unit tests coupled to internal helpers or implementation structure.

### Verification Commands (Must Pass Before Pushing)

```bash
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run mypy src tests
uv run pytest -v
```
