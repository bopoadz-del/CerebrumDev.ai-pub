"""Session ledger: the Floor chat model's validated history/rulings store.

Design: FLEET_OPS/DESIGN_MEMORY_03DEC.md (Floor-chat ledger), amended by the
00:49Z 4 Dec order:

- ``SessionState`` stays the authority for CURRENT intake/vertical/locale/
  build state. This ledger stores validated session history and rulings; it
  never overrides a live Store read and is never a second source of current
  truth.
- Scope is explicit per record: ``session``, ``account``, or ``platform``.
  Only an authorized owner/fleet-manager turn may write a platform-scoped
  ruling; an ordinary session writer is refused.
- Subject matching is by typed fields (``action``, ``decision``,
  ``notice_class``, ``store_read_outcome``, ``phase``) — never message
  wording, names, or case-specific strings.
- Writes happen from deterministic pipeline transitions (turn id +
  provenance); the chat model never authors records.
- Injection is hard-capped across all scopes together: 20 records / 4 KB,
  one-line summaries, a "you hold X of Y" line; stale records are excluded
  and counted.

Storage: one JSON file per (tenant, owner) scope file, atomic write
(temp file + ``os.replace``), optimistic concurrency via a ``revision``
counter, schema version checked at read, full-replace by id, soft delete.
No service.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1

KIND_SESSION_FACT = "session_fact"
KIND_USER_CORRECTION = "user_correction"
KIND_RULING = "ruling"
_KINDS = (KIND_SESSION_FACT, KIND_USER_CORRECTION, KIND_RULING)

SCOPE_SESSION = "session"
SCOPE_ACCOUNT = "account"
SCOPE_PLATFORM = "platform"
_SCOPES = (SCOPE_SESSION, SCOPE_ACCOUNT, SCOPE_PLATFORM)

# Typed subject fields the pipeline may match on. Anything else in a subject
# is refused: matching by wording/name/string is the hardwiring class this
# ledger exists to kill.
SUBJECT_FIELDS = (
    "action",
    "decision",
    "notice_class",
    "store_read_outcome",
    "phase",
)

MAX_INJECT_RECORDS = 20
MAX_INJECT_BYTES = 4096

_STATUS_ACTIVE = "active"
_STATUS_SUPERSEDED = "superseded"

_SAFE_PART = re.compile(r"[^A-Za-z0-9_.-]+")


class LedgerError(Exception):
    """Base class for ledger refusals."""


class LedgerWriteRefused(LedgerError):
    """A write failed validation; nothing was stored."""


class LedgerRevisionConflict(LedgerError):
    """The file changed between read and write; caller must re-read."""


class LedgerSchemaError(LedgerError):
    """The stored file's schema version is unknown to this reader."""


def _safe_part(value: str) -> str:
    cleaned = _SAFE_PART.sub("_", str(value or "").strip())
    if not cleaned:
        raise LedgerWriteRefused("empty tenant/session/account identifier")
    return cleaned


def _validate_subject(subject: Any) -> Dict[str, str]:
    if not isinstance(subject, dict) or not subject:
        raise LedgerWriteRefused("subject must be a non-empty typed mapping")
    out: Dict[str, str] = {}
    for key, value in subject.items():
        if key not in SUBJECT_FIELDS:
            raise LedgerWriteRefused(
                f"subject field {key!r} is not a typed field; "
                f"allowed: {', '.join(SUBJECT_FIELDS)}"
            )
        text = str(value or "").strip()
        if not text:
            raise LedgerWriteRefused(f"subject field {key!r} is empty")
        out[key] = text
    return out


@dataclass
class LedgerRecord:
    id: str
    kind: str
    scope: str
    subject: Dict[str, str]
    summary: str
    provenance: Dict[str, str]
    status: str = _STATUS_ACTIVE
    deleted: bool = False
    fingerprint: Optional[str] = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "scope": self.scope,
            "subject": dict(self.subject),
            "summary": self.summary,
            "provenance": dict(self.provenance),
            "status": self.status,
            "deleted": self.deleted,
            "fingerprint": self.fingerprint,
            "schema_version": self.schema_version,
        }

    @staticmethod
    def from_dict(raw: Dict[str, Any]) -> "LedgerRecord":
        version = int(raw.get("schema_version") or 0)
        if version != SCHEMA_VERSION:
            raise LedgerSchemaError(
                f"record schema_version {version} != {SCHEMA_VERSION}"
            )
        return LedgerRecord(
            id=str(raw["id"]),
            kind=str(raw["kind"]),
            scope=str(raw["scope"]),
            subject=dict(raw.get("subject") or {}),
            summary=str(raw.get("summary") or ""),
            provenance=dict(raw.get("provenance") or {}),
            status=str(raw.get("status") or _STATUS_ACTIVE),
            deleted=bool(raw.get("deleted") or False),
            fingerprint=raw.get("fingerprint"),
            schema_version=version,
        )


