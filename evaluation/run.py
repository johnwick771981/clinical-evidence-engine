"""Evaluate the engine against hand-labelled gold data.

    python3 -m evaluation.run            # writes outputs/evaluation.{json,md}

Sections: extraction, reasoning, contradiction / data-quality detection
(including injected faults), retrieval, traceability, consistency and
performance. Gold labels live in evaluation/gold.json and were written by
hand from the spec, not copied from engine output.
"""
from __future__ import annotations

import copy
import hashlib
import json
import platform
import random
import statistics
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set, Tuple

from clinical_engine.engine import Engine, RunResult
from clinical_engine.facts import FactResolver
from clinical_engine.models import load_json
from clinical_engine.retrieval import EvidenceIndex

ROOT = Path(__file__).resolve().parent.parent
GOLD = load_json(Path(__file__).with_name("gold.json"))


def prf(tp: int, fp: int, fn: int) -> Dict[str, float]:
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4)}


def set_metrics(predicted: Iterable, gold: Iterable) -> Dict[str, Any]:
    p, g = set(predicted), set(gold)
    out = prf(len(p & g), len(p - g), len(g - p))
    out.update({"tp": len(p & g), "fp": len(p - g), "fn": len(g - p),
                "false_positives": sorted(map(str, p - g)), "false_negatives": sorted(map(str, g - p))})
    return out


# --------------------------------------------------------------------------- extraction

def eval_extraction(result: RunResult, records: List[dict]) -> Dict[str, Any]:
    resolver = FactResolver(result.store)
    cells, correct, errors = 0, 0, []
    for pid, fields in GOLD["facts"].items():
        for field, expected in fields.items():
            fact = resolver.resolve(pid, field)
            got = [fact.value, list(fact.evidence)] if fact.exists else None
            cells += 1
            if got == expected:
                correct += 1
            else:
                errors.append({"patient": pid, "field": field, "expected": expected, "got": got})

    # Completeness: every input record must end up somewhere observable.
    store = result.store
    originals = sum(len(store.originals(p)) for p in store.patients())
    applied = {c for p in store.patients() for e in store.originals(p) for c in store.effective(e).corrections}
    logged = [i for i in result.issues if i["type"] in
              ("duplicate", "conflicting_duplicate", "invalid_event", "invalid_correction")]
    unresolved = [i for i in result.issues if i["type"] in
                  ("unresolved_correction", "cross_patient_correction", "correction_targets_correction")]
    accounted = originals + len(applied) + len(logged) + len(unresolved)
    return {
        "fact_accuracy": round(correct / cells, 4),
        "facts_checked": cells,
        "fact_errors": errors,
        "records_in": len(records),
        "records_accounted_for": accounted,
        "completeness": round(accounted / len(records), 4),
        "breakdown": {"original_events": originals, "corrections_applied": len(applied),
                      "logged_duplicates_or_invalid": len(logged), "unapplied_corrections": len(unresolved)},
    }


# --------------------------------------------------------------------------- reasoning

def alert_cells(alerts: Dict[str, List[str]], rules: Iterable[str] = None) -> Set[Tuple[str, str]]:
    return {(p, r) for p, rs in alerts.items() for r in rs if rules is None or r in rules}


def eval_reasoning(result: RunResult, rule_ids: List[str]) -> Dict[str, Any]:
    predicted = alert_cells(result.active_alerts())
    gold = alert_cells(GOLD["final_alerts"])
    universe = len(GOLD["final_alerts"]) * len(rule_ids)
    m = set_metrics(predicted, gold)
    tn = universe - m["tp"] - m["fp"] - m["fn"]
    m["accuracy"] = round((m["tp"] + tn) / universe, 4)
    m["cells"] = universe

    got_t = [(t["trigger_event_id"], t["patient_id"], t["rule_id"], t["transition"], tuple(t["evidence"]))
             for t in result.transitions]
    gold_t = [tuple(t[:4]) + (tuple(t[4]),) for t in GOLD["transitions"]]
    tm = set_metrics(got_t, gold_t)
    tm["exact_sequence_match"] = got_t == gold_t
    return {"final_alerts": m, "transitions": tm}


