"""Rule-based extraction of findings from free-text clinical notes.

A dictionary of concepts and context triggers (lexicon.json) 
plus regular expressions.

For each sentence:
  1. Find concept mentions (longest synonym first, word boundaries).
  2. Find context triggers. Each has a status (family / negated / ended /
     uncertain / historical) and a direction: `pre` triggers apply to
     concepts after them, `post` triggers to concepts before them.
  3. A trigger reaches a concept only within the same sentence, within
     `scope_window_words` words, and with no termination word ("but",
     "however", ...) in between. Pseudo-triggers ("no change") are
     matched so that they block their shorter trigger ("no"), then ignored.
  4. If several triggers reach a concept, the status is chosen by a fixed
     precedence (family > negated > ended > uncertain > historical);
     otherwise it is "affirmed". "ended" becomes "resolved" for
     conditions and "stopped" for medications.
  5. Lab concepts are emitted only with a numeric value right after the
     mention (e.g. "HbA1c 8.6%"). A bare mention is not a result.

Each finding becomes a derived `note_finding` event that keeps the note ID,
the sentence, the character span and the triggers that decided its status.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Pattern, Tuple

from .models import Event, load_json
from .store import EffectiveEvent

LEXICON_PATH = Path(__file__).with_name("lexicon.json")
FINDING_EVENT_TYPE = "note_finding"


@dataclass(frozen=True)
class Concept:
    name: str
    category: str
    default_unit: Optional[str] = None


@dataclass(frozen=True)
class Trigger:
    status: str  # family / negated / ended / uncertain / historical / pseudo / terminate
    directions: FrozenSet[str]


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def _alternation(phrases: List[str]) -> Pattern[str]:
    parts = []
    for phrase in sorted(set(phrases), key=len, reverse=True):
        body = r"\s+".join(re.escape(w) for w in phrase.split())
        pre = r"(?<!\w)" if phrase[0].isalnum() else ""
        post = r"(?!\w)" if phrase[-1].isalnum() else ""
        parts.append(pre + body + post)
    return re.compile("|".join(parts), re.IGNORECASE)


def split_sentences(text: str) -> List[Tuple[int, int]]:
    """Split on ; ! ? newlines, and on '.' only when followed by whitespace or end (keeps 7.2)."""
    spans, start = [], 0
    for i, ch in enumerate(text):
        if ch in ";!?\n" or (ch == "." and (i + 1 == len(text) or text[i + 1].isspace())):
            if text[start:i].strip():
                spans.append((start, i))
            start = i + 1
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


_WORD = re.compile(r"\w+")


class NoteExtractor:
    def __init__(self, lexicon: Dict[str, Any]):
        self.concepts: Dict[str, Concept] = {}
        for c in lexicon["concepts"]:
            concept = Concept(c["name"], c["category"], c.get("default_unit"))
            for syn in c["synonyms"]:
                self.concepts[_key(syn)] = concept
        self.concept_re = _alternation(list(self.concepts))

        triggers: Dict[str, Tuple[str, set]] = {}
        for status, spec in lexicon["triggers"].items():
            groups = {"any": spec} if isinstance(spec, list) else spec
            for direction, phrases in groups.items():
                for p in phrases:
                    entry = triggers.setdefault(_key(p), (status, set()))
                    if entry[0] != status:
                        raise ValueError(f"trigger {p!r} has two statuses")
                    entry[1].add(direction)
        self.triggers = {k: Trigger(s, frozenset(d)) for k, (s, d) in triggers.items()}
        self.trigger_re = _alternation(list(self.triggers))

        self.precedence: List[str] = lexicon["status_precedence"]
        self.ended_status: Dict[str, str] = lexicon["ended_status"]
        self.units: Dict[str, str] = lexicon["units"]
        self.window: int = lexicon.get("scope_window_words", 8)
        fillers = "|".join(re.escape(f) for f in sorted(lexicon["value_fillers"], key=len, reverse=True))
        units = "|".join(re.escape(u) for u in sorted(self.units, key=len, reverse=True))
        self.value_re = re.compile(
            rf"[\s:=]*(?:(?:{fillers})(?!\w)[\s:=]*)*(-?\d+(?:\.\d+)?)\s*({units})?(?![\w/])",
            re.IGNORECASE,
        )

    @classmethod
    def default(cls) -> "NoteExtractor":
        return cls(load_json(LEXICON_PATH))

    # ------------------------------------------------------------------ extraction

    def extract(self, text: str) -> List[Dict[str, Any]]:
        findings: List[Dict[str, Any]] = []
        for s_start, s_end in split_sentences(text):
            sentence = text[s_start:s_end]
            concepts = [(m.start(), m.end(), m.group(0)) for m in self.concept_re.finditer(sentence)]
            triggers = [
                (m.start(), m.end(), m.group(0), self.triggers[_key(m.group(0))])
                for m in self.trigger_re.finditer(sentence)
                if not any(m.start() < ce and cs < m.end() for cs, ce, _ in concepts)  # concept text wins
            ]
            terminators = [(ts, te) for ts, te, _, t in triggers if t.status == "terminate"]

            for cs, ce, matched in concepts:
                concept = self.concepts[_key(matched)]
                applied = []
                for ts, te, ttext, trig in triggers:
                    if trig.status in ("pseudo", "terminate"):
                        continue
                    if te <= cs and trig.directions & {"pre", "any"}:
                        gap = (te, cs)
                    elif ts >= ce and trig.directions & {"post", "any"}:
                        gap = (ce, ts)
                    else:
                        continue
                    if len(_WORD.findall(sentence[gap[0]:gap[1]])) > self.window:
                        continue
                    if any(gap[0] <= xs and xe <= gap[1] for xs, xe in terminators):
                        continue
                    applied.append((trig.status, ttext))

                status = "affirmed"
                for candidate in self.precedence:
                    if any(s == candidate for s, _ in applied):
                        status = candidate
                        break
                if status == "ended":
                    status = self.ended_status.get(concept.category, "historical")

                finding: Dict[str, Any] = {
                    "concept": concept.name,
                    "category": concept.category,
                    "status": status,
                    "matched_text": matched,
                    "span": [s_start + cs, s_start + ce],
                    "sentence": sentence.strip(),
                    "triggers": [{"text": t, "status": s} for s, t in applied],
                }
                if concept.category == "lab":
                    m = self.value_re.match(sentence, ce)
                    if not m:
                        continue  # a lab mention without a value is not a result
                    unit_text = m.group(2)
                    finding["value"] = float(m.group(1))
                    finding["unit"] = self.units[unit_text.lower()] if unit_text else concept.default_unit
                    finding["unit_inferred"] = unit_text is None
                findings.append(finding)
        return findings

    # ------------------------------------------------------------------ store integration

    def derive(self, note: EffectiveEvent) -> List[Event]:
        """Deriver hook for EventStore: one note -> its note_finding events."""
        text = note.payload.get("text")
        if not isinstance(text, str):
            return []
        e = note.event
        return [
            Event(
                event_id=f"{e.event_id}#{i:02d}",
                patient_id=e.patient_id,
                event_type=FINDING_EVENT_TYPE,
                occurred_at=e.occurred_at,
                arrival_sequence=e.arrival_sequence,
                payload=finding,
                occurred_at_raw=e.occurred_at_raw,
                derived_from=e.event_id,
            )
            for i, finding in enumerate(self.extract(text), start=1)
        ]
