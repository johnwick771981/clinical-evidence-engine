"""Deduplicated event store with correction handling and derived events.

Corrections are never applied destructively. The effective payload of an
original event is computed on demand by layering its corrections (in
occurred_at, then event_id order) on top of the original payload. This makes
the result independent of arrival order, including corrections that arrive
before their target.

Derived events (e.g. findings extracted from a note) are produced by
"deriver" functions registered per event type. They are computed from the
*corrected* source, cached per set of applied corrections, and carry the
source's corrections in their evidence.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .models import Event

CORRECTION = "correction"


@dataclass(frozen=True)
class EffectiveEvent:
    """An event with all applicable corrections applied."""

    event: Event
    payload: Dict[str, Any]
    corrections: Tuple[str, ...]

    @property
    def evidence(self) -> Tuple[str, ...]:
        source = (self.event.derived_from,) if self.event.derived_from else ()
        return (self.event.event_id,) + source + self.corrections

    def to_dict(self) -> Dict[str, Any]:
        e = self.event
        out = {
            "event_id": e.event_id,
            "patient_id": e.patient_id,
            "event_type": e.event_type,
            "occurred_at": e.occurred_at_raw,
            "arrival_sequence": e.arrival_sequence,
            "payload": self.payload,
            "original_payload": e.payload,
            "applied_corrections": list(self.corrections),
        }
        if e.derived_from:
            out["derived_from"] = e.derived_from
            del out["original_payload"]
        return out


Deriver = Callable[[EffectiveEvent], List[Event]]


class EventStore:
    def __init__(self, derivers: Optional[Dict[str, Deriver]] = None) -> None:
        self._events: Dict[str, Event] = {}
        self._originals_by_patient: Dict[str, List[Event]] = defaultdict(list)
        self._corrections_by_target: Dict[str, List[Event]] = defaultdict(list)
        self.derivers: Dict[str, Deriver] = dict(derivers or {})
        self._derived: Dict[str, Event] = {}
        self._derived_cache: Dict[Tuple[str, Tuple[str, ...]], List[Event]] = {}
        self.issues: List[Dict[str, Any]] = []

    def add(self, event: Event) -> bool:
        """Store an event. Returns False if its event_id was already seen."""
        existing = self._events.get(event.event_id)
        if existing is not None:
            same = existing.content() == event.content()
            self.issues.append({
                "type": "duplicate" if same else "conflicting_duplicate",
                "event_id": event.event_id,
                "arrival_sequence": event.arrival_sequence,
                "kept_arrival_sequence": existing.arrival_sequence,
            })
            return False

        self._events[event.event_id] = event
        if event.event_type == CORRECTION:
            target = event.payload.get("target_event_id")
            patch = event.payload.get("patch")
            if isinstance(target, str) and isinstance(patch, dict):
                self._corrections_by_target[target].append(event)
            else:
                self.issues.append({
                    "type": "invalid_correction",
                    "event_id": event.event_id,
                    "detail": "payload needs string 'target_event_id' and object 'patch'",
                })
        else:
            self._originals_by_patient[event.patient_id].append(event)
        return True

    def get(self, event_id: str) -> Optional[Event]:
        return self._events.get(event_id) or self._derived.get(event_id)

    def patients(self) -> List[str]:
        return sorted({e.patient_id for e in self._events.values()})

    def originals(self, patient_id: str, event_type: Optional[str] = None) -> List[Event]:
        return [
            e for e in self._originals_by_patient.get(patient_id, ())
            if event_type is None or e.event_type == event_type
        ]

    def corrections_for(self, target: Event) -> List[Event]:
        """Corrections that apply to `target` (or to the event it was derived from),
        in occurred_at then event_id order."""
        root = self._events.get(target.derived_from) if target.derived_from else target
        if root is None:
            return []
        return sorted(
            (c for c in self._corrections_by_target.get(root.event_id, ())
             if c.patient_id == root.patient_id),
            key=lambda c: c.order_key,
        )

    def effective(self, event: Event) -> EffectiveEvent:
        corrections = self.corrections_for(event)
        ids = tuple(c.event_id for c in corrections)
        if event.derived_from:
            # Derived payloads are already computed from the corrected source.
            return EffectiveEvent(event, event.payload, ids)
        payload = copy.deepcopy(event.payload)
        for correction in corrections:
            payload.update(copy.deepcopy(correction.payload["patch"]))
        return EffectiveEvent(event, payload, ids)

    def derived(self, event: Event) -> List[Event]:
        deriver = self.derivers.get(event.event_type)
        if deriver is None:
            return []
        eff = self.effective(event)
        key = (event.event_id, eff.corrections)
        if key not in self._derived_cache:
            produced = deriver(eff)
            self._derived_cache[key] = produced
            for d in produced:
                self._derived[d.event_id] = d
        return self._derived_cache[key]

    def effective_events(self, patient_id: str, event_type: Optional[str] = None) -> List[EffectiveEvent]:
        """Corrected originals plus their derived events, optionally filtered by type."""
        out: List[EffectiveEvent] = []
        for event in self._originals_by_patient.get(patient_id, ()):
            if event_type is None or event.event_type == event_type:
                out.append(self.effective(event))
            for d in self.derived(event):
                if event_type is None or d.event_type == event_type:
                    out.append(self.effective(d))
        return out

    def correction_issues(self) -> List[Dict[str, Any]]:
        """Checks on corrections computed from the final store (so arrival order does not matter)."""
        issues: List[Dict[str, Any]] = []
        for target_id in sorted(self._corrections_by_target):
            target = self._events.get(target_id)
            for c in sorted(self._corrections_by_target[target_id], key=lambda c: c.order_key):
                if target is None:
                    kind = "unresolved_correction"
                elif target.event_type == CORRECTION:
                    kind = "correction_targets_correction"
                elif target.patient_id != c.patient_id:
                    kind = "cross_patient_correction"
                else:
                    continue
                issues.append({"type": kind, "event_id": c.event_id, "target_event_id": target_id})
        return issues
