# Clinical Evidence Engine

This engine reads a stream of patient events: lab results, diagnoses, medications, corrections and clinical notes. It checks each patient against a set of rules and reports which rules are true, when they became true, and which records prove it.

It is fully rule-based. There is no machine learning, no LLM and nothing to install. It needs only Python 3.9 or newer.

The original assignment brief is in [`SPEC.md`](SPEC.md).

---

## Quick start

```bash
# Run the tests
python3 -m unittest discover -s tests -t .

# Run the engine on the dataset
python3 -m clinical_engine run --out outputs/run.json

# Show one patient's history
python3 -m clinical_engine timeline --patient P010

# Search for records
python3 -m clinical_engine query --code HbA1c --from 2026-11-02 --to 2026-11-05
python3 -m clinical_engine query --patient P004 --type medication

# List data problems (duplicates, bad corrections, etc.)
python3 -m clinical_engine validate

# Run the evaluation
python3 -m evaluation.run
```

To use the clinical notes example, add `--data-dir examples/notes` before the command:

```bash
python3 -m clinical_engine --data-dir examples/notes run --out outputs/notes_run.json
python3 -m clinical_engine --data-dir examples/notes query --text "metformin stopped"
```

---

## How it works

```
events ──▶ check format ──▶ store ──▶ work out facts ──▶ check rules ──▶ alerts + evidence
                               │
                               └──▶ search index ──▶ timeline / query
```

1. **Check format.** Each event is checked against `schema.json`. Broken events are reported and skipped.
2. **Store.** Events are kept as they arrive. Duplicates are dropped. Corrections are kept separately and are never written over the original.
3. **Work out facts.** For a rule field such as `latest.HbA1c`, the engine finds the right record and applies any corrections to it.
4. **Check rules.** Each rule in `rules.json` is checked. The answer is one of:
   - **supported**: the rule is true.
   - **not_met**: the data shows the rule is false.
   - **insufficient_evidence**: the data needed to decide is missing.
5. **Report.** Every time a rule's result changes, the engine logs it with the IDs of the records behind it.

---

## The main rules the engine follows

| Situation | What the engine does |
|---|---|
| Events arrive out of order | Uses the clinical time (`occurred_at`) to decide what is "latest", not the arrival order |
| Two events at the same time | The one with the larger `event_id` counts as later |
| Same event sent twice | Keeps the first copy. If the copies differ, it reports them as a conflict |
| A correction arrives | Applies it on top of the original, which stays unchanged. Both IDs are shown as evidence |
| A correction arrives before its target | Still applies once the target shows up |
| A value is `null` | The record exists but has no value. It only matches `missing_value` |
| A record is missing completely | The result is "insufficient evidence", never a false alarm |
| A unit doesn't match | No conversion is attempted, so the result is "insufficient evidence" |
| Medication status | `started` means active. `stopped` or no record means not active |

No rule IDs are written into the code. To add a rule, you only edit `rules.json`.

---

## Expected results

| Patient | What the case tests | Final alerts |
|---|---|---|
| P001 | A correction lowers HbA1c. R2 fires briefly until metformin arrives | none |
| P002 | Duplicate event | R1, R2 |
| P003 | A correction arrives before its target | R2 |
| P004 | Medication events out of order | none |
| P005 | Diabetes resolved, HbA1c exactly 8 | R1 |
| P006 | HbA1c value is null | R2, R4 |
| P007 | An older lab arrives late | R2 |
| P008 | Low potassium, then normal | none |
| P009 | Metformin while diabetes is resolved | R3, R5 |
| P010 | Value changed, then nulled, then set to 8.2 by corrections | R1, R2 |

---

## Clinical notes

The main dataset has no free text, so I added a separate example in `examples/notes/` (13 patients, 18 notes).

**What happens to a note:**

1. The note text, after any corrections, is scanned for known terms: diabetes, hypertension, hypokalemia, metformin, insulin, HbA1c and potassium.
2. Each term found is labelled with a status based on the words around it:

   | Note says | Status |
   |---|---|
   | "Patient has diabetes" | affirmed |
   | "Diabetes ruled out" | negated |
   | "Possible diabetes" | uncertain |
   | "History of diabetes" | historical |
   | "Mother has diabetes" | family |
   | "Metformin stopped" | stopped |

