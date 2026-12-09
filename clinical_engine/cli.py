"""Command-line interface.

    python3 -m clinical_engine run [--out outputs/run.json]
    python3 -m clinical_engine timeline --patient P010
    python3 -m clinical_engine query --code HbA1c --from 2026-11-02 --to 2026-11-05
    python3 -m clinical_engine validate
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, List, Optional

from .engine import Engine, RunResult
from .models import load_json
from .retrieval import EvidenceIndex


def _run(data_dir: Path) -> RunResult:
    engine = Engine.from_dir(data_dir)
    patients_path = data_dir / "patients.json"
    patient_ids = [p["patient_id"] for p in load_json(patients_path)] if patients_path.exists() else []
    return engine.run(load_json(data_dir / "clinical_events.json"), patient_ids)


def _emit(data: Any, out: Optional[str]) -> None:
    text = json.dumps(data, indent=2, sort_keys=False)
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out}", file=sys.stderr)
    else:
        print(text)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="clinical_engine")
    parser.add_argument("--data-dir", default=".", help="folder with the JSON inputs (default: .)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="process all events; print final state, transitions and issues")
    run.add_argument("--out", help="write JSON to this file instead of stdout")

    tl = sub.add_parser("timeline", help="chronological, corrected events for one patient")
    tl.add_argument("--patient", required=True)

    q = sub.add_parser("query", help="retrieve evidence by patient/type/code/date range")
    q.add_argument("--patient")
    q.add_argument("--type", dest="event_type")
    q.add_argument("--code", help="lab test, condition, drug or encounter kind")
    q.add_argument("--from", dest="start", help="YYYY-MM-DD or ISO timestamp (inclusive)")
    q.add_argument("--to", dest="end", help="YYYY-MM-DD or ISO timestamp (inclusive)")
    q.add_argument("--text", help="words that must all appear in a note's text")

    sub.add_parser("validate", help="report data-quality issues only")

    args = parser.parse_args(argv)
    result = _run(Path(args.data_dir))

    if args.cmd == "run":
        _emit(result.to_dict(), args.out)
    elif args.cmd == "validate":
        _emit(result.issues, None)
    else:
        index = EvidenceIndex(result.store)
        if args.cmd == "timeline":
            docs = index.timeline(args.patient)
        else:
            docs = index.query(args.patient, args.event_type, args.code, args.start, args.end, args.text)
        _emit([d.to_dict() for d in docs], None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
