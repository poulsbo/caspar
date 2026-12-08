"""Mandatory, non-switchable two-pass PII redaction, redaction maps, and AI bundle I/O."""

from __future__ import annotations

import json
import re
import uuid
import zipfile
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, assert_type

from pydantic import Field

from caspar.models import Account, CasparError, StrictModel, WorkspaceConfig, utc_now

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from caspar.models import AiJobType

SCHEMA_VERSION: Final[str] = "1.0"
_JSON_FENCE_RE: Final[re.Pattern[str]] = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_EMAIL_RE: Final[re.Pattern[str]] = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\d)"
)
_MASKED_OR_LONG_NUM_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:(?:\*{2,}|[Xx]{2,})[-\s]?\d{4}\b|(?<![\$€£\.])\b\d{6,}\b(?!\.\d)|\b\d{3}-\d{2}-\d{4}\b)"
)


@dataclass(frozen=True, slots=True)
class ExportedJobInfo:
    job_id: str
    job_type: AiJobType
    output_path: Path | None
    item_count: int


class PairedInputRecord(StrictModel):
    """Typed local metadata linking a pair_id to its on-disk inputs and profiles."""

    account_id: str = Field(min_length=1)
    pdf_path: str = Field(min_length=1)
    csv_path: str | None = None
    positions_csv_path: str | None = None
    activity_csv_path: str | None = None
    csv_profile_id: str | None = None
    positions_profile_id: str | None = None
    activity_profile_id: str | None = None


class RedactionMap(StrictModel):
    """Single-use local redaction map persisted strictly in ai_jobs/.redaction_maps/<job_id>.json."""

    job_id: str = Field(min_length=1)
    job_type: str = Field(min_length=1)
    members: dict[str, str] = Field(default_factory=dict)  # token -> member_id
    member_names: dict[str, str] = Field(default_factory=dict)  # token -> real name
    accounts: dict[str, str] = Field(default_factory=dict)  # token -> account_id
    account_names: dict[str, str] = Field(default_factory=dict)  # token -> real account name
    assets: dict[str, str] = Field(default_factory=dict)  # token -> virtual asset entry_id
    asset_names: dict[str, str] = Field(default_factory=dict)  # token -> real asset name
    liabilities: dict[str, str] = Field(default_factory=dict)  # token -> virtual liab entry_id
    liability_names: dict[str, str] = Field(default_factory=dict)  # token -> real liab name
    transactions: dict[str, str] = Field(default_factory=dict)  # token -> txn_id
    rules: dict[str, str] = Field(default_factory=dict)  # token -> rule_id
    events: dict[str, str] = Field(default_factory=dict)  # token -> event_id
    event_titles: dict[str, str] = Field(default_factory=dict)  # token -> real event title
    statements: dict[str, str] = Field(default_factory=dict)  # token -> statement_id
    reconcile_items: dict[str, str] = Field(default_factory=dict)  # token -> line/holding key
    emails: dict[str, str] = Field(default_factory=dict)  # EMAIL_01 -> raw email
    phones: dict[str, str] = Field(default_factory=dict)  # PHONE_01 -> raw phone
    nums: dict[str, str] = Field(default_factory=dict)  # NUM_01 -> raw numeral
    file_hashes: dict[str, str] = Field(default_factory=dict)  # alias -> sha256
    pdf_grounding_numbers: dict[str, list[str]] = Field(default_factory=dict)  # pair/alias -> numbers
    pdf_grounding_dates: dict[str, list[str]] = Field(default_factory=dict)  # pair/alias -> ISO dates
    paired_inputs: dict[str, PairedInputRecord] = Field(default_factory=dict)  # pair_id -> paths/profiles
    pending_new_account: Account | None = None
    applied: bool = False


