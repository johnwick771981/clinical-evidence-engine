"""Resolve rule fields such as 'latest.HbA1c' into facts about a patient.

Every namespace means the same thing: the latest original event of a given
type whose key field matches, where "latest" is the greatest occurred_at,
with ties going to the lexicographically greatest event_id. The namespaces
are configuration, so a new document type only needs a new entry here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from .store import EffectiveEvent, EventStore


@dataclass(frozen=True)
class Namespace:
    event_type: str
    key_field: str
    value_field: str
    unit_field: Optional[str] = None


DEFAULT_NAMESPACES: Dict[str, Namespace] = {
    "latest": Namespace("lab_result", key_field="test", value_field="value", unit_field="unit"),
    "diagnosis": Namespace("diagnosis", key_field="condition", value_field="status"),
    "medication": Namespace("medication", key_field="drug", value_field="status"),
    # Findings extracted from free-text notes. Kept in their own namespaces so
    # note text never silently overrides structured records; rules decide how
    # the two relate (e.g. contradiction or missing-documentation rules).
    "note": Namespace("note_finding", key_field="concept", value_field="status"),
    "note_value": Namespace("note_finding", key_field="concept", value_field="value", unit_field="unit"),
}


def norm(value: Any) -> Any:
    """Case and whitespace insensitive comparison for codes and statuses."""
    return value.strip().casefold() if isinstance(value, str) else value


@dataclass(frozen=True)
class Fact:
    field: str
    exists: bool  # a matching event exists (a null value still counts as existing)
    value: Any = None
    unit: Optional[str] = None
    source: Optional[EffectiveEvent] = None

    @property
    def evidence(self) -> Tuple[str, ...]:
        return self.source.evidence if self.source else ()

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "field": self.field,
            "exists": self.exists,
            "value": self.value,
            "unit": self.unit,
            "source_event_id": self.source.event.event_id if self.source else None,
            "occurred_at": self.source.event.occurred_at_raw if self.source else None,
            "evidence": list(self.evidence),
        }
        if self.source is not None:
            event = self.source.event
            out["provenance"] = "note_extraction" if event.derived_from else "structured_record"
            if event.derived_from:
                p = self.source.payload
                out.update({"derived_from": event.derived_from, "source_text": p.get("sentence"),
                            "span": p.get("span"), "triggers": p.get("triggers")})
        return out


class FactResolver:
    def __init__(self, store: EventStore, namespaces: Dict[str, Namespace] = DEFAULT_NAMESPACES):
        self.store = store
        self.namespaces = namespaces

    def namespace(self, field: str) -> Tuple[Namespace, str]:
        name, _, key = field.partition(".")
        if name not in self.namespaces or not key:
            raise KeyError(f"unknown field {field!r}; namespaces: {sorted(self.namespaces)}")
        return self.namespaces[name], key

    def resolve(self, patient_id: str, field: str) -> Fact:
        ns, key = self.namespace(field)
        latest: Optional[EffectiveEvent] = None
        for eff in self.store.effective_events(patient_id, ns.event_type):
            if norm(eff.payload.get(ns.key_field)) != norm(key):
                continue
            if latest is None or eff.event.order_key > latest.event.order_key:
                latest = eff
        if latest is None:
            return Fact(field, exists=False)
        unit = latest.payload.get(ns.unit_field) if ns.unit_field else None
        return Fact(field, True, latest.payload.get(ns.value_field), unit, latest)
