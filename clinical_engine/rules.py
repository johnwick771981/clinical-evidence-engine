"""Declarative rule loading and evaluation.

Rules are trees of `all` / `any` nodes whose leaves are
{"field", "op", ...}. Operators live in a registry, so new ones are added with
@register_operator and rule IDs are never referenced in code.

Every leaf returns (satisfied, insufficient):
  * satisfied    - the condition holds on documented data
  * insufficient - the condition could not be decided because data is
                   absent or null (absent/null never satisfies a comparison)
"""
from __future__ import annotations

import operator as _op
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Tuple

from .facts import Fact, FactResolver, Namespace, norm

ACTIVE_STATUSES = frozenset({"active", "started"})

OperatorFn = Callable[[Fact, Dict[str, Any]], Tuple[bool, bool]]
OPERATORS: Dict[str, OperatorFn] = {}
VALUE_REQUIRED = {">=", ">", "<", "<=", "eq"}


def register_operator(name: str) -> Callable[[OperatorFn], OperatorFn]:
    def deco(fn: OperatorFn) -> OperatorFn:
        OPERATORS[name] = fn
        return fn
    return deco


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _comparison(cmp: Callable[[Any, Any], bool]) -> OperatorFn:
    def fn(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
        if not fact.exists or not _is_number(fact.value):
            return False, True
        unit = cond.get("unit")
        if unit is not None and norm(fact.unit) != norm(unit):
            return False, True  # no unit conversion: treat as undecidable
        return cmp(fact.value, cond["value"]), False
    return fn


for _name, _cmp in {">=": _op.ge, ">": _op.gt, "<": _op.lt, "<=": _op.le}.items():
    OPERATORS[_name] = _comparison(_cmp)


@register_operator("eq")
def _eq(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
    if not fact.exists:
        return False, True  # e.g. absent diagnosis is unknown, not resolved
    return norm(fact.value) == norm(cond["value"]), False


@register_operator("active")
def _active(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
    return fact.exists and norm(fact.value) in ACTIVE_STATUSES, False


@register_operator("not_active")
def _not_active(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
    # Stopped or absent both mean not active, so this is always decidable.
    return not (fact.exists and norm(fact.value) in ACTIVE_STATUSES), False


@register_operator("missing_value")
def _missing_value(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
    # Only an existing event with a null value counts; a missing event does not.
    if not fact.exists:
        return False, True
    return fact.value is None, False


@register_operator("exists")
def _exists(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
    return fact.exists, False


@register_operator("absent")
def _absent(fact: Fact, cond: Dict[str, Any]) -> Tuple[bool, bool]:
    return not fact.exists, False


class RuleError(ValueError):
    pass


def _validate(cond: Any, namespaces: Dict[str, Namespace], path: str) -> None:
    if not isinstance(cond, dict):
        raise RuleError(f"{path}: condition must be an object")
    groups = [k for k in ("all", "any") if k in cond]
    if groups:
        children = cond[groups[0]]
        if len(groups) > 1 or not isinstance(children, list) or not children:
            raise RuleError(f"{path}: use exactly one of all/any with a non-empty list")
        for i, child in enumerate(children):
            _validate(child, namespaces, f"{path}.{groups[0]}[{i}]")
        return
    field, op = cond.get("field"), cond.get("op")
    if not isinstance(field, str) or field.partition(".")[0] not in namespaces or "." not in field:
        raise RuleError(f"{path}: unknown field {field!r}")
    if op not in OPERATORS:
        raise RuleError(f"{path}: unknown op {op!r}; known: {sorted(OPERATORS)}")
    if op in VALUE_REQUIRED and "value" not in cond:
        raise RuleError(f"{path}: op {op!r} needs a 'value'")


@dataclass(frozen=True)
class Rule:
    id: str
    description: str
    condition: Dict[str, Any]

    @classmethod
    def from_dict(cls, data: Dict[str, Any], namespaces: Dict[str, Namespace]) -> "Rule":
        if not isinstance(data.get("id"), str):
            raise RuleError("rule needs a string 'id'")
        _validate(data.get("condition"), namespaces, f"rule {data['id']}")
        return cls(data["id"], data.get("description", ""), data["condition"])


def load_rules(data: Iterable[Dict[str, Any]], namespaces: Dict[str, Namespace]) -> List[Rule]:
    rules = [Rule.from_dict(d, namespaces) for d in data]
    ids = [r.id for r in rules]
    if len(ids) != len(set(ids)):
        raise RuleError("duplicate rule ids")
    return rules


@dataclass(frozen=True)
class Evaluation:
    satisfied: bool
    insufficient: bool
    evidence: Tuple[str, ...]
    facts: Tuple[Fact, ...]

    @property
    def status(self) -> str:
        if self.satisfied:
            return "supported"
        return "insufficient_evidence" if self.insufficient else "not_met"


def _merge(ids: Iterable[str]) -> Tuple[str, ...]:
    seen: Dict[str, None] = {}
    for i in ids:
        seen.setdefault(i, None)
    return tuple(seen)


def evaluate(cond: Dict[str, Any], patient_id: str, resolver: FactResolver) -> Evaluation:
    for group in ("all", "any"):
        if group in cond:
            results = [evaluate(c, patient_id, resolver) for c in cond[group]]
            facts = tuple(f for r in results for f in r.facts)
            if group == "all":
                satisfied = all(r.satisfied for r in results)
                # Undecidable only if no child is definitely false.
                definitely_false = any(not r.satisfied and not r.insufficient for r in results)
                insufficient = not satisfied and not definitely_false
                evidence = _merge(e for r in results for e in r.evidence) if satisfied else ()
            else:
                satisfied = any(r.satisfied for r in results)
                insufficient = not satisfied and any(r.insufficient for r in results)
                evidence = _merge(e for r in results if r.satisfied for e in r.evidence)
            return Evaluation(satisfied, insufficient, evidence, facts)

    fact = resolver.resolve(patient_id, cond["field"])
    satisfied, insufficient = OPERATORS[cond["op"]](fact, cond)
    return Evaluation(satisfied, insufficient, fact.evidence if satisfied else (), (fact,))
