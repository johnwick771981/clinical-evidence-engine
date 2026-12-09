import copy
import random
import unittest
from pathlib import Path

from clinical_engine.engine import Engine
from clinical_engine.facts import FactResolver
from clinical_engine.models import load_json
from clinical_engine.notes import NoteExtractor, split_sentences
from clinical_engine.retrieval import EvidenceIndex

ROOT = Path(__file__).resolve().parent.parent
NOTES_DIR = ROOT / "examples" / "notes"


def statuses(text):
    return [(f["concept"], f["status"], f.get("value")) for f in NoteExtractor.default().extract(text)]


class ExtractorTests(unittest.TestCase):
    def test_affirmed_default(self):
        self.assertEqual(statuses("Patient has type 2 diabetes."), [("diabetes", "affirmed", None)])

    def test_pre_negation(self):
        self.assertEqual(statuses("Patient denies diabetes."), [("diabetes", "negated", None)])

    def test_post_negation(self):
        self.assertEqual(statuses("Diabetes ruled out."), [("diabetes", "negated", None)])

    def test_longest_trigger_wins(self):
        # "cannot be ruled out" is uncertainty, not the negation "ruled out"
        self.assertEqual(statuses("Diabetes cannot be ruled out."), [("diabetes", "uncertain", None)])

    def test_negation_beats_history(self):
        self.assertEqual(statuses("No history of hypertension."), [("hypertension", "negated", None)])

    def test_resolved_beats_history(self):
        self.assertEqual(statuses("History of hypokalemia, now resolved."), [("hypokalemia", "resolved", None)])

    def test_family_history_is_not_the_patient(self):
        self.assertEqual(statuses("Family history of diabetes."), [("diabetes", "family", None)])

    def test_ended_means_stopped_for_medication(self):
        self.assertEqual(statuses("Metformin was discontinued."), [("metformin", "stopped", None)])

    def test_termination_word_blocks_scope(self):
        self.assertEqual(statuses("No hypokalemia, but diabetes confirmed."),
                         [("hypokalemia", "negated", None), ("diabetes", "affirmed", None)])

    def test_pseudo_trigger_does_not_negate(self):
        self.assertEqual(statuses("No change in insulin dose."), [("insulin", "affirmed", None)])

    def test_scope_ends_at_sentence(self):
        self.assertEqual(statuses("Denies chest pain. Diabetes present."), [("diabetes", "affirmed", None)])

    def test_lab_value_and_unit(self):
        f = NoteExtractor.default().extract("Potassium low at 2.7 mmol/L.")[0]
        self.assertEqual((f["value"], f["unit"], f["unit_inferred"]), (2.7, "mmol/L", False))

    def test_lab_unit_inferred_is_flagged(self):
        f = NoteExtractor.default().extract("HbA1c 7.9 today.")[0]
        self.assertEqual((f["value"], f["unit"], f["unit_inferred"]), (7.9, "%", True))

    def test_lab_mention_without_value_is_not_a_result(self):
        self.assertEqual(statuses("Repeat HbA1c pending."), [])

    def test_decimal_point_does_not_split_sentence(self):
        text = "HbA1c 7.2% today. Next."
        self.assertEqual([text[s:e] for s, e in split_sentences(text)], ["HbA1c 7.2% today", " Next"])

    def test_span_points_at_source_text(self):
        text = "Follow-up. Possible diabetes."
        f = NoteExtractor.default().extract(text)[0]
        self.assertEqual(text[f["span"][0]:f["span"][1]], "diabetes")
        self.assertEqual(f["triggers"], [{"text": "Possible", "status": "uncertain"}])


class NotesDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = Engine.from_dir(NOTES_DIR)
        cls.records = load_json(NOTES_DIR / "clinical_events.json")
        cls.gold = load_json(NOTES_DIR / "gold.json")
        cls.result = cls.engine.run(cls.records)

    def test_final_alerts(self):
        self.assertEqual(self.result.active_alerts(), self.gold["final_alerts"])

    def test_findings_match_gold(self):
        store = self.result.store
        for pid in store.patients():
            for note in store.originals(pid, "note"):
                got = [[f.payload["concept"], f.payload["status"], f.payload.get("value")]
                       for f in store.effective_events(pid, "note_finding")
                       if f.event.derived_from == note.event_id]
                self.assertEqual(got, self.gold["findings"][note.event_id], note.event_id)

    def test_correction_to_note_text_re_extracts(self):
        p110 = [(t["trigger_event_id"], t["rule_id"], t["transition"], t["evidence"])
                for t in self.result.transitions if t["patient_id"] == "P110"]
        self.assertEqual(p110, [("N111", "N3", "fired", ["N111#01", "N111"]),
                                ("C111", "N3", "cleared", [])])
        fact = FactResolver(self.result.store).resolve("P110", "note_value.HbA1c")
        self.assertEqual((fact.value, fact.evidence), (6.1, ("N111#01", "N111", "C111")))

    def test_notes_never_override_structured_fields(self):
        resolver = FactResolver(self.result.store)
        self.assertFalse(resolver.resolve("P104", "latest.HbA1c").exists)
        self.assertEqual(resolver.resolve("P106", "diagnosis.diabetes").value, "active")

    def test_contradiction_cites_both_sources_with_text(self):
        rule = self.result.final_state["P106"]["rules"]["N1"]
        self.assertEqual(rule["evidence"], ["D106", "N106#02", "N106"])
        note_fact = rule["facts"][1]
        self.assertEqual(note_fact["provenance"], "note_extraction")
        self.assertEqual(note_fact["source_text"], "Diabetes ruled out")
        self.assertEqual(rule["facts"][0]["provenance"], "structured_record")

    def test_order_independent(self):
        rng = random.Random(7)
        for _ in range(20):
            records = copy.deepcopy(self.records)
            seqs = [r["arrival_sequence"] for r in records]
            rng.shuffle(seqs)
            for r, s in zip(records, seqs):
                r["arrival_sequence"] = s
            self.assertEqual(self.engine.run(records).final_state, self.result.final_state)

    def test_retrieval_spans_document_types(self):
        index = EvidenceIndex(self.result.store)
        ids = [d.event.event_id for d in index.query(patient_id="P102", code="diabetes")]
        self.assertEqual(ids, ["D102", "N102#01", "N114#02"])
        ids = [d.event.event_id for d in index.query(text="metformin stopped")]
        self.assertEqual(ids, ["N109"])

    def test_original_dataset_has_no_notes_and_is_unchanged(self):
        result = Engine.from_dir(ROOT).run(load_json(ROOT / "clinical_events.json"))
        self.assertEqual(result.active_alerts()["P009"], ["R3", "R5"])


if __name__ == "__main__":
    unittest.main()
