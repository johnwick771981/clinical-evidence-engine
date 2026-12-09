# Clinical Evidence Engine

A deterministic, rule-based engine over the synthetic event stream. It uses
only the Python standard library (3.9+): no ML, no LLMs, no third-party packages.

`README.md` is the provided specification and is left unchanged.

## Setup and run

```bash
python3 -m unittest discover -s tests -t . -v      # tests
python3 -m clinical_engine run --out outputs/run.json
python3 -m clinical_engine timeline --patient P010
python3 -m clinical_engine query --code HbA1c --from 2026-11-02 --to 2026-11-05
python3 -m clinical_engine query --patient P004 --type medication
python3 -m clinical_engine validate                # data-quality issues only

# Free-text notes example (structured records + clinical notes + note rules N1–N5)
python3 -m clinical_engine --data-dir examples/notes run --out outputs/notes_run.json
python3 -m clinical_engine --data-dir examples/notes query --code diabetes --patient P102
python3 -m clinical_engine --data-dir examples/notes query --text "metformin stopped"
```

`--data-dir DIR` (before the subcommand) points at another folder of inputs.

## Layout

| File | Responsibility |
|---|---|
| `clinical_engine/models.py` | `Event` model, timestamp parsing, clinical ordering key `(occurred_at, event_id)` |
| `clinical_engine/validation.py` | Envelope validation driven by `schema.json` |
| `clinical_engine/store.py` | Deduplication, non-destructive corrections, data-quality issues |
| `clinical_engine/facts.py` | Resolves rule fields (`latest.X`, `diagnosis.X`, `medication.X`) to facts with evidence |
| `clinical_engine/rules.py` | Rule validation, operator registry, `all`/`any` evaluation, evidence status |
| `clinical_engine/engine.py` | Arrival-order loop, re-evaluation after each event, transitions, final state |
| `clinical_engine/notes.py` + `lexicon.json` | Rule-based note extractor: concepts, negation / uncertainty / history / family / ended context, lab values |
| `clinical_engine/retrieval.py` | Inverted indexes: patient, type, code, note words, date range; timelines |
| `examples/notes/` | Notes example dataset: 13 patients, 18 notes, a correction to a note, rules N1–N5, gold labels |
| `clinical_engine/cli.py` | CLI |
| `tests/test_engine.py` | Dataset scenarios, edge cases, determinism, extensibility, retrieval |
| `tests/test_notes.py` | Extractor behaviour, notes dataset, note corrections, provenance, cross-document retrieval |
| `evaluation/` | Hand-labelled gold data and the evaluation harness |

## How the spec is implemented

- **Arrival order.** Events are processed by `arrival_sequence`. Rules are re-evaluated for the arriving event's patient after every event, and each change is recorded as `fired`, `cleared` or `evidence_updated`.
- **Deduplication.** The first copy of an `event_id` wins. Exact repeats are logged as `duplicate`; repeats whose content differs are logged as `conflicting_duplicate`.
- **Latest.** The original event with the greatest `occurred_at`; ties go to the greatest `event_id`. Arrival order never decides it.
- **Corrections.** Stored separately and layered onto the original payload when it is read, in `(occurred_at, event_id)` order. Because of that, a correction that arrives before its target still applies. A corrected value carries evidence `[original, correction…]`.
- **Missing data.** A null value means the event exists but has no value; it satisfies only `missing_value`. An absent event or a null value never satisfies a comparison. An absent diagnosis is unknown, so `eq resolved` is undecidable rather than false.
- **Medication.** `started` means active. `stopped` or no event means not active.
- **Evidence status** (final state, per patient and rule):
  - `supported`: the rule fired.
  - `not_met`: the data shows the rule does not hold.
  - `insufficient_evidence`: the data needed to decide is absent, null or in the wrong unit.
- **No hardcoded rule IDs.** Operators are registered in `rules.py`, and field namespaces are configured in `facts.py`. Adding a rule only means editing `rules.json`. Adding a document type means adding a namespace entry and the enum value in `schema.json`.
- **Determinism.** Every collection is iterated in sorted order. Tests check that repeated runs produce byte-identical output and that 25 shuffled arrival orders all reach the same final state.

## Free-text clinical notes

