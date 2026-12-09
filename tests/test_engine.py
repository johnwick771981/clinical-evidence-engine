import copy
import json
import random
import unittest
from pathlib import Path

from clinical_engine.engine import Engine
from clinical_engine.facts import DEFAULT_NAMESPACES
from clinical_engine.models import load_json
from clinical_engine.retrieval import EvidenceIndex
from clinical_engine.rules import RuleError, load_rules

ROOT = Path(__file__).resolve().parent.parent

# Hand-derived from the README spec; see SOLUTION.md for the reasoning per patient.
EXPECTED_FINAL = {
    "P001": [],
    "P002": ["R1", "R2"],
    "P003": ["R2"],
    "P004": [],
    "P005": ["R1"],
    "P006": ["R2", "R4"],
    "P007": ["R2"],
    "P008": [],
    "P009": ["R3", "R5"],
    "P010": ["R1", "R2"],
}


def ev(eid, pid, etype, when, seq, payload):
    return {"event_id": eid, "patient_id": pid, "event_type": etype,
            "occurred_at": when, "arrival_sequence": seq, "payload": payload}


def transitions(result, patient):
    return [(t["trigger_event_id"], t["rule_id"], t["transition"], t["evidence"])
            for t in result.transitions if t["patient_id"] == patient]


class DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine.from_dir(ROOT)
        cls.records = load_json(ROOT / "clinical_events.json")
        cls.patients = [p["patient_id"] for p in load_json(ROOT / "patients.json")]
        cls.result = cls.engine.run(cls.records, cls.patients)

    def test_final_alerts_per_patient(self):
        self.assertEqual(self.result.active_alerts(), EXPECTED_FINAL)

    def test_p001_correction_clears_r1(self):
        # R2 is briefly true: the diagnosis arrives one step before metformin.
        self.assertEqual(transitions(self.result, "P001"), [
            ("L01", "R1", "fired", ["L01"]),
            ("D01", "R2", "fired", ["D01"]),
            ("M01", "R2", "cleared", []),
            ("C01", "R1", "cleared", []),
        ])

    def test_p002_duplicate_is_ignored(self):
        fired = [t for t in transitions(self.result, "P002") if t[1] == "R1"]
        self.assertEqual(fired, [("L02", "R1", "fired", ["L02"])])
        self.assertIn("duplicate", [i["type"] for i in self.result.issues])

    def test_p003_early_correction_applies_to_late_target(self):
        self.assertFalse(any(t[1] == "R1" for t in transitions(self.result, "P003")))
        fact = self.result.final_state["P003"]["rules"]["R1"]["facts"][0]
        self.assertEqual((fact["value"], fact["evidence"]), (6, ["L03", "C03"]))

    def test_p004_medication_ordered_by_occurrence(self):
        self.assertEqual(transitions(self.result, "P004"), [
            ("D04", "R2", "fired", ["D04", "M04B"]),
            ("M04C", "R2", "cleared", []),
        ])

    def test_p005_boundary_and_resolved_diagnosis(self):
        self.assertEqual(transitions(self.result, "P005"), [
            ("D05A", "R2", "fired", ["D05A"]),
            ("D05B", "R2", "cleared", []),
            ("L05", "R1", "fired", ["L05"]),
        ])

    def test_p006_null_value_is_missing_not_zero(self):
        rules = self.result.final_state["P006"]["rules"]
        self.assertEqual(rules["R4"]["evidence"], ["L06"])
        self.assertEqual(rules["R1"]["status"], "insufficient_evidence")

    def test_p007_late_older_lab_does_not_become_latest(self):
        fact = self.result.final_state["P007"]["rules"]["R1"]["facts"][0]
        self.assertEqual(fact["source_event_id"], "L07B")

    def test_p010_correction_chain(self):
        self.assertEqual(transitions(self.result, "P010"), [
            ("D10", "R2", "fired", ["D10"]),
            ("L10", "R1", "fired", ["L10"]),
            ("C10", "R1", "cleared", []),
            ("C10", "R4", "fired", ["L10", "C10"]),
            ("C10B", "R1", "fired", ["L10", "C10", "C10B"]),
            ("C10B", "R4", "cleared", []),
        ])

    def test_patients_without_diabetes_data_are_insufficient_for_r1(self):
        self.assertEqual(self.result.final_state["P008"]["rules"]["R1"]["status"],
                         "insufficient_evidence")

    def test_repeated_runs_identical(self):
        again = self.engine.run(copy.deepcopy(self.records), self.patients)
        self.assertEqual(json.dumps(again.to_dict()), json.dumps(self.result.to_dict()))

    def test_final_state_independent_of_arrival_order(self):
        rng = random.Random(1234)
        for _ in range(25):
            records = copy.deepcopy(self.records)
            seqs = [r["arrival_sequence"] for r in records]
            rng.shuffle(seqs)
            for r, s in zip(records, seqs):
                r["arrival_sequence"] = s
            shuffled = self.engine.run(records, self.patients)
            self.assertEqual(shuffled.final_state, self.result.final_state)


class EdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self.engine = Engine.from_dir(ROOT)

    def run_events(self, *events):
        return self.engine.run(list(events))

    def test_tie_on_occurred_at_uses_greatest_event_id(self):
        t = "2026-11-02T09:00:00Z"
        r = self.run_events(
            ev("LB", "X", "lab_result", t, 1, {"test": "HbA1c", "value": 9, "unit": "%"}),
            ev("LA", "X", "lab_result", t, 2, {"test": "HbA1c", "value": 5, "unit": "%"}),
        )
        self.assertEqual(r.active_alerts()["X"], ["R1"])

    def test_unit_mismatch_does_not_satisfy(self):
        r = self.run_events(ev("L", "X", "lab_result", "2026-11-02T09:00:00Z", 1,
                               {"test": "HbA1c", "value": 70, "unit": "mmol/mol"}))
        self.assertEqual(r.final_state["X"]["rules"]["R1"]["status"], "insufficient_evidence")

    def test_absent_diagnosis_is_unknown_not_resolved(self):
        r = self.run_events(ev("M", "X", "medication", "2026-11-02T09:00:00Z", 1,
                               {"drug": "metformin", "status": "started"}))
        self.assertEqual(r.final_state["X"]["rules"]["R5"]["status"], "insufficient_evidence")

    def test_missing_lab_event_is_not_missing_value(self):
        r = self.run_events(ev("D", "X", "diagnosis", "2026-11-02T09:00:00Z", 1,
                               {"condition": "diabetes", "status": "active"}))
        self.assertNotIn("R4", r.active_alerts()["X"])

    def test_corrections_applied_in_occurrence_order_not_arrival(self):
        r = self.run_events(
            ev("L", "X", "lab_result", "2026-11-02T09:00:00Z", 1, {"test": "HbA1c", "value": 5, "unit": "%"}),
            ev("C2", "X", "correction", "2026-11-04T09:00:00Z", 2, {"target_event_id": "L", "patch": {"value": 9}}),
            ev("C1", "X", "correction", "2026-11-03T09:00:00Z", 3, {"target_event_id": "L", "patch": {"value": 6}}),
        )
        self.assertEqual(r.active_alerts()["X"], ["R1"])

    def test_invalid_and_orphan_events_reported(self):
        r = self.run_events(
            {"event_id": "BAD", "patient_id": "X", "event_type": "vitals",
             "occurred_at": "not-a-date", "arrival_sequence": 0, "payload": {}},
            ev("C", "X", "correction", "2026-11-04T09:00:00Z", 1, {"target_event_id": "NOPE", "patch": {}}),
        )
        types = [i["type"] for i in r.issues]
        self.assertIn("invalid_event", types)
        self.assertIn("unresolved_correction", types)

    def test_conflicting_duplicate_reported(self):
        r = self.run_events(
            ev("L", "X", "lab_result", "2026-11-02T09:00:00Z", 1, {"test": "HbA1c", "value": 5, "unit": "%"}),
            ev("L", "X", "lab_result", "2026-11-02T09:00:00Z", 2, {"test": "HbA1c", "value": 9, "unit": "%"}),
        )
        self.assertIn("conflicting_duplicate", [i["type"] for i in r.issues])


class RuleExtensibilityTests(unittest.TestCase):
    def test_new_rule_needs_no_code_change(self):
        rules = load_rules([{
            "id": "NEW", "description": "potassium high or HbA1c missing",
            "condition": {"any": [
                {"field": "latest.potassium", "op": ">", "value": 4, "unit": "mmol/L"},
                {"field": "latest.HbA1c", "op": "missing_value"},
            ]},
        }], DEFAULT_NAMESPACES)
        result = Engine(rules).run(load_json(ROOT / "clinical_events.json"))
        hits = sorted(p for p, a in result.active_alerts().items() if a)
        self.assertEqual(hits, ["P006", "P008"])

    def test_unknown_operator_rejected(self):
        with self.assertRaises(RuleError):
            load_rules([{"id": "X", "condition": {"field": "latest.HbA1c", "op": "~="}}], DEFAULT_NAMESPACES)

    def test_unknown_namespace_rejected(self):
        with self.assertRaises(RuleError):
            load_rules([{"id": "X", "condition": {"field": "vitals.bp", "op": "exists"}}], DEFAULT_NAMESPACES)


class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = Engine.from_dir(ROOT).run(load_json(ROOT / "clinical_events.json"))
        cls.index = EvidenceIndex(result.store)

    def ids(self, docs):
        return [d.event.event_id for d in docs]

    def test_timeline_is_chronological_and_corrected(self):
        docs = self.index.timeline("P010")
        self.assertEqual(self.ids(docs), ["V10", "D10", "L10"])
        self.assertEqual(docs[-1].payload["value"], 8.2)
        self.assertEqual(docs[-1].corrections, ("C10", "C10B"))

    def test_query_by_code_and_date_range(self):
        docs = self.index.query(code="hba1c", start="2026-11-06", end="2026-11-08")
        self.assertEqual(self.ids(docs), ["L05", "L07B"])

    def test_query_by_medication(self):
        docs = self.index.query(event_type="medication", patient_id="P004")
        self.assertEqual(self.ids(docs), ["M04A", "M04B", "M04C"])


if __name__ == "__main__":
    unittest.main()
