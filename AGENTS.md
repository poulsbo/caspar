# Caspar — Engineering & Agent Workflow Guide

> **Role:** How Caspar is built and maintained. **Behavioral Source of Truth:** [`SPEC.md`](SPEC.md). **Privacy & PII Policy:** [`PRIVACY.md`](PRIVACY.md).

## 1. Spec-First Workflow

1. **Edit `SPEC.md` first:** Make every behavioral change, CLI option, data-contract tweak, or mathematical rule change in [`SPEC.md`](SPEC.md) first, then propagate it faithfully to `src/` and `tests/`. Keep unimplemented ideas in [`TODO.md`](TODO.md) until their implementation milestone; if a planned section must land in [`SPEC.md`](SPEC.md) ahead of code, label it explicitly as *Planned / Not yet implemented* until shipped and tested.
2. **Keep `SPEC.md` strictly behavioral:** Never put internal module layouts, class hierarchies, function/method names, SQL DDL, or third-party library choices in `SPEC.md`.
3. **Keep companion docs synced and orthogonal:** Update [`PRIVACY.md`](PRIVACY.md) when PII threat models, risk classifications, or privacy guardrails change; update [`.agents/skills/caspar-ops/SKILL.md`](.agents/skills/caspar-ops/SKILL.md) when operational workflows or CLI usage change; update [`README.md`](README.md) only when public CLI commands or the top-level workflow change; and update [`TESTING.md`](TESTING.md) briefly when behavioral tests change. Never run cloud coding agents against live household data (use synthetic repo fixtures only, with `Enable Telemetry = OFF` and `Deny` rules per [`PRIVACY.md`](PRIVACY.md)).

## 2. Coding Standards

- **Simplicity over indirection:** Choose the simplest implementation that satisfies `SPEC.md`. Avoid speculative hooks, plugin frameworks, single-implementation mirror interfaces (`IFoo`/`FooImpl`), and single-use pass-through wrappers or aliases. Extract helpers, small typed structs, or narrow `Protocol` seams only when they clarify non-trivial logic or decouple a real dependency. Keep CLI dispatch thin (`run_cli` delegates each command to a cohesive `_cmd_<name>` handler) and resolve branch-specific inputs before calling shared constructors once rather than duplicating tail logic per branch.
- **Reuse existing primitives and domain workflows:** Prefer standard-library modules and existing repository helpers over hand-rolling low-level utilities (file I/O, caching, locking, retries). When a second feature needs an existing domain pipeline (record construction, path/integrity checks, config save-validate-rollback, AI bundle export, transfer/payment persistence) or a variant of an existing Pydantic model, extract a shared helper or model base in the lowest acyclic module rather than copy-pasting.
- **Use parsers and parameterized APIs for structured formats:** Never extract or escape structured formats (JSON, YAML, CSV, SQL, HTML, URLs) with regexes or chained `.replace()` calls—use dedicated parsers, encoders, and parameterized queries. Pass structured objects downstream instead of re-parsing serialized text.
- **Parse once at boundaries & audit sibling consumers:** Validate untrusted inputs and isolate untyped third-party libraries (e.g., PDF parsers) once at system boundaries into strict domain types. Do not re-check invariants inside internal code that static types or local construction already guarantee. Whenever adding a persisted column, config field, or shared CLI flag, audit sibling consumers (`validate_workspace`, `export_csv`, `backtest`, `scan`/`ingest`, and CLI argument validation) so validation, backup export, replay, and exit codes stay consistent.
- **Delete transitive dead code:** After any refactor, trace callers, setup code, and tests to remove unused helpers, stale parameters, compatibility shims, and obsolete wiring tests.
- **Exact financial arithmetic:** All monetary amounts, share quantities, unit prices, ownership weights, and FX rates MUST use exact `Decimal`—never `float`.
- **Documentation integrity:** Preserve unrelated existing comments and docstrings unless asked otherwise.

## 3. Toolchain & Type Safety

- **Environment:** Python 3.12+, managed exclusively with `uv` (`pyproject.toml` + `uv.lock`).
- **Strict static typing:** `mypy` (strict mode + `pydantic.mypy`, configured in `pyproject.toml`) is authoritative. Use standard typing PEPs (484, 585, 604, 695, 735) for drop-in checker portability, `typing.assert_never` for closed-domain exhaustiveness, and `typing.assert_type` at critical boundary decoding or reconciliation outputs.
- **Zero escape hatches:** `src/` MUST contain **0** explicit `Any`, **0** unchecked `cast()`, and **0** inline `# type: ignore` or `# noqa` suppressions.
- **Typed structures over dict side channels:** Do not pass untyped `dict` side channels (`extra: dict[str, object]`, `metadata: dict[str, str]`) or `(value, stats_dict)` tuples to avoid updating a signature; extend the existing type or add a small typed structure (`dataclass`, `NamedTuple`, `TypedDict`, or Pydantic model). Dynamic pass-through maps (e.g., arbitrary key-value labels or opaque JSON) are the only exception.

## 4. Behavioral Testing

- **Public CLI scope:** Keep the suite minimal and behavioral—exercise the public CLI entrypoint against isolated temporary workspaces and real YAML/SQLite files ([`tests/test_cli_flows.py`](tests/test_cli_flows.py)).
- **Assert exact contracts, not weak negatives or error prose:** Assert exact expected outputs or state rather than weak checks (`!= wrong`, `is not None`). Do not test type-impossible inputs on statically typed internals or regex-match free-form error messages unless the wording is part of `SPEC.md`. *Exceptions:* documented boundary error types/codes, skipped side effects, PII/secret redaction (`secret not in output`), and past bug regressions.
- **Test observable behavior, not implementation steps:** Do not couple tests to internal helpers, call sequences, timing values, or incidental log lines; assert logs or diagnostics only when explicitly required by `SPEC.md`.

## 5. Verification Gates

All four checks MUST pass with zero errors and zero warnings before committing or pushing:

```bash
uv run ruff format --check src/ tests/
uv run ruff check src/ tests/
uv run mypy src tests
uv run pytest -v
```