3. Lab values are picked up too. For example, "HbA1c 8.4%" gives the value 8.4 and the unit %.
4. Every finding records the exact text and position in the note, so you can check it.

The word lists are in `clinical_engine/lexicon.json`. They follow the NegEx approach: a trigger word affects up to 8 words nearby, and the scope stops at words like "but" or "however".

**Notes never overwrite structured records.** Note findings have their own fields (`note.*` and `note_value.*`). Five extra rules compare the two:

| Rule | Checks for | Example |
|---|---|---|
| N1 | The record says diabetes, the note says it was ruled out | P106 |
| N2 | The record says metformin started, the note says stopped | P101, P103 |
| N3 | The note reports HbA1c ≥ 8%, but there is no lab result | P104 |
| N4 | The note suspects diabetes, but there is no diagnosis | P104, P107 |
| N5 | The note confirms diabetes, but there is no diagnosis | P108, P111 |

---

## Evaluation

Run `python3 -m evaluation.run`. Results go to `outputs/evaluation.md`. The expected answers are in `evaluation/gold.json`, and I wrote them by hand from the spec.

| What was checked | Result |
|---|---|
| Correct latest value for each patient and field | 40/40 |
| Every input record accounted for | 41/41 |
| Correct final alerts (10 patients × 5 rules) | 50/50 |
| Every alert change, in the right order, with the right evidence | 25/25 |
| Data faults detected (10 injected problems) | 10/10, alerts unaffected |
| Search queries | 11/11 correct |
| Every alert traceable to its source records | 75/75 |
| Same output on repeated and shuffled runs | 20/20 and 50/50 |
| Note findings on the notes example | 32/32 |
| Note findings on 15 new sentences I didn't tune for | F1 0.58 |
| Speed | about 27,000 events per second |

**A note on these numbers.** The dataset is small, and its tricky cases were known in advance, so the perfect scores show the spec is followed correctly. They don't show that the engine would handle real-world data. The 0.58 score on new sentences is the more honest measure of the note extractor. It misses phrasings it has no words for, like "Off metformin" or "K 3.4", and it sometimes applies a negation too widely. For example, in "No hypoglycemia on insulin" it also negates insulin.

---

## Project layout

```
clinical_engine/
  models.py       Event data model and timestamp handling
  validation.py   Checks events against schema.json
  store.py        Stores events, removes duplicates, applies corrections
  facts.py        Finds the value for each rule field
  rules.py        Loads and evaluates rules
  engine.py       Main loop: process events, log alert changes
  notes.py        Extracts findings from clinical notes
  lexicon.json    Word lists used by notes.py
  retrieval.py    Search and timelines
  cli.py          Command-line interface
tests/            49 unit tests
evaluation/       Expected answers and the evaluation script
examples/notes/   Example dataset with clinical notes
outputs/          Generated results
```

---

## Design choices

- **Facts are recalculated after every event** instead of being updated in place. That is simpler and can't drift out of sync. The cost is speed for patients with very long histories.
- **Corrections are applied when a record is read**, so the original is never lost and the full history stays visible.
- **There are three possible answers, not two.** "We don't know" is kept separate from "no", so missing data never looks like a negative result.
- **Rules are data.** New rules, operators and record types can be added without changing the core logic.
- **Only the Python standard library is used.** There is nothing to install, and it's easy to confirm that no AI models are involved.

## Limitations

- The note extractor only knows 7 terms and the word lists in `lexicon.json`.
- Rules can't express time windows ("in the last 90 days") or trends ("rising").
- There are no synonyms (`A1c` won't match `HbA1c`) and no unit conversion.
- Everything runs in memory, with no database.
- The expected answers and the engine were written by the same person.

## Possible improvements

- Faster incremental updates for patients with very long histories
- A synonym dictionary and unit conversion
- Better note handling: section headings ("Family history:"), more trigger words, tighter negation scope
- Time-based rule operators (`within`, `trend`)
- Saving events to a database so state survives a restart
- More test data, labelled by someone else
