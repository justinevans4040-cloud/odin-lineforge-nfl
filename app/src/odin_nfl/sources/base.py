from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from ..domain import sha256_json


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')


@dataclass(frozen=True)
class SourceObservation:
    source: str
    observed_at: str
    retrieved_at: str
    payload_hash: str
    payload: Any

    @classmethod
    def create(cls, source: str, observed_at: str, payload: Any, retrieved_at: str | None = None) -> 'SourceObservation':
        return cls(source, observed_at, retrieved_at or utc_now(), sha256_json(payload), payload)