class JobRedactor:
    """Two-pass deterministic per-job redactor (Pass 1: known entities; Pass 2: free-text PII)."""

    def __init__(
        self,
        job_id: str,
        job_type: str,
        config: WorkspaceConfig,
        *,
        extra_accounts: Sequence[Account] = (),
    ) -> None:
        self.job_id = job_id
        self.job_type = job_type
        self._config = config
        self._extra_accounts = list(extra_accounts)

        self._member_to_tok: dict[str, str] = {}
        self._tok_to_member: dict[str, str] = {}
        self._tok_to_member_name: dict[str, str] = {}

        self._account_to_tok: dict[str, str] = {}
        self._tok_to_account: dict[str, str] = {}
        self._tok_to_account_name: dict[str, str] = {}

        self._asset_to_tok: dict[str, str] = {}
        self._tok_to_asset: dict[str, str] = {}
        self._tok_to_asset_name: dict[str, str] = {}

        self._liab_to_tok: dict[str, str] = {}
        self._tok_to_liab: dict[str, str] = {}
        self._tok_to_liab_name: dict[str, str] = {}

        self._txn_to_tok: dict[str, str] = {}
        self._tok_to_txn: dict[str, str] = {}

        self._rule_to_tok: dict[str, str] = {}
        self._tok_to_rule: dict[str, str] = {}

        self._event_to_tok: dict[str, str] = {}
        self._tok_to_event: dict[str, str] = {}
        self._tok_to_event_title: dict[str, str] = {}

        self._stmt_to_tok: dict[str, str] = {}
        self._tok_to_stmt: dict[str, str] = {}

        self._reconcile_items: dict[str, str] = {}
        self._file_hashes: dict[str, str] = {}
        self._pdf_grounding_numbers: dict[str, list[str]] = {}
        self._pdf_grounding_dates: dict[str, list[str]] = {}
        self._paired_inputs: dict[str, PairedInputRecord] = {}
        self._pending_new_account: Account | None = None

        self._email_to_tok: dict[str, str] = {}
        self._tok_to_email: dict[str, str] = {}
        self._phone_to_tok: dict[str, str] = {}
        self._tok_to_phone: dict[str, str] = {}
        self._num_to_tok: dict[str, str] = {}
        self._tok_to_num: dict[str, str] = {}

        # Pass-1 literal replacements (longest-first to avoid partial overlaps)
        self._known_replacements: list[tuple[re.Pattern[str], str]] = []
        self._init_configured_entities()

    def _init_configured_entities(self) -> None:
        raw_pairs: list[tuple[str, str, bool]] = []  # (literal, token, word_boundary)
        regex_pairs: list[tuple[int, str, str]] = []  # (sort_len, raw_regex, token)

        for idx, member in enumerate(sorted(self._config.household.members, key=lambda m: m.member_id), start=1):
            tok = f"MEMBER_{idx:02d}"
            self._member_to_tok[member.member_id] = tok
            self._tok_to_member[tok] = member.member_id
            self._tok_to_member_name[tok] = member.name
            raw_pairs.append((member.name, tok, True))
            parts = member.name.split()
            if len(parts) >= 2:
                mid_pat = rf"\b{re.escape(parts[0])}(?:\s+[A-Za-z][A-Za-z'\-]*\.?)?\s+{re.escape(parts[-1])}\b"
                regex_pairs.append((len(member.name) + 2, mid_pat, tok))
            if len(member.member_id) >= 3:
                raw_pairs.append((member.member_id, tok, True))

        all_accounts = [*self._config.accounts.accounts, *self._extra_accounts]
        type_counters: dict[str, int] = {}
        for acct in sorted(all_accounts, key=lambda a: a.account_id):
            t_key = acct.type.value.upper()
            type_counters[t_key] = type_counters.get(t_key, 0) + 1
            tok = f"ACCT_{t_key}_{type_counters[t_key]:02d}"
            self._account_to_tok[acct.account_id] = tok
            self._tok_to_account[tok] = acct.account_id
            self._tok_to_account_name[tok] = acct.name
            raw_pairs.append((acct.name, tok, True))
            raw_pairs.append((acct.institution, tok, True))
            raw_pairs.append((acct.account_id, tok, True))
            for ident in acct.account_identifiers:
                cleaned_id = ident.strip()
                if cleaned_id:
                    raw_pairs.append((cleaned_id, tok, False))
                    stripped_id = re.sub(r"[-\s]+", "", cleaned_id)
                    if len(stripped_id) >= 6:
                        flex_pat = r"[-\s]?".join(re.escape(ch) for ch in stripped_id)
                        regex_pairs.append((len(cleaned_id) + 2, flex_pat, tok))

        for idx, asset in enumerate(sorted(self._config.assets_liabilities.assets, key=lambda a: a.entry_id), start=1):
            tok = f"ASSET_{idx:02d}"
            self._asset_to_tok[asset.entry_id] = tok
            self._tok_to_asset[tok] = asset.entry_id
            self._tok_to_asset_name[tok] = asset.name
            raw_pairs.append((asset.name, tok, True))
            raw_pairs.append((asset.entry_id, tok, True))

        for idx, liab in enumerate(
            sorted(self._config.assets_liabilities.liabilities, key=lambda x: x.entry_id), start=1
        ):
            tok = f"LIABILITY_{idx:02d}"
            self._liab_to_tok[liab.entry_id] = tok
            self._tok_to_liab[tok] = liab.entry_id
            self._tok_to_liab_name[tok] = liab.name
            raw_pairs.append((liab.name, tok, True))
            raw_pairs.append((liab.entry_id, tok, True))

        for idx, rule in enumerate(sorted(self._config.rules.rules, key=lambda r: r.rule_id), start=1):
            tok = f"RULE_{idx:03d}"
            self._rule_to_tok[rule.rule_id] = tok
            self._tok_to_rule[tok] = rule.rule_id

        for idx, event in enumerate(sorted(self._config.life_events.life_events, key=lambda e: e.event_id), start=1):
            tok = f"EVENT_{idx:03d}"
            self._event_to_tok[event.event_id] = tok
            self._tok_to_event[tok] = event.event_id
            self._tok_to_event_title[tok] = event.title

        # Deduplicate & sort longest-first so "Chase Sapphire Reserve" matches before "Chase"
        compiled_entries: list[tuple[int, re.Pattern[str], str]] = []
        seen_regex: set[str] = set()
        for sort_len, raw_pat, tok in regex_pairs:
            if raw_pat in seen_regex:
                continue
            seen_regex.add(raw_pat)
            compiled_entries.append((sort_len, re.compile(raw_pat, re.IGNORECASE), tok))

        seen: set[tuple[str, bool]] = set()
        for literal, tok, use_boundary in raw_pairs:
            norm = literal.lower()
            if not norm or (norm, use_boundary) in seen:
                continue
            seen.add((norm, use_boundary))
            escaped = re.escape(literal)
            pat = rf"\b{escaped}\b" if use_boundary else escaped
            compiled_entries.append((len(literal), re.compile(pat, re.IGNORECASE), tok))

        compiled_entries.sort(key=lambda item: item[0], reverse=True)
        self._known_replacements = [(rx, tok) for _, rx, tok in compiled_entries]

    def member_token(self, member_id: str) -> str:
        if member_id not in self._member_to_tok:
            raise CasparError(f"Unknown member_id for redaction: {member_id!r}")
        return self._member_to_tok[member_id]

    def account_token(self, account_id: str) -> str:
        if account_id not in self._account_to_tok:
            raise CasparError(f"Unknown account_id for redaction: {account_id!r}")
        return self._account_to_tok[account_id]

    def asset_token(self, entry_id: str) -> str:
        if entry_id not in self._asset_to_tok:
            raise CasparError(f"Unknown virtual asset entry_id for redaction: {entry_id!r}")
        return self._asset_to_tok[entry_id]

    def liability_token(self, entry_id: str) -> str:
        if entry_id not in self._liab_to_tok:
            raise CasparError(f"Unknown virtual liability entry_id for redaction: {entry_id!r}")
        return self._liab_to_tok[entry_id]

    def rule_token(self, rule_id: str) -> str:
        if rule_id not in self._rule_to_tok:
            raise CasparError(f"Unknown rule_id for redaction: {rule_id!r}")
        return self._rule_to_tok[rule_id]

    def event_token(self, event_id: str) -> str:
        if event_id not in self._event_to_tok:
            raise CasparError(f"Unknown event_id for redaction: {event_id!r}")
        return self._event_to_tok[event_id]

    def register_transaction(self, txn_id: str) -> str:
        existing = self._txn_to_tok.get(txn_id)
        if existing is not None:
            return existing
        tok = f"TXN_{len(self._txn_to_tok) + 1:06d}"
        self._txn_to_tok[txn_id] = tok
        self._tok_to_txn[tok] = txn_id
        return tok

    def register_statement(self, statement_id: str) -> str:
        existing = self._stmt_to_tok.get(statement_id)
        if existing is not None:
            return existing
        tok = f"STMT_{len(self._stmt_to_tok) + 1:02d}"
        self._stmt_to_tok[statement_id] = tok
        self._tok_to_stmt[tok] = statement_id
        return tok

    def register_reconcile_item(self, token: str, target_key: str) -> None:
        self._reconcile_items[token] = target_key

    def register_file_hash(self, alias: str, sha256: str) -> None:
        self._file_hashes[alias] = sha256

    def register_pdf_grounding(
        self,
        key: str,
        numbers: Sequence[str],
        dates: Sequence[str],
    ) -> None:
        self._pdf_grounding_numbers[key] = list(numbers)
        self._pdf_grounding_dates[key] = list(dates)

    def register_paired_input(self, pair_id: str, paired_input: PairedInputRecord) -> None:
        self._paired_inputs[pair_id] = paired_input

    def set_pending_new_account(self, account: Account) -> None:
        self._pending_new_account = account

    def redact_text(self, text: str) -> str:
        """Apply Pass 1 (known configured entities) then Pass 2 (unrecognized PII patterns)."""
        out = text
        # Pass 1: known entities -> structured tokens
        for pattern, token in self._known_replacements:
            out = pattern.sub(token, out)

        # Pass 2: unrecognized emails, phones, and account-like/ID numerals -> numbered tokens
        def _sub_email(match: re.Match[str]) -> str:
            raw = match.group(0)
            key = raw.lower()
            tok = self._email_to_tok.get(key)
            if tok is None:
                tok = f"EMAIL_{len(self._email_to_tok) + 1:02d}"
                self._email_to_tok[key] = tok
                self._tok_to_email[tok] = raw
            return tok

        def _sub_phone(match: re.Match[str]) -> str:
            raw = match.group(0)
            key = re.sub(r"\D", "", raw)
            tok = self._phone_to_tok.get(key)
            if tok is None:
                tok = f"PHONE_{len(self._phone_to_tok) + 1:02d}"
                self._phone_to_tok[key] = tok
                self._tok_to_phone[tok] = raw
            return tok

        def _sub_num(match: re.Match[str]) -> str:
            raw = match.group(0)
            tok = self._num_to_tok.get(raw)
            if tok is None:
                tok = f"NUM_{len(self._num_to_tok) + 1:02d}"
                self._num_to_tok[raw] = tok
                self._tok_to_num[tok] = raw
            return tok

        out = _EMAIL_RE.sub(_sub_email, out)
        out = _PHONE_RE.sub(_sub_phone, out)
        out = _MASKED_OR_LONG_NUM_RE.sub(_sub_num, out)
        return out

    def build_map(self) -> RedactionMap:
        return RedactionMap(
            job_id=self.job_id,
            job_type=self.job_type,
            members=dict(self._tok_to_member),
            member_names=dict(self._tok_to_member_name),
            accounts=dict(self._tok_to_account),
            account_names=dict(self._tok_to_account_name),
            assets=dict(self._tok_to_asset),
            asset_names=dict(self._tok_to_asset_name),
            liabilities=dict(self._tok_to_liab),
            liability_names=dict(self._tok_to_liab_name),
            transactions=dict(self._tok_to_txn),
            rules=dict(self._tok_to_rule),
            events=dict(self._tok_to_event),
            event_titles=dict(self._tok_to_event_title),
            statements=dict(self._tok_to_stmt),
            reconcile_items=dict(self._reconcile_items),
            emails=dict(self._tok_to_email),
            phones=dict(self._tok_to_phone),
            nums=dict(self._tok_to_num),
            file_hashes=dict(self._file_hashes),
            pdf_grounding_numbers={k: list(v) for k, v in self._pdf_grounding_numbers.items()},
            pdf_grounding_dates={k: list(v) for k, v in self._pdf_grounding_dates.items()},
            paired_inputs=dict(self._paired_inputs),
            pending_new_account=self._pending_new_account,
            applied=False,
        )