@dataclass
class _ScopeFile:
    revision: int = 0
    records: List[LedgerRecord] = field(default_factory=list)


class SessionLedger:
    """Validated session-history/rulings store for the Floor chat model.

    ``base_dir`` holds one JSON file per (tenant, owner) where owner is the
    session id for session scope and the account id for account scope.
    Platform-scope rulings live in a per-tenant file. Tenant isolation is by
    directory; session/account isolation is by file.
    """

    def __init__(self, base_dir: Path | str):
        self._base = Path(base_dir)

    # -- paths ---------------------------------------------------------
    def _dir(self, tenant: str) -> Path:
        return self._base / _safe_part(tenant)

    def _path(self, tenant: str, scope: str, owner: str) -> Path:
        if scope == SCOPE_PLATFORM:
            name = "_platform"
        else:
            name = _safe_part(owner)
        return self._dir(tenant) / f"{scope}__{name}.json"

    # -- file IO -------------------------------------------------------
    def _read_file(self, path: Path) -> _ScopeFile:
        if not path.is_file():
            return _ScopeFile()
        raw = json.loads(path.read_text(encoding="utf-8"))
        version = int(raw.get("schema_version") or 0)
        if version != SCHEMA_VERSION:
            raise LedgerSchemaError(
                f"ledger file schema_version {version} != {SCHEMA_VERSION}"
            )
        return _ScopeFile(
            revision=int(raw.get("revision") or 0),
            records=[LedgerRecord.from_dict(r) for r in raw.get("records") or []],
        )

    def _write_file(self, path: Path, state: _ScopeFile, expect_revision: int) -> None:
        current = self._read_file(path)
        if current.revision != expect_revision:
            raise LedgerRevisionConflict(
                f"{path.name}: expected revision {expect_revision}, "
                f"found {current.revision}"
            )
        state.revision = expect_revision + 1
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "revision": state.revision,
            "records": [r.to_dict() for r in state.records],
        }
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=1)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- writes --------------------------------------------------------
    def append(
        self,
        *,
        tenant: str,
        scope: str,
        owner: str,
        kind: str,
        subject: Dict[str, str],
        summary: str,
        turn_id: str,
        writer: str,
        authorized: bool = False,
        fingerprint: Optional[str] = None,
        replaces: Optional[str] = None,
    ) -> LedgerRecord:
        """Append a validated record. Full-replace by id via ``replaces``.

        ``writer`` names the deterministic pipeline transition that wrote the
        record (never the chat model). ``authorized`` must be True for a
        platform-scope ruling; an ordinary session writer is refused.
        """
        if kind not in _KINDS:
            raise LedgerWriteRefused(f"unknown record kind {kind!r}")
        if scope not in _SCOPES:
            raise LedgerWriteRefused(f"unknown record scope {scope!r}")
        if scope == SCOPE_PLATFORM and not authorized:
            raise LedgerWriteRefused(
                "platform-scope ruling requires an authorized owner/"
                "fleet-manager turn"
            )
        if not str(turn_id or "").strip():
            raise LedgerWriteRefused("turn_id is required (provenance)")
        if not str(writer or "").strip():
            raise LedgerWriteRefused("writer is required (provenance)")
        subject_clean = _validate_subject(subject)
        summary_text = " ".join(str(summary or "").split())
        if not summary_text:
            raise LedgerWriteRefused("summary is required")
        if kind == KIND_SESSION_FACT and scope != SCOPE_SESSION:
            raise LedgerWriteRefused("session facts are session-scoped")

        path = self._path(tenant, scope, owner)
        state = self._read_file(path)
        record = LedgerRecord(
            id=str(uuid.uuid4()),
            kind=kind,
            scope=scope,
            subject=subject_clean,
            summary=summary_text[:400],
            provenance={"turn_id": str(turn_id), "writer": str(writer)},
            fingerprint=fingerprint,
        )
        if replaces is not None:
            target = next(
                (r for r in state.records if r.id == replaces and not r.deleted),
                None,
            )
            if target is None:
                raise LedgerWriteRefused(
                    f"replace target {replaces!r} not found in this scope"
                )
            target.status = _STATUS_SUPERSEDED
            state.records.append(record)
        else:
            state.records.append(record)
        self._write_file(path, state, expect_revision=state.revision)
        return record

    def soft_delete(
        self, *, tenant: str, scope: str, owner: str, record_id: str
    ) -> None:
        path = self._path(tenant, scope, owner)
        state = self._read_file(path)
        target = next((r for r in state.records if r.id == record_id), None)
        if target is None:
            raise LedgerWriteRefused(f"record {record_id!r} not found")
        target.deleted = True
        self._write_file(path, state, expect_revision=state.revision)

    # -- reads ---------------------------------------------------------
    def _records_for(
        self, tenant: str, scope: str, owner: str
    ) -> List[LedgerRecord]:
        return self._read_file(self._path(tenant, scope, owner)).records

    def match(
        self,
        *,
        tenant: str,
        session_id: str,
        account_id: str,
        subject: Dict[str, str],
        live_fingerprints: Optional[Dict[str, str]] = None,
    ) -> Tuple[List[LedgerRecord], int]:
        """Active records relevant to the given typed subject.

        A record matches when its subject and the query share at least one
        typed field and every shared field agrees. A ruling about a notice
        class therefore recurs across actions, while a record about a
        different typed value never does. Matching is by typed fields only,
        never wording.

        Returns ``(records, stale_excluded)``. A record whose stored
        fingerprint differs from the live value for its subject's
        ``store_read_outcome`` key is STALE: excluded here, counted, and
        never shown. A live Store read always wins over any stored
        statement, so stale store-outcome records cannot leak in.
        """
        want = _validate_subject(subject)
        live = live_fingerprints or {}
        found: List[LedgerRecord] = []
        stale = 0
        for scope, owner in (
            (SCOPE_SESSION, session_id),
            (SCOPE_ACCOUNT, account_id),
            (SCOPE_PLATFORM, ""),
        ):
            for rec in self._records_for(tenant, scope, owner):
                if rec.deleted or rec.status != _STATUS_ACTIVE:
                    continue
                overlap = [k for k in rec.subject if k in want]
                if not overlap or any(rec.subject[k] != want[k] for k in overlap):
                    continue
                if rec.fingerprint is not None:
                    live_fp = live.get(rec.subject.get("store_read_outcome", ""))
                    if live_fp is not None and live_fp != rec.fingerprint:
                        stale += 1
                        continue
                found.append(rec)
        return found, stale

    # -- injection -----------------------------------------------------
    def injection_block(
        self,
        *,
        tenant: str,
        session_id: str,
        account_id: str,
        subject: Dict[str, str],
        live_fingerprints: Optional[Dict[str, str]] = None,
    ) -> str:
        """Capped one-line-per-record context block for the chat model.

        Hard cap across all scopes together: MAX_INJECT_RECORDS records and
        MAX_INJECT_BYTES bytes. Always states how many records it holds out
        of the total, and how many stale records were excluded.
        """
        records, stale = self.match(
            tenant=tenant,
            session_id=session_id,
            account_id=account_id,
            subject=subject,
            live_fingerprints=live_fingerprints,
        )
        total = len(records)
        lines: List[str] = []
        held = 0
        for rec in records:
            if held >= MAX_INJECT_RECORDS:
                break
            line = f"- [{rec.kind}/{rec.scope}] {rec.summary}"
            candidate = "\n".join(lines + [line])
            if len(candidate.encode("utf-8")) > MAX_INJECT_BYTES - 200:
                break
            lines.append(line)
            held += 1
        header = (
            f"LEDGER: you hold {held} of {total} matching records"
            f" ({stale} stale excluded)."
        )
        if not lines:
            return header
        return header + "\n" + "\n".join(lines)


def ledger_for_session(base_dir: Path | str) -> SessionLedger:
    """Factory entry point; kept tiny so the pipeline wires one line."""
    return SessionLedger(base_dir)