The provided dataset has no free text. The brief asks for clinical notes and for findings to be marked historical, negated or uncertain, so notes are supported as a new event type (`note`, payload `{"text": ...}`). The example lives in `examples/notes/`, which has its own `schema.json` with `note` added, so the provided files stay untouched.

**How a note becomes evidence**

1. The store has a *deriver* registered for `note`. When a note is read, `NoteExtractor` turns its **corrected** text into `note_finding` events with IDs like `N106#02`.
2. Each finding keeps:
   - the concept and its category
   - its status: `affirmed`, `negated`, `uncertain`, `historical`, `family`, `resolved` or `stopped`
   - the matched words, the sentence and the character span in the note
   - the triggers that decided the status
   - for labs, the value and unit (`unit_inferred: true` when the note gives no unit)
3. Extraction uses no models. It is a dictionary of concepts plus context triggers in the style of NegEx/ConText (`lexicon.json`). Scope is limited to one sentence and 8 words, and stops at words like "but" or "however". Pseudo-triggers stop "no change" from counting as a negation. When several triggers apply, a fixed order decides: family > negated > ended > uncertain > historical.
4. Results are cached for each set of corrections. A correction to the note's text re-extracts it (P110: N3 fires, then clears when C111 arrives). Evidence for a finding is `[finding, note, corrections…]`.

**Notes never override structured data.** Findings live in their own namespaces: `note.<concept>` holds the status and `note_value.<concept>` holds the lab value. `latest.*`, `diagnosis.*` and `medication.*` still read only structured records. How notes and records relate is decided by explicit rules:

| Rule | Purpose | Example |
|---|---|---|
| N1 | Contradiction: structured diagnosis active, note negates it | P106: `D106` vs "Diabetes ruled out" |
| N2 | Contradiction: metformin started in the record, note says stopped | P101, P103 |
| N3 | Missing evidence: note reports HbA1c ≥ 8% with no structured result | P104 |
| N4 | Uncertain: note suspects diabetes, no structured diagnosis | P104, P107 |
| N5 | Missing evidence: note affirms diabetes, no structured diagnosis | P108, P111 |

Each fact in the output is tagged `provenance: structured_record` or `note_extraction`. Note facts also carry `source_text`, `span` and `triggers`. That makes it clear which observations are documented facts and which were extracted from text, and every rule result is derived from them.

## Expected outcomes (dataset)

| Patient | Scenario | Final alerts |
|---|---|---|
| P001 | correction lowers HbA1c; R2 briefly true until metformin arrives | — |
| P002 | duplicate L02 | R1, R2 |
| P003 | correction arrives before its target | R2 |
| P004 | out-of-order medication events | — |
| P005 | diabetes resolved; HbA1c exactly 8 | R1 |
| P006 | null HbA1c | R2, R4 |
| P007 | older lab arrives late | R2 |
| P008 | low then normal potassium | — |
| P009 | metformin while diabetes is resolved | R3, R5 |
| P010 | value → null → 8.2 via corrections | R1, R2 |

## Evaluation

```bash
python3 -m evaluation.run      # writes outputs/evaluation.md and outputs/evaluation.json
```

The gold labels are in `evaluation/gold.json`. I wrote them by hand from the spec and the raw events, not from engine output.

| Area | Method | Result |
|---|---|---|
| Extraction accuracy | Compare the latest value plus source and correction IDs for 4 fields × 10 patients | 40/40 |
| Extraction completeness | Every input record must be indexed, applied as a correction, or logged as an issue | 41/41 |
| Reasoning accuracy | Final alerts across the patient × rule grid (50 cells) | 100%, P/R 1.00 |
| Temporal reasoning | All 25 alert transitions, each with its evidence IDs, in exact order | exact match |
| Contradiction detection | R5 (metformin while diabetes is resolved), plus 10 injected data faults (conflicting duplicate, orphan / cross-patient / chained / malformed correction, bad type, bad or naive timestamp, missing payload, bad sequence) | P/R 1.00; alerts unchanged by the faults |
| Retrieval | 11 labelled queries (code, patient, type, date range, empty result) | macro P/R 1.00, results in chronological order |
| Traceability | Each observation has a rule, facts, resolvable evidence IDs, and every correction that had arrived by then | 75/75 |
| Consistency | 20 repeated runs; 50 shuffled arrival orders | 1 output hash; 50/50 same final state |
| Note extraction (example set) | 18 notes, 32 labelled findings: exact (concept, status, value) match | P/R 1.00; spans and evidence 32/32 |
| Note extraction (unseen phrasings) | 15 sentences not used to build the lexicon, labelled before running, not tuned on | F1 0.58; concept detection P 1.00 / R 0.94; status accuracy 60% |
| Note rules | Final alerts on the notes dataset, 13 patients × 10 rules | 130/130 |
| Performance | Dataset replicated 1×, 10× and 100×; median of 5 runs; `tracemalloc` for peak memory | ~27k events/s; 4,100 events in ~0.15 s using ~11 MB (Apple Silicon, Python 3.9) |

