"""Append-only durable operation log (ops_log.jsonl) and applied AI result archival."""

from __future__ import annotations

import functools
import importlib.metadata
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Final, assert_type

from pydantic import ValidationError as PydanticValidationError

from caspar.models import CasparError, LoggedInputFile, OperationLogEntry, utc_now, write_text_atomic
from caspar.reconcile import compute_file_sha256

if TYPE_CHECKING:
    from collections.abc import Sequence

OPS_LOG_FILENAME: Final[str] = "ops_log.jsonl"


@functools.lru_cache(maxsize=1)
def resolve_caspar_version() -> str:
    """Return installed Caspar package version string."""
    try:
        return importlib.metadata.version("caspar")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


@functools.lru_cache(maxsize=1)
def resolve_git_commit() -> str | None:
    """Read current Git HEAD short SHA from the repository if running from a checkout."""
    for parent in Path(__file__).resolve().parents:
        git_entry = parent / ".git"
        if not git_entry.exists():
            continue
        try:
            if git_entry.is_file():
                line = git_entry.read_text(encoding="utf-8").strip()
                if not line.startswith("gitdir:"):
                    return None
                git_dir = Path(line.split(":", 1)[1].strip())
                if not git_dir.is_absolute():
                    git_dir = (parent / git_dir).resolve()
            elif git_entry.is_dir():
                git_dir = git_entry
            else:
                continue

            head_file = git_dir / "HEAD"
            if not head_file.is_file():
                return None
            head_text = head_file.read_text(encoding="utf-8").strip()
            if not head_text.startswith("ref:"):
                return head_text[:12] if head_text else None
            ref_rel = head_text.split(":", 1)[1].strip()
            ref_file = git_dir / ref_rel
            if ref_file.is_file():
                sha = ref_file.read_text(encoding="utf-8").strip()
                return sha[:12] if sha else None
            packed_refs = git_dir / "packed-refs"
            if packed_refs.is_file():
                for raw_line in packed_refs.read_text(encoding="utf-8").splitlines():
                    stripped = raw_line.strip()
                    if not stripped or stripped[0] in ("#", "^"):
                        continue
                    parts = stripped.split(" ", 1)
                    if len(parts) == 2 and parts[1] == ref_rel:
                        return parts[0][:12]
        except OSError:
            return None
        return None
    return None


def save_applied_ai_result(
    data_dir: Path,
    job_id: str,
    raw_obj: dict[str, object],
) -> tuple[str, str]:
    """Atomically archive an applied AI result JSON under ai_jobs/applied/<job_id>.json."""
    rel_path = f"ai_jobs/applied/{job_id}.json"
    dest = data_dir / "ai_jobs" / "applied" / f"{job_id}.json"
    text = json.dumps(raw_obj, indent=2, sort_keys=True) + "\n"
    write_text_atomic(dest, text)
    return rel_path, compute_file_sha256(text.encode("utf-8"))


def append_operation_log(
    data_dir: Path,
    *,
    command: str,
    argv: Sequence[str],
    inputs: Sequence[LoggedInputFile] = (),
    statement_ids: Sequence[str] = (),
    job_id: str | None = None,
    applied_result_file: str | None = None,
    summary: str,
) -> OperationLogEntry:
    """Atomically append one validated JSONL record to <data_dir>/ops_log.jsonl."""
    now = utc_now()
    entry = OperationLogEntry(
        op_id=f"op-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}",
        timestamp=now,
        caspar_version=resolve_caspar_version(),
        git_commit=resolve_git_commit(),
        command=command,
        argv=list(argv),
        inputs=list(inputs),
        statement_ids=list(statement_ids),
        job_id=job_id,
        applied_result_file=applied_result_file,
        summary=summary,
    )
    log_path = data_dir / OPS_LOG_FILENAME
    existing_text = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
    if existing_text and not existing_text.endswith("\n"):
        existing_text += "\n"
    line = json.dumps(entry.model_dump(mode="json"), sort_keys=True) + "\n"
    write_text_atomic(log_path, existing_text + line)
    return entry


def read_operation_log(data_dir: Path) -> list[OperationLogEntry]:
    """Read and strictly validate every entry in <data_dir>/ops_log.jsonl."""
    log_path = data_dir / OPS_LOG_FILENAME
    if not log_path.exists():
        return []
    try:
        raw_lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CasparError(f"Failed reading {log_path}: {exc}") from exc

    entries: list[OperationLogEntry] = []
    for line_no, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            loaded: object = json.loads(stripped)
            entry = OperationLogEntry.model_validate(loaded)
        except (json.JSONDecodeError, PydanticValidationError) as exc:
            raise CasparError(f"Invalid entry at {OPS_LOG_FILENAME}:{line_no}: {exc}") from exc
        entries.append(assert_type(entry, OperationLogEntry))
    return entries