def redaction_map_path(data_dir: Path, job_id: str) -> Path:
    return data_dir / "ai_jobs" / ".redaction_maps" / f"{job_id}.json"


def save_redaction_map(data_dir: Path, redaction_map: RedactionMap) -> Path:
    path = redaction_map_path(data_dir, redaction_map.job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise CasparError(
            f"Refusing to overwrite existing redaction map for job_id {redaction_map.job_id!r}; "
            "redaction maps must never be reused across jobs."
        )
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(redaction_map.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tmp.replace(path)
    return path


def mark_redaction_map_applied(data_dir: Path, job_id: str) -> None:
    """Atomically mark a single-use redaction map as applied (used for config-only onboard jobs)."""
    rmap = load_redaction_map(data_dir, job_id)
    updated = rmap.model_copy(update={"applied": True})
    path = redaction_map_path(data_dir, job_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(updated.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    tmp.replace(path)


def load_redaction_map(data_dir: Path, job_id: str) -> RedactionMap:
    path = redaction_map_path(data_dir, job_id)
    if not path.exists():
        raise CasparError(
            f"No local redaction map found for job_id {job_id!r} at {path}. "
            "Only jobs exported from this workspace can be imported."
        )
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    parsed = RedactionMap.model_validate(raw)
    return assert_type(parsed, RedactionMap)


def detokenize_markdown(text: str, rmap: RedactionMap) -> str:
    """Resolve opaque tokens back to human-readable household names in imported narrative text."""
    replacements: list[tuple[str, str]] = []
    for tok, name in rmap.member_names.items():
        replacements.append((tok, name))
    for tok, name in rmap.account_names.items():
        replacements.append((tok, name))
    for tok, name in rmap.asset_names.items():
        replacements.append((tok, name))
    for tok, name in rmap.liability_names.items():
        replacements.append((tok, name))
    for tok, title in rmap.event_titles.items():
        replacements.append((tok, title))
    for tok, email in rmap.emails.items():
        replacements.append((tok, email))
    for tok, phone in rmap.phones.items():
        replacements.append((tok, phone))
    for tok, num in rmap.nums.items():
        replacements.append((tok, num))

    replacements.sort(key=lambda pair: len(pair[0]), reverse=True)
    result = text
    for tok, real in replacements:
        result = re.sub(rf"\b{re.escape(tok)}\b", real, result)
    return result


def resolve_member_tokens(
    tokens: Literal["shared"] | Sequence[str],
    rmap: RedactionMap,
) -> Literal["shared"] | list[str]:
    """Resolve 'shared' or a list of MEMBER_XX tokens strictly via rmap."""
    if tokens == "shared":
        return "shared"
    resolved: list[str] = []
    for tok in tokens:
        if tok not in rmap.members:
            raise CasparError(f"Unrecognized member token {tok!r} for job {rmap.job_id!r}")
        resolved.append(rmap.members[tok])
    if not resolved:
        raise CasparError("member_tokens list cannot be empty")
    return resolved


def new_job_id(prefix: str, month_tag: str | None = None) -> str:
    """Allocate a fresh, globally unique AI job ID."""
    tag = month_tag if month_tag is not None else utc_now().strftime("%Y-%m")
    return f"{tag}_{prefix}_{uuid.uuid4().hex[:8]}"


def write_ai_bundle(
    out_path: Path,
    bundle_format: Literal["zip", "md"],
    prompt_md: str,
    schema_obj: dict[str, object],
    payload_obj: dict[str, object],
) -> Path:
    """Atomically write an offline AI job bundle in Markdown or ZIP format."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    schema_text = json.dumps(schema_obj, indent=2, sort_keys=True)
    payload_text = json.dumps(payload_obj, indent=2, sort_keys=True)

    if bundle_format == "md":
        combined = (
            f"{prompt_md.rstrip()}\n\n"
            "---\n\n"
            "## Expected Output JSON Schema\n\n"
            f"```json\n{schema_text}\n```\n\n"
            "---\n\n"
            "## Redacted Input Payload\n\n"
            f"```json\n{payload_text}\n```\n"
        )
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(combined, encoding="utf-8")
        tmp.replace(out_path)
        return out_path

    tmp_zip = out_path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("PROMPT.md", prompt_md)
        zf.writestr("schema.json", schema_text)
        zf.writestr("payload.json", payload_text)
    tmp_zip.replace(out_path)
    return out_path


def extract_result_json(result_path: Path) -> dict[str, object]:
    """Read and parse the AI response JSON from a .json, .zip, or fenced .md/.txt file."""
    if not result_path.exists():
        raise CasparError(f"AI result file not found: {result_path}")
    suffix = result_path.suffix.lower()
    raw_text: str
    if suffix == ".zip":
        with zipfile.ZipFile(result_path, "r") as zf:
            candidates = [n for n in zf.namelist() if n.endswith("result.json")]
            if not candidates:
                candidates = [n for n in zf.namelist() if n.endswith(".json")]
            if not candidates:
                raise CasparError(f"No JSON result found inside zip: {result_path}")
            raw_text = zf.read(candidates[0]).decode("utf-8")
    else:
        content = result_path.read_text(encoding="utf-8").strip()
        if suffix in (".md", ".txt") and not content.startswith("{"):
            match = _JSON_FENCE_RE.search(content)
            if match is None:
                raise CasparError(
                    f"No fenced ```json code block found in {result_path}. "
                    "Ensure the AI output contains a valid JSON object."
                )
            raw_text = match.group(1).strip()
        else:
            raw_text = content

    try:
        parsed: object = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CasparError(f"Malformed JSON in {result_path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CasparError(f"Expected top-level JSON object in {result_path}")
    return {str(k): v for k, v in parsed.items()}