**Note extraction on unseen phrasings.** The 0.58 F1 is the honest number for language the dictionary wasn't written for. The 7 failures fall into three groups:
- **Missing words:** "Diabetes: negative", "three months ago", "Off metformin", "K 3.4".
- **Family member named without a trigger phrase:** "Mother and sister have hypertension".
- **Scope errors**, the classic NegEx weakness: "No hypoglycemia on insulin" negates insulin, and "Possible hypokalemia, potassium 3.2" makes the potassium value uncertain.

Each failure is fixed with one lexicon entry or a scope rule. They are left unfixed so the score stays a real measure of how the extractor handles new phrasing.

**Caveats.** The perfect scores reflect a small, synthetic dataset whose edge cases were known in advance. They show that the spec is implemented faithfully, not that the engine generalises. The gold labels and the engine were written by the same person, so a misreading of the spec would show up in both. The tests and labels make each such interpretation explicit so a reviewer can check it. Throughput stays flat as the dataset grows because work is per patient. A single patient with a very long history would slow down, because facts are recomputed by scanning that patient's events.

## Technical summary

### Architecture

```
clinical_events.json
      │
      ▼
 SchemaValidator ──invalid──▶ data-quality issues
      │ valid events, sorted by arrival_sequence
      ▼
 EventStore ──duplicates──▶ data-quality issues
   • originals, indexed by patient
   • corrections, indexed by target (kept apart, never merged in place)
   • derivers: note ──NoteExtractor──▶ note_finding events (from corrected text, cached)
      │
      ├──▶ FactResolver  (namespace config: latest.* / diagnosis.* / medication.* / note.* / note_value.*)
      │         │ facts with value, unit, source event, evidence chain
      │         ▼
      │    Rule evaluator  (operator registry, all/any trees, three-valued result)
      │         │
      │         ▼
      │    Engine loop ──▶ transitions (fired / cleared / evidence_updated) + final state
      │
      └──▶ EvidenceIndex  (patient / type / code sets + date filter) ──▶ timeline, query
```

Each layer depends only on the layer above it. Rules don't know about storage, and the store doesn't know about rules.

### Key design decisions

1. **Corrections are applied when an event is read, not by editing it.** The original payload is never changed. Whenever an event is read, its corrections are layered on top in `(occurred_at, event_id)` order. This makes arrival order irrelevant: a correction that arrives before its target still applies. It also keeps the full audit chain (`L10 → C10 → C10B`) available as evidence.
2. **State is recomputed, not updated in place.** After each arrival, the patient's facts are rebuilt from the store. There is no mutable "current value" that could drift out of sync, and replaying the same events gives the same final state by construction. The cost is discussed under trade-offs.
3. **Rule results have three outcomes.** Each leaf returns *satisfied* and *insufficient* separately, which gives `supported`, `not_met` and `insufficient_evidence`. A null or absent value can never make a comparison true, and missing data shows up as missing rather than as "no".
4. **Rules are plain data; operators and namespaces are registries.** No rule ID appears in code. A new rule is a JSON edit. A new operator is one decorated function. A new document type is one `Namespace` entry plus an enum value in the schema. Rules are validated when loaded, so a typo fails at load time, not mid-stream.
5. **Clinical time and arrival time are kept separate.** Arrival order drives *when* rules are re-evaluated and so the transition log. Occurrence time (ties broken by `event_id`) drives *what is true*. Mixing them is the main bug the dataset is designed to catch (P004, P007).
6. **Only the Python standard library.** Nothing to install, no version drift, and the "no ML/LLM" constraint is easy to audit.

### Engineering trade-offs

