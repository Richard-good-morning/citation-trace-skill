#!/usr/bin/env python3
"""Self-check for a citation-trace result.

    python3 scripts/selfcheck.py --result /app/output/result.json --case /input/case.json

Checks are the ones a reviewer can also perform by hand: is the JSON valid, does it
carry case_id and every declared output_contract field, is every candidate traceable
to a source, are ranks and scores consistent, do edge endpoints and path hops exist,
and does the declared state match the amount of evidence actually present.

Exit code 0 = pass (warnings allowed), 1 = a hard check failed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import ctcore as C  # noqa: E402


def check(result, case_path):
    problems, warnings = [], []
    if not isinstance(result, dict):
        return ["result is not a JSON object"], warnings

    payload = result
    if "_canonical_result" in result:
        canonical = result["_canonical_result"]
        cov = result.get("_contract_coverage") or {}
        for field in cov.get("declared_fields") or []:
            if field not in result:
                problems.append(f"declared output_contract field missing: {field}")
        payload = canonical
    else:
        canonical = result
        cov = {}

    case_id = result.get("case_id") or canonical.get("case_id")
    if not case_id:
        problems.append("missing case_id")

    if case_path and os.path.exists(case_path):
        try:
            case = json.loads(open(case_path, encoding="utf-8").read())
        except Exception as exc:
            warnings.append(f"case file unreadable ({exc}); contract cross-check skipped")
            case = None
        if isinstance(case, dict):
            declared, _ = C.extract_contract(case)
            declared = [f for f in declared if f not in ("_canonical_result",)]
            missing = [f for f in declared if f not in result and f not in canonical]
            if missing:
                problems.append(f"case declares fields absent from result.json: {missing}")
    else:
        warnings.append("case file not supplied; contract cross-check skipped")

    candidates = canonical.get("candidates") or []
    seed = canonical.get("seed") or {}
    resolved = seed.get("resolved") or {}
    status = canonical.get("status") or {}
    state = status.get("state", "")

    if state in ("ok", "partial") and not candidates:
        problems.append(f"state={state} but candidates is empty")
    if state in ("no_seed", "no_data") and candidates:
        warnings.append(f"state={state} yet {len(candidates)} candidates are present")

    if not resolved.get("title") and not resolved.get("doi"):
        if state not in ("no_seed",):
            problems.append("seed.resolved has neither title nor DOI but state is not no_seed")

    ids = {c.get("node_id") for c in candidates}
    ids |= {n.get("node_id") for n in (canonical.get("nodes") or [])}
    if resolved.get("node_id"):
        ids.add(resolved["node_id"])

    ranks = [c.get("rank") for c in candidates]
    if ranks and ranks != list(range(1, len(candidates) + 1)):
        problems.append(f"ranks are not 1..n: {ranks[:8]}")

    scores = [c.get("relevance") for c in candidates]
    if any(s is None for s in scores):
        problems.append("a candidate has no relevance score")
    elif scores != sorted(scores, reverse=True):
        problems.append("candidates are not sorted by descending relevance")

    seen_doi = {}
    for c in candidates:
        tag = c.get("node_id") or c.get("title")
        if not (c.get("title") or c.get("doi")):
            problems.append(f"candidate {tag} has neither title nor DOI")
        evidence = c.get("evidence") or c.get("sources") or []
        if not evidence:
            problems.append(f"candidate {tag} has no evidence/source record")
        else:
            if not any((e.get("url") or e.get("source_id")) for e in evidence):
                problems.append(f"candidate {tag} evidence has no URL or source id")
        if not (c.get("relevance_reasons") or []):
            warnings.append(f"candidate {tag} has no relevance reasons")
        doi = C.norm_doi(c.get("doi"))
        if doi:
            if doi in seen_doi:
                problems.append(f"duplicate DOI survived de-duplication: {doi} "
                                f"({seen_doi[doi]} and {tag})")
            seen_doi[doi] = tag
        if c.get("is_retracted"):
            warnings.append(f"retracted work present: {C.trunc(c.get('title'), 90)}")

    for e in canonical.get("edges") or []:
        if e.get("citing_node") not in ids or e.get("cited_node") not in ids:
            problems.append(f"edge {e.get('edge_id')} references a node outside the result set")

    for path in canonical.get("paths") or []:
        hops = path.get("hops") or []
        if not hops:
            if path.get("complete") is not False:
                problems.append(f"path {path.get('target')} has no hops but is not marked incomplete")
            continue
        if not path.get("target_title") and not path.get("target_doi"):
            warnings.append(f"path {path.get('target')} has no target title/DOI")
        for a, b in zip(hops, hops[1:]):
            if a.get("to") != b.get("from"):
                problems.append(f"path hops are not contiguous: {a.get('to')} != {b.get('from')}")
        for hop in hops:
            if hop.get("citation_direction") not in ("forward", "backward"):
                problems.append(f"hop direction invalid: {hop.get('citation_direction')}")
            if not (hop.get("sources") or (hop.get("evidence") or {}).get("url")):
                warnings.append("a path hop carries no source")

    for m in (canonical.get("identity_merges") or {}).get("applied") or []:
        if m.get("merged") in ids:
            problems.append(f"merged-away node {m.get('merged')} still appears in the result")
        if m.get("kept") and m["kept"] not in ids:
            warnings.append(f"merge keeps node {m.get('kept')} which is not in the result")

    for artifact, path in (canonical.get("artifacts") or {}).items():
        if artifact == "cache_dir":
            continue
        if isinstance(path, str) and path and not os.path.exists(path):
            warnings.append(f"declared artifact missing on disk: {artifact}={path}")

    if not cov:
        warnings.append("result carries no _contract_coverage block "
                        "(case declared no output_contract, or projection was skipped)")
    elif cov.get("unmapped"):
        warnings.append(f"unmapped contract fields: {cov['unmapped']}")

    for key in ("status", "uncertainty", "coverage", "sources"):
        if key not in canonical:
            problems.append(f"top-level field missing: {key}")

    completed = status.get("completed") or []
    if state == "ok" and not completed:
        warnings.append("state=ok but status.completed is empty")

    return problems, warnings


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", default="/app/output/result.json")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not os.path.exists(args.result):
        print(json.dumps({"ok": False, "error": f"result not found: {args.result}"}))
        return 1
    try:
        result = json.loads(open(args.result, encoding="utf-8").read())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"invalid JSON: {exc}"}))
        return 1
    problems, warnings = check(result, args.case)
    ok = not problems
    if args.json:
        print(json.dumps({"ok": ok, "problems": problems, "warnings": warnings},
                         ensure_ascii=False, indent=2))
    else:
        print(f"{'PASS' if ok else 'FAIL'}  {args.result}")
        for p in problems:
            print(f"  problem: {p}")
        for w in warnings[:25]:
            print(f"  warning: {w}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
