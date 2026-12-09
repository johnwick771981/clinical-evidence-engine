"""Minimal, dependency-free validator for the event envelope in schema.json.

Supports the subset of JSON Schema the envelope uses: required, type
(string/integer/object), enum, minimum and format=date-time. The enum of
event types is read from the schema, so adding a type there is enough.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .models import parse_time

_TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
}


class SchemaValidator:
    def __init__(self, schema: Dict[str, Any]):
        self.schema = schema

    def errors(self, record: Any) -> List[str]:
        if not isinstance(record, dict):
            return ["record is not an object"]
        errs: List[str] = []
        for key in self.schema.get("required", []):
            if key not in record:
                errs.append(f"missing required field '{key}'")
        for key, spec in self.schema.get("properties", {}).items():
            if key not in record:
                continue
            value = record[key]
            expected = spec.get("type")
            if expected and not _TYPE_CHECKS[expected](value):
                errs.append(f"'{key}' must be of type {expected}")
                continue
            if "enum" in spec and value not in spec["enum"]:
                errs.append(f"'{key}' must be one of {spec['enum']}")
            if "minimum" in spec and value < spec["minimum"]:
                errs.append(f"'{key}' must be >= {spec['minimum']}")
            if spec.get("format") == "date-time":
                try:
                    parse_time(value)
                except ValueError as exc:
                    errs.append(f"'{key}' is not a valid date-time: {exc}")
        return errs