# --------------------------------------------------------------------------- contradictions / faults

FAULTS = [
    ({"event_id": "L05", "patient_id": "P005", "event_type": "lab_result", "occurred_at": "2026-11-06T09:00:00Z",
      "arrival_sequence": 101, "payload": {"test": "HbA1c", "value": 12, "unit": "%"}}, "conflicting_duplicate"),
    ({"event_id": "C_ORPHAN", "patient_id": "P002", "event_type": "correction", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 102, "payload": {"target_event_id": "L999", "patch": {"value": 1}}}, "unresolved_correction"),
    ({"event_id": "C_XPAT", "patient_id": "P001", "event_type": "correction", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 103, "payload": {"target_event_id": "L02", "patch": {"value": 1}}}, "cross_patient_correction"),
    ({"event_id": "C_CC", "patient_id": "P001", "event_type": "correction", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 104, "payload": {"target_event_id": "C01", "patch": {"patch": {}}}}, "correction_targets_correction"),
    ({"event_id": "C_NOPATCH", "patient_id": "P003", "event_type": "correction", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 105, "payload": {"target_event_id": "L03"}}, "invalid_correction"),
    ({"event_id": "BAD_TYPE", "patient_id": "P004", "event_type": "vitals", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 106, "payload": {}}, "invalid_event"),
    ({"event_id": "BAD_DATE", "patient_id": "P004", "event_type": "lab_result", "occurred_at": "yesterday",
      "arrival_sequence": 107, "payload": {"test": "HbA1c", "value": 9, "unit": "%"}}, "invalid_event"),
    ({"event_id": "NAIVE_TS", "patient_id": "P004", "event_type": "lab_result", "occurred_at": "2026-11-09T09:00:00",
      "arrival_sequence": 108, "payload": {"test": "HbA1c", "value": 9, "unit": "%"}}, "invalid_event"),
    ({"event_id": "NO_PAYLOAD", "patient_id": "P004", "event_type": "lab_result", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 109}, "invalid_event"),
    ({"event_id": "BAD_SEQ", "patient_id": "P004", "event_type": "lab_result", "occurred_at": "2026-11-09T09:00:00Z",
      "arrival_sequence": 0, "payload": {"test": "HbA1c", "value": 9, "unit": "%"}}, "invalid_event"),
]
BASELINE_ISSUES = {("duplicate", "L02")}


def eval_contradictions(engine: Engine, records: List[dict], patients: List[str],
                        result: RunResult) -> Dict[str, Any]:
    rules = GOLD["contradiction_rules"]
    clinical = set_metrics(alert_cells(result.active_alerts(), rules), alert_cells(GOLD["final_alerts"], rules))

    faulty = copy.deepcopy(records) + [copy.deepcopy(f) for f, _ in FAULTS]
    faulted = engine.run(faulty, patients)
    detected = {(i["type"], i.get("event_id")) for i in faulted.issues}
    expected = {(kind, f["event_id"]) for f, kind in FAULTS} | BASELINE_ISSUES
    dq = set_metrics(detected, expected)
    dq["injected_faults"] = len(FAULTS)
    return {
        "clinical_contradictions": {"rules": rules, **clinical},
        "data_quality_fault_injection": dq,
        "final_alerts_unchanged_under_faults": faulted.active_alerts() == GOLD["final_alerts"],
    }


# --------------------------------------------------------------------------- retrieval