| Choice | Benefit | Cost |
|---|---|---|
| Recompute facts per arrival | Simple; correct by construction; order-independent | Per patient, about O(events² × rules) over a full history. Fine for real clinical histories, slow for very long ones |
| Evidence is a list of event IDs, not copied text | Small output; always points back to the source record | A reader needs the store or the timeline to see the content (the `facts` block includes the values) |
| Exact match on codes, ignoring case | Predictable and easy to explain | No synonyms: `A1c` won't match `HbA1c` |
| No unit conversion | Never makes up a converted value | A value in another unit is `insufficient_evidence`, not evaluated |
| First copy of a duplicate ID wins | Deterministic for a given arrival order | See the conflicting-duplicates assumption below |
| Search is an exact filter, not a ranking | Precision and recall are well defined; every result is explainable | No relevance score; note words must match exactly (no stemming or fuzzy matching) |

### Handling incomplete, ambiguous and contradictory information

- **Incomplete:** an absent event and a null value are different things. R4 fires only on an existing event with a null value. Comparisons on absent or null data are `insufficient_evidence`, never false positives.
- **Ambiguous:** an absent diagnosis is *unknown*. R5 is not evaluated as "resolved" without an explicit `resolved` record. Wrong units, and timestamps without a timezone, are reported rather than guessed at.
- **Contradictory clinical data:** handled by rules (R5: active metformin with a resolved diabetes diagnosis) and reported with the evidence from both sides (`[M09, D09]`).
- **Contradictory records:**
  - A duplicate event ID with different content is kept as the first copy and reported as `conflicting_duplicate`.
  - Corrections that point at a missing event, at another patient's event, or at another correction are reported and not applied.
  - A later correction overrides an earlier one, but both stay in the evidence.

### Assumptions

- On each arrival, only the arriving event's patient is re-evaluated, since rules apply per patient and cross-patient corrections are rejected.
- **Conflicting duplicates:** keeping the first copy means the final state *can* depend on arrival order in this one case. That is why it is reported instead of resolved silently. The provided duplicate (L02) is identical, so replay invariance holds for the dataset.
- `evidence_updated` is logged when a rule stays true but its evidence changes. P010's R1 does not need this, because it clears and fires again.
- A correction may patch any payload field, including the test or drug name, and the event then counts under the new name.
- Codes and statuses are compared ignoring case and surrounding whitespace.
- Medication statuses `started` and `active` count as active; anything else counts as inactive.

### Limitations

- **Note extraction is dictionary-bound.** It only knows the 7 concepts in `lexicon.json` and their listed synonyms. Status detection uses a fixed word window, so it can over-reach ("No hypoglycemia on insulin") or miss phrasings it has no trigger for (F1 0.58 on unseen phrasings). Sections ("PMH:", "Family history:"), lists and templates are not parsed.
- Note findings are evaluated on a small, self-written corpus; there is no real clinical text to measure against.
- Everything is held in memory: no persistence, no streaming input.
- Rules can't express time windows ("HbA1c ≥ 8 within the last 90 days") or trends ("rising over 3 results").
- No dictionary of code synonyms and no unit conversion.
- Search returns exact matches only, with no ranking.
- The gold labels and the engine were written by the same author (see the evaluation caveats).

### Potential improvements

1. **Incremental indexes:** keep a sorted "latest by (patient, namespace, key)" structure, invalidated when a correction arrives. That makes each arrival about O(log n) and keeps recompute as a test oracle.
2. **Terminology layer:** a synonym dictionary (shaped like LOINC/RxNorm) and a unit conversion table applied at read time, with the original value kept as evidence.
3. **Better note extraction:**
   - section-aware scope: a "Family history:" or "PMH:" heading sets the status for everything under it
   - dependency-free clause splitting on prepositions, so "No hypoglycemia on insulin" stops at "on"
   - post-position temporal triggers ("… ago", "since …")
   - a larger lexicon generated from a terminology source
   - a bigger labelled corpus, scored the same way as `notes_stress.json`
4. **Richer rule language:** temporal operators (`within`, `since`, `count`, `trend`) and rule metadata (`category: contradiction | missing_evidence`, `severity`) so output can be grouped.
5. **Persistence:** an append-only SQLite event log with replay, so state survives restarts and can be audited at any past arrival point.
6. **Stronger testing:** property-based tests that generate random event streams and check order invariance and evidence integrity, plus labels from a second, independent annotator.

