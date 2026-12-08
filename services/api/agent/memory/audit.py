"""Append-only audit log: every proposal and every outcome, approved or not.

There is deliberately NO delete/clear/update method. The log stores METADATA ONLY (ids,
timestamps, decision, a reason code and text lengths): never the user's message, never the
proposed fact. What was approved lives in the memory store, not here. This keeps the log
free of PHI by construction instead of relying on redaction patterns.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Literal, Protocol

from .store import KEY_PREFIX, get_redis_client

Decision = Literal["proposed", "approve", "edit", "reject", "unclear", "timeout", "policy_rejected"]

# Redis runs with noeviction, so the list must be bounded. In production this is
# rotated to durable storage before it is trimmed.
MAX_AUDIT_RECORDS = 20_000


@dataclass(frozen=True)
class AuditRecord:
    timestamp: str
    proposal_id: str
    session_id: str
    decision: Decision
    written: bool
    reason: str | None = None  # a fixed reason code, never free text
    proposed_fact_length: int = 0
    user_message_length: int | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> "AuditRecord":
        """Read a stored record. Records written before the log became metadata-only still hold
        `proposed_fact` and `user_message` text in Redis: they are reduced to lengths here so
        reading the log never returns that text (purging it from Redis is a separate step)."""
        data = json.loads(raw)
        legacy_fact, legacy_message = data.pop("proposed_fact", None), data.pop("user_message", None)
        if legacy_fact is not None:
            data.setdefault("proposed_fact_length", len(legacy_fact))
        if legacy_message is not None:
            data.setdefault("user_message_length", len(legacy_message))
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


class AuditLog(Protocol):
    def append(self, record: AuditRecord) -> None: ...
    def list(self, limit: int | None = None) -> list[AuditRecord]: ...


class InMemoryAuditLog:
    def __init__(self) -> None:
        self._records: list[AuditRecord] = []

    def append(self, record: AuditRecord) -> None:
        self._records.append(record)

    def list(self, limit: int | None = None) -> list[AuditRecord]:
        return list(self._records if limit is None else self._records[-limit:])


class RedisAuditLog:
    _KEY = f"{KEY_PREFIX}:audit"

    def __init__(self, client=None) -> None:
        self._r = client if client is not None else get_redis_client()

    def append(self, record: AuditRecord) -> None:
        pipe = self._r.pipeline()
        pipe.rpush(self._KEY, record.to_json())
        pipe.ltrim(self._KEY, -MAX_AUDIT_RECORDS, -1)
        pipe.execute()

    def list(self, limit: int | None = None) -> list[AuditRecord]:
        start = 0 if limit is None else -limit
        return [AuditRecord.from_json(raw) for raw in self._r.lrange(self._KEY, start, -1)]