def eval_retrieval(result: RunResult) -> Dict[str, Any]:
    index = EvidenceIndex(result.store)
    per_query, ps, rs = [], [], []
    tp = fp = fn = 0
    for q in GOLD["retrieval_queries"]:
        got = [d.event.event_id for d in index.query(**q["args"])]
        m = set_metrics(got, q["relevant"])
        chronological = got == [d.event.event_id for d in
                                sorted(index.query(**q["args"]), key=lambda d: d.event.order_key)]
        per_query.append({"query": q["name"], "args": q["args"], "retrieved": got,
                          "precision": m["precision"], "recall": m["recall"], "chronological": chronological})
        ps.append(m["precision"]); rs.append(m["recall"])
        tp += m["tp"]; fp += m["fp"]; fn += m["fn"]

    timeline = index.timeline("P010")
    corrected_value_served = timeline[-1].payload.get("value") == 8.2 and timeline[-1].corrections == ("C10", "C10B")
    return {
        "queries": len(per_query),
        "macro_precision": round(statistics.mean(ps), 4),
        "macro_recall": round(statistics.mean(rs), 4),
        "micro": prf(tp, fp, fn),
        "corrected_values_served": corrected_value_served,
        "per_query": per_query,
    }


# --------------------------------------------------------------------------- traceability

def eval_traceability(result: RunResult, records: List[dict]) -> Dict[str, Any]:
    known_ids = {r["event_id"] for r in records if isinstance(r, dict) and "event_id" in r}
    store = result.store
    observations = list(result.transitions)
    for pid, state in result.final_state.items():
        for rid, r in state["rules"].items():
            observations.append({"patient_id": pid, "rule_id": rid, "transition": r["status"],
                                 "evidence": r["evidence"], "facts": r["facts"], "status": r["status"]})

    checks = {"has_rule": 0, "has_facts": 0, "evidence_ids_resolve": 0,
              "positive_has_evidence": 0, "evidence_includes_all_corrections": 0}
    positives = 0
    failures = []
    for o in observations:
        ok_rule = bool(o.get("rule_id"))
        ok_facts = bool(o.get("facts"))
        ok_ids = all(e in known_ids for e in o["evidence"])
        is_positive = o["transition"] in ("fired", "evidence_updated", "supported")
        # A transition can only cite corrections that had arrived by then;
        # final-state observations must cite all of them.
        as_of = o.get("arrival_sequence", float("inf"))
        ok_chain = True
        for f in o["facts"]:
            if f["source_event_id"]:
                src = store.get(f["source_event_id"])
                expected = [src.event_id] + [c.event_id for c in store.corrections_for(src)
                                             if c.arrival_sequence <= as_of]
                ok_chain &= f["evidence"] == expected
        checks["has_rule"] += ok_rule
        checks["has_facts"] += ok_facts
        checks["evidence_ids_resolve"] += ok_ids
        checks["evidence_includes_all_corrections"] += ok_chain
        if is_positive:
            positives += 1
            checks["positive_has_evidence"] += bool(o["evidence"])
        if not (ok_rule and ok_facts and ok_ids and ok_chain and (not is_positive or o["evidence"])):
            failures.append(o)

    rates = {k: round(v / (positives if k == "positive_has_evidence" else len(observations)), 4)
             for k, v in checks.items()}
    return {"observations": len(observations), "positive_observations": positives,
            "rates": rates, "failures": failures[:10]}


# --------------------------------------------------------------------------- free-text notes

NOTES_DIR = ROOT / "examples" / "notes"


def score_findings(predicted: Dict[str, List[list]], gold: Dict[str, List[list]]) -> Dict[str, Any]:
    """Finding-, concept- and assertion-level scores over documents keyed by ID."""
    def full(d):
        return {(doc, c, s, None if v is None else round(float(v), 3)) for doc, fs in d.items() for c, s, v in fs}

    def concepts(d):
        return {(doc, c): s for doc, fs in d.items() for c, s, _ in fs}

    pc, gc = concepts(predicted), concepts(gold)
    shared = set(pc) & set(gc)
    exact = set_metrics(full(predicted), full(gold))
    return {
        "finding_exact": {k: exact[k] for k in ("precision", "recall", "f1", "tp", "fp", "fn")},
        "concept_detection": {k: v for k, v in set_metrics(pc, gc).items() if k in ("precision", "recall", "f1")},
        "assertion_accuracy": round(sum(pc[k] == gc[k] for k in shared) / len(shared), 4) if shared else None,
        "errors": {"spurious": exact["false_positives"], "missed_or_wrong": exact["false_negatives"]},
    }


