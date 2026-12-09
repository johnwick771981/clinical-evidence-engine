"""Stream processor: validate, deduplicate, re-evaluate rules after every arrival."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .facts import DEFAULT_NAMESPACES, FactResolver, Namespace
from .models import Event, load_json
from .rules import Evaluation, Rule, evaluate, load_rules
from .notes import NoteExtractor
from .store import Deriver, EventStore
from .validation import SchemaValidator


@dataclass
class RunResult:
    store: EventStore
    transitions: List[Dict[str, Any]] = field(default_factory=list)
    final_state: Dict[str, Any] = field(default_factory=dict)
    issues: List[Dict[str, Any]] = field(default_factory=list)

    def active_alerts(self) -> Dict[str, List[str]]:
        return {pid: s["active_alerts"] for pid, s in self.final_state.items()}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "final_state": self.final_state,
            "transitions": self.transitions,
            "data_quality_issues": self.issues,
        }


class Engine:
    def __init__(
        self,
        rules: List[Rule],
        namespaces: Dict[str, Namespace] = DEFAULT_NAMESPACES,
        validator: Optional[SchemaValidator] = None,
        derivers: Optional[Dict[str, Deriver]] = None,
    ):
        self.rules = rules
        self.namespaces = namespaces
        self.validator = validator
        # Event types whose content is turned into derived events (free-text notes by default).
        self.derivers = {"note": NoteExtractor.default().derive} if derivers is None else derivers

    @classmethod
    def from_dir(cls, data_dir: Path) -> "Engine":
        data_dir = Path(data_dir)
        rules = load_rules(load_json(data_dir / "rules.json"), DEFAULT_NAMESPACES)
        schema_path = data_dir / "schema.json"
        validator = SchemaValidator(load_json(schema_path)) if schema_path.exists() else None
        return cls(rules, DEFAULT_NAMESPACES, validator)

    def _parse(self, records: Iterable[Any]) -> Tuple[List[Event], List[Dict[str, Any]]]:
        events: List[Event] = []
        issues: List[Dict[str, Any]] = []
        for index, record in enumerate(records):
            errors = self.validator.errors(record) if self.validator else []
            if not errors:
                try:
                    events.append(Event.from_record(record))
                    continue
                except (KeyError, TypeError, ValueError) as exc:
                    errors = [str(exc)]
            issues.append({
                "type": "invalid_event",
                "index": index,
                "event_id": record.get("event_id") if isinstance(record, dict) else None,
                "errors": errors,
            })
        events.sort(key=lambda e: (e.arrival_sequence, e.event_id))
        return events, issues

    def run(self, records: Iterable[Any], patient_ids: Iterable[str] = ()) -> RunResult:
        events, issues = self._parse(records)
        store = EventStore(self.derivers)
        resolver = FactResolver(store, self.namespaces)
        result = RunResult(store=store)
        active: Dict[Tuple[str, str], Evaluation] = {}

        for event in events:
            is_new = store.add(event)
            for rule in self.rules:
                ev = evaluate(rule.condition, event.patient_id, resolver)
                key = (event.patient_id, rule.id)
                prev = active.get(key)
                if ev.satisfied and prev is None:
                    kind = "fired"
                elif ev.satisfied and prev is not None and prev.evidence != ev.evidence:
                    kind = "evidence_updated"
                elif not ev.satisfied and prev is not None:
                    kind = "cleared"
                else:
                    kind = None
                if kind:
                    result.transitions.append({
                        "arrival_sequence": event.arrival_sequence,
                        "trigger_event_id": event.event_id,
                        "trigger_was_duplicate": not is_new,
                        "patient_id": event.patient_id,
                        "rule_id": rule.id,
                        "rule_description": rule.description,
                        "transition": kind,
                        "evidence": list(ev.evidence),
                        "facts": [f.to_dict() for f in ev.facts],
                    })
                if ev.satisfied:
                    active[key] = ev
                else:
                    active.pop(key, None)

        for pid in sorted(set(patient_ids) | set(store.patients())):
            result.final_state[pid] = self._patient_state(pid, resolver)
        result.issues = issues + store.issues + store.correction_issues()
        return result

    def _patient_state(self, patient_id: str, resolver: FactResolver) -> Dict[str, Any]:
        rules: Dict[str, Any] = {}
        for rule in self.rules:
            ev = evaluate(rule.condition, patient_id, resolver)
            rules[rule.id] = {
                "description": rule.description,
                "status": ev.status,
                "evidence": list(ev.evidence),
                "facts": [f.to_dict() for f in ev.facts],
            }
        return {
            "active_alerts": sorted(rid for rid, r in rules.items() if r["status"] == "supported"),
            "rules": rules,
        }
