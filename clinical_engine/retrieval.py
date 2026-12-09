"""Inverted indexes over corrected, deduplicated events (including note findings).

Relevance is boolean: an event matches when it satisfies every filter
given (patient, event type, clinical code, free-text words, date range).
Results are sorted chronologically (occurred_at, then event_id) so they read
as a timeline. A code query returns structured records *and* findings
extracted from notes, so one query gathers evidence across document types.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set

from .facts import DEFAULT_NAMESPACES, Namespace, norm
from .models import parse_time
from .store import EffectiveEvent, EventStore

_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


def _code_fields(namespaces: Dict[str, Namespace]) -> Dict[str, str]:
    fields = {ns.event_type: ns.key_field for ns in namespaces.values()}
    fields.setdefault("encounter", "kind")
    return fields


def tokens(text: str) -> Set[str]:
    return set(_TOKEN.findall(text.casefold()))


def parse_bound(value: Optional[str], end: bool = False) -> Optional[datetime]:
    """Accept a date (YYYY-MM-DD, whole day inclusive) or a full timestamp."""
    if value is None:
        return None
    if len(value) == 10:
        day = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        return day + timedelta(days=1) - timedelta(microseconds=1) if end else day
    return parse_time(value)


class EvidenceIndex:
    def __init__(self, store: EventStore, namespaces: Dict[str, Namespace] = DEFAULT_NAMESPACES):
        self._docs: Dict[str, EffectiveEvent] = {}
        self._by_patient: Dict[str, Set[str]] = defaultdict(set)
        self._by_type: Dict[str, Set[str]] = defaultdict(set)
        self._by_code: Dict[str, Set[str]] = defaultdict(set)
        self._by_token: Dict[str, Set[str]] = defaultdict(set)
        code_fields = _code_fields(namespaces)
        for pid in store.patients():
            for eff in store.effective_events(pid):
                eid = eff.event.event_id
                self._docs[eid] = eff
                self._by_patient[pid].add(eid)
                self._by_type[eff.event.event_type].add(eid)
                code = eff.payload.get(code_fields.get(eff.event.event_type, ""))
                if isinstance(code, str):
                    self._by_code[norm(code)].add(eid)
                text = eff.payload.get("text")
                if isinstance(text, str):
                    for tok in tokens(text):
                        self._by_token[tok].add(eid)

    def query(
        self,
        patient_id: Optional[str] = None,
        event_type: Optional[str] = None,
        code: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        text: Optional[str] = None,
    ) -> List[EffectiveEvent]:
        ids = set(self._docs)
        if patient_id is not None:
            ids &= self._by_patient.get(patient_id, set())
        if event_type is not None:
            ids &= self._by_type.get(event_type, set())
        if code is not None:
            ids &= self._by_code.get(norm(code), set())
        if text is not None:
            for tok in tokens(text):  # every word must appear (AND)
                ids &= self._by_token.get(tok, set())
        lo, hi = parse_bound(start), parse_bound(end, end=True)
        docs = [
            self._docs[i] for i in ids
            if (lo is None or self._docs[i].event.occurred_at >= lo)
            and (hi is None or self._docs[i].event.occurred_at <= hi)
        ]
        return sorted(docs, key=lambda d: d.event.order_key)

    def timeline(self, patient_id: str) -> List[EffectiveEvent]:
        return self.query(patient_id=patient_id)