def eval_notes() -> Dict[str, Any]:
    engine = Engine.from_dir(NOTES_DIR)
    gold = load_json(NOTES_DIR / "gold.json")
    result = engine.run(load_json(NOTES_DIR / "clinical_events.json"))
    store = result.store

    predicted: Dict[str, List[list]] = {}
    spans_ok = spans_total = 0
    for pid in store.patients():
        for note in store.originals(pid, "note"):
            text = store.effective(note).payload["text"]
            predicted[note.event_id] = []
            for f in store.effective_events(pid, "note_finding"):
                if f.event.derived_from != note.event_id:
                    continue
                p = f.payload
                predicted[note.event_id].append([p["concept"], p["status"], p.get("value")])
                s, e = p["span"]
                spans_total += 1
                spans_ok += text[s:e] == p["matched_text"] and note.event_id in f.evidence

    extractor = engine.derivers["note"].__self__
    stress_cases = load_json(Path(__file__).with_name("notes_stress.json"))["cases"]
    stress_pred = {str(i): [[f["concept"], f["status"], f.get("value")] for f in extractor.extract(c["text"])]
                   for i, c in enumerate(stress_cases)}
    stress_gold = {str(i): c["findings"] for i, c in enumerate(stress_cases)}
    stress = score_findings(stress_pred, stress_gold)
    stress["failing_cases"] = [{"text": c["text"], "expected": c["findings"], "got": stress_pred[str(i)]}
                               for i, c in enumerate(stress_cases) if stress_pred[str(i)] != c["findings"]]

    rule_ids = [r.id for r in engine.rules]
    alerts = set_metrics(alert_cells(result.active_alerts()), alert_cells(gold["final_alerts"]))
    universe = len(gold["final_alerts"]) * len(rule_ids)
    alerts["accuracy"] = round((universe - alerts["fp"] - alerts["fn"]) / universe, 4)
    alerts["cells"] = universe
    return {
        "example_dataset": {
            "notes": len(predicted),
            **score_findings(predicted, gold["findings"]),
            "final_alerts": {k: alerts[k] for k in ("accuracy", "precision", "recall", "cells",
                                                    "false_positives", "false_negatives")},
            "spans_and_evidence_traceable": f"{spans_ok}/{spans_total}",
        },
        "unseen_phrasings": {"cases": len(stress_cases), **stress},
    }


# --------------------------------------------------------------------------- consistency

def digest(result: RunResult) -> str:
    return hashlib.sha256(json.dumps(result.to_dict(), sort_keys=True).encode()).hexdigest()


def eval_consistency(engine: Engine, records: List[dict], patients: List[str],
                     repeats: int = 20, shuffles: int = 50) -> Dict[str, Any]:
    digests = {digest(engine.run(copy.deepcopy(records), patients)) for _ in range(repeats)}
    base_final = engine.run(records, patients).final_state
    rng = random.Random(20261209)
    same = 0
    for _ in range(shuffles):
        shuffled = copy.deepcopy(records)
        seqs = [r["arrival_sequence"] for r in shuffled]
        rng.shuffle(seqs)
        for r, s in zip(shuffled, seqs):
            r["arrival_sequence"] = s
        same += engine.run(shuffled, patients).final_state == base_final
    return {
        "repeated_runs": repeats,
        "distinct_output_digests": len(digests),
        "identical_across_repeats": len(digests) == 1,
        "shuffled_arrival_orders": shuffles,
        "final_state_identical_after_shuffle": same,
    }


