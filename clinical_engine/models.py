"""Event model and loading helpers."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple


def parse_time(value: str) -> datetime:
    """Parse an ISO-8601 timestamp. Naive (timezone-less) timestamps are rejected."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value!r}")
    return dt


@dataclass(frozen=True)
class Event:
    event_id: str
    patient_id: str
    event_type: str
    occurred_at: datetime
    arrival_sequence: int
    payload: Dict[str, Any]
    occurred_at_raw: str
    derived_from: Optional[str] = None  # set on events extracted from another event (e.g. a note)

    @classmethod
    def from_record(cls, record: Dict[str, Any]) -> "Event":
        return cls(
            event_id=record["event_id"],
            patient_id=record["patient_id"],
            event_type=record["event_type"],
            occurred_at=parse_time(record["occurred_at"]),
            arrival_sequence=record["arrival_sequence"],
            payload=record["payload"],
            occurred_at_raw=record["occurred_at"],
        )

    @property
    def order_key(self) -> Tuple[datetime, str]:
        """Clinical ordering: occurrence time, ties broken by event_id."""
        return (self.occurred_at, self.event_id)

    def content(self) -> tuple:
        """Everything except arrival_sequence; used to tell exact duplicates from conflicts."""
        return (
            self.patient_id,
            self.event_type,
            self.occurred_at,
            json.dumps(self.payload, sort_keys=True),
        )


def load_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)
