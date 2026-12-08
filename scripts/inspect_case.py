#!/usr/bin/env python3
"""Pre-flight diagnostics for a citation-trace case.

    python3 scripts/inspect_case.py --case /input/case.json

Prints what the case actually contains before any expansion runs: the research
question, the declared output_contract, the seed identifiers found, the material
files that parsed and the ones that did not, and whether the live sources answer.
Use it when a run returns no seed or no data.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ctcore as C  # noqa: E402
import ctsources as S  # noqa: E402
import cttrace as T  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--input", action="append", default=[])
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    case, task_text, task_path, notes, input_dir = T.load_case(args.case, args.input)
    case_safe = T.strip_gold(case)
    case_id = C.first(case_safe.get("case_id"), case_safe.get("caseId"),
                      case_safe.get("id"), "unknown-case")
    question, qsrc = T.extract_question(case_safe, task_text)
    constraints = T.extract_constraints(case_safe)
    fields, spec = C.extract_contract(case)
    hints = T.seed_hints(case_safe, task_text, [])

    roots = []
    for key in ("materials", "material", "data", "files", "corpus", "documents",
                "reference_graph", "inputs", "attachments", "resources"):
        for v in C.as_list(T._dig(case_safe, key)):
            if isinstance(v, str):
                roots.append(v if os.path.isabs(v) else os.path.join(input_dir, v))
    roots += args.input
    if not roots:
        roots = [input_dir]
    local = S.LocalCorpus(roots).load()
    summary = local.summary()

    live = {"tested": False}
    if not args.offline:
        deadline = time.time() + 20
        http = C.Http(os.path.join(tempfile.gettempdir(), "ct-inspect-cache"), T.UA,
                      deadline=deadline, max_calls=4)
        oa = S.OpenAlex(http)
        rec, meta = oa.work("10.1038/nature14539")
        live = {"tested": True, "ok": bool(rec and rec.get("title")),
                "title": (rec or {}).get("title"),
                "calls": http.calls, "errors": http.errors[:2]}

    report = {
        "case_path": os.path.abspath(args.case),
        "case_exists": os.path.exists(args.case),
        "task_md": task_path,
        "case_id": case_id,
        "question": question,
        "question_source": qsrc,
        "output_contract_fields": fields,
        "contract_shape": (type(spec).__name__ if spec is not None else None),
        "constraints": {k: v for k, v in constraints.items() if k != "raw"},
        "seed_hints": hints,
        "material_roots": roots,
        "materials": {"files_scanned": summary["files_scanned"],
                      "records": summary["records"],
                      "edges": summary["edges"],
                      "files": [f["path"] for f in summary["files"]][:40],
                      "errors": summary["errors"][:20],
                      "pdf_notes": summary["pdf_notes"]},
        "live_sources": live,
        "notes": notes,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if hints else 1

    def row(k, v):
        print(f"{k:<24}: {v}")

    print("== case ==")
    row("path", report["case_path"])
    row("case_id", case_id)
    row("task.md", task_path)
    row("question", C.trunc(question, 160))
    row("question source", qsrc)
    print("== output_contract ==")
    row("fields", fields or "(none declared: full canonical result will be written)")
    print("== seed hints ==")
    if hints:
        for h in hints:
            row(h["kind"], f"{h['value']}   (from {h['source']})")
    else:
        print("  none found - pass --seed <DOI|arXiv id|PMID|title>")
    print("== constraints ==")
    for k, v in report["constraints"].items():
        if v not in (None, [], {}):
            row(k, v)
    print("== materials ==")
    row("roots", roots)
    row("files scanned", summary["files_scanned"])
    row("records parsed", summary["records"])
    row("edges declared", summary["edges"])
    for f in summary["files"][:15]:
        print(f"  - {f['path']}  [{f['kind']}, {f['records']} record(s)]")
    for e in summary["errors"][:10]:
        print(f"  ! {e}")
    for n in summary["pdf_notes"][:5]:
        print(f"  ~ {n}")
    print("== live sources ==")
    if live.get("tested"):
        row("OpenAlex", f"ok (sample: {C.trunc(live.get('title'), 60)})" if live.get("ok")
            else "NOT reachable - run with --offline to rely on local material only")
    else:
        row("OpenAlex", "skipped (--offline)")
    if report["notes"]:
        print("== input notes ==")
        for n in report["notes"]:
            print(f"  ! {n}")
    print()
    print("next:")
    print(f"  python3 scripts/cttrace.py --case {args.case} --out /app/output/result.json"
          + (" --offline" if not live.get("ok", True) else ""))
    return 0 if hints else 1


if __name__ == "__main__":
    sys.exit(main())