# --------------------------------------------------------------------------- performance

def scale(records: List[dict], copies: int) -> List[dict]:
    out = []
    step = max(r["arrival_sequence"] for r in records)
    for k in range(copies):
        for r in records:
            c = copy.deepcopy(r)
            c["event_id"] += f"_{k}"
            c["patient_id"] += f"_{k}"
            c["arrival_sequence"] += k * step
            if "target_event_id" in c["payload"]:
                c["payload"]["target_event_id"] += f"_{k}"
            out.append(c)
    return out


def eval_performance(engine: Engine, records: List[dict], sizes=(1, 10, 100), runs: int = 5) -> Dict[str, Any]:
    rows = []
    for copies in sizes:
        data = scale(records, copies)
        times = []
        for _ in range(runs):
            t0 = time.perf_counter()
            res = engine.run(data)
            times.append(time.perf_counter() - t0)
        tracemalloc.start()
        engine.run(data)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        expected = {f"{p}_{k}": a for k in range(copies) for p, a in GOLD["final_alerts"].items()}
        median = statistics.median(times)
        rows.append({
            "patients": 10 * copies,
            "events": len(data),
            "median_seconds": round(median, 4),
            "events_per_second": int(len(data) / median),
            "peak_memory_mb": round(peak / 1e6, 2),
            "alerts_correct_at_scale": res.active_alerts() == expected,
        })
    return {"runs_per_size": runs, "results": rows}


# --------------------------------------------------------------------------- report

def to_markdown(report: Dict[str, Any]) -> str:
    ex, rs, ct, rt, tr, cs, pf = (report[k] for k in
                                  ("extraction", "reasoning", "contradictions", "retrieval",
                                   "traceability", "consistency", "performance"))
    fa, tt = rs["final_alerts"], rs["transitions"]
    dq, cc = ct["data_quality_fault_injection"], ct["clinical_contradictions"]
    lines = [
        "# Evaluation results",
        "",
        f"Generated by `python3 -m evaluation.run` on Python {report['environment']['python']} "
        f"({report['environment']['platform']}). Gold labels: `evaluation/gold.json` (hand-labelled).",
        "",
        "| Area | Metric | Result |",
        "|---|---|---|",
        f"| Extraction | fact accuracy (value + source + corrections) | {ex['fact_accuracy']:.0%} of {ex['facts_checked']} |",
        f"| Extraction | input records accounted for | {ex['records_accounted_for']}/{ex['records_in']} |",
        f"| Reasoning | final alerts (patient × rule) | accuracy {fa['accuracy']:.0%}, P {fa['precision']:.2f}, R {fa['recall']:.2f} over {fa['cells']} cells |",
        f"| Reasoning | alert transitions incl. evidence IDs | P {tt['precision']:.2f}, R {tt['recall']:.2f}, exact sequence: {tt['exact_sequence_match']} |",
        f"| Contradictions | clinical ({', '.join(cc['rules'])}) | P {cc['precision']:.2f}, R {cc['recall']:.2f} |",
        f"| Contradictions | injected data faults ({dq['injected_faults']}) | P {dq['precision']:.2f}, R {dq['recall']:.2f}; alerts unchanged: {ct['final_alerts_unchanged_under_faults']} |",
        f"| Retrieval | {rt['queries']} labelled queries | macro P {rt['macro_precision']:.2f}, macro R {rt['macro_recall']:.2f} |",
        f"| Retrieval | corrected values returned | {rt['corrected_values_served']} |",
        f"| Traceability | observations with rule, facts, resolvable IDs, full correction chain | "
        f"{min(v for k, v in tr['rates'].items() if k != 'positive_has_evidence'):.0%} of {tr['observations']} |",
        f"| Traceability | positive observations with evidence | {tr['rates']['positive_has_evidence']:.0%} of {tr['positive_observations']} |",
        f"| Consistency | {cs['repeated_runs']} repeated runs | {cs['distinct_output_digests']} distinct output digest(s) |",
        f"| Consistency | shuffled arrival orders | {cs['final_state_identical_after_shuffle']}/{cs['shuffled_arrival_orders']} same final state |",
        "",
        "## Performance",
        "",
        f"Median of {pf['runs_per_size']} runs; the dataset is replicated with renamed IDs to scale it.",
        "",
        "| Patients | Events | Median time (s) | Events/s | Peak memory (MB) | Alerts correct |",
        "|---|---|---|---|---|---|",
    ]
    for r in pf["results"]:
        lines.append(f"| {r['patients']} | {r['events']} | {r['median_seconds']} | {r['events_per_second']} | "
                     f"{r['peak_memory_mb']} | {r['alerts_correct_at_scale']} |")
    nd, ns = report["notes"]["example_dataset"], report["notes"]["unseen_phrasings"]
    lines += [
        "", "## Free-text notes", "",
        "Two sets: the example notes dataset (`examples/notes/`, written alongside the lexicon) and "
        "`evaluation/notes_stress.json` (phrasings not used to build the lexicon, labelled before running, not tuned on).",
        "",
        "| Set | Finding exact P / R / F1 | Concept detection P / R | Assertion accuracy |",
        "|---|---|---|---|",
    ]
    for name, s in ((f"Example dataset ({nd['notes']} notes)", nd), (f"Unseen phrasings ({ns['cases']} sentences)", ns)):
        fe, cd = s["finding_exact"], s["concept_detection"]
        lines.append(f"| {name} | {fe['precision']:.2f} / {fe['recall']:.2f} / {fe['f1']:.2f} | "
                     f"{cd['precision']:.2f} / {cd['recall']:.2f} | {s['assertion_accuracy']:.0%} |")
    lines += [
        "",
        f"Note rules on the example dataset: final alerts accuracy {nd['final_alerts']['accuracy']:.0%} over "
        f"{nd['final_alerts']['cells']} cells; spans and evidence traceable {nd['spans_and_evidence_traceable']}.",
        "",
        "Failing unseen phrasings:",
        "",
        "| Text | Expected | Got |",
        "|---|---|---|",
    ]
    for c in ns["failing_cases"]:
        lines.append(f"| {c['text']} | {c['expected']} | {c['got']} |")
    lines += ["", "## Retrieval per query", "", "| Query | Precision | Recall | Chronological |", "|---|---|---|---|"]
    for q in rt["per_query"]:
        lines.append(f"| {q['query']} | {q['precision']:.2f} | {q['recall']:.2f} | {q['chronological']} |")
    problems = ex["fact_errors"] + fa["false_positives"] + fa["false_negatives"] + tt["false_positives"] \
        + tt["false_negatives"] + dq["false_positives"] + dq["false_negatives"] + tr["failures"]
    lines += ["", "## Errors", "", "None." if not problems else "```\n" + json.dumps(problems, indent=2) + "\n```", ""]
    return "\n".join(lines)


def main() -> int:
    engine = Engine.from_dir(ROOT)
    records = load_json(ROOT / "clinical_events.json")
    patients = [p["patient_id"] for p in load_json(ROOT / "patients.json")]
    result = engine.run(copy.deepcopy(records), patients)
    rule_ids = [r.id for r in engine.rules]

    report = {
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "extraction": eval_extraction(result, records),
        "reasoning": eval_reasoning(result, rule_ids),
        "contradictions": eval_contradictions(engine, records, patients, result),
        "retrieval": eval_retrieval(result),
        "traceability": eval_traceability(result, records),
        "notes": eval_notes(),
        "consistency": eval_consistency(engine, records, patients),
        "performance": eval_performance(engine, records),
    }
    out = ROOT / "outputs"
    out.mkdir(exist_ok=True)
    (out / "evaluation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md = to_markdown(report)
    (out / "evaluation.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
