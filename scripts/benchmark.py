#!/usr/bin/env python3
"""Self-evaluation benchmark for the citation-trace skill.

    python3 scripts/benchmark.py --out docs/benchmark-report.md
    python3 scripts/benchmark.py --case-id attention --max-nodes 400 --offline-cache

WHY THIS EXISTS
---------------
A score alone says nothing about *which* papers were found. This script runs the
real pipeline on a few seeds for which a small, honest "key works" list was
curated by hand, then reports:

  * key-work recall  — how many curated works appear in the traced set
  * naive baseline   — recall of the same list when only a plain title/term search
                       is used (no citation expansion); this is the "no skill"
                       comparison, computed with the same data source
  * evidence ratio   — share of returned candidates carrying a source URL
  * runtime / nodes  — the cost of that coverage

The curated list is NOT an official gold set and the numbers are NOT a platform
score. Entries are deliberately few and well known; a miss is reported with the
DOI so it can be checked by hand.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import ctcore as C  # noqa: E402
import ctsources as S  # noqa: E402

DEFAULT_SPEC = os.path.join(ROOT, "references", "benchmark-cases.json")


def load_spec(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_case(case_dir, case):
    os.makedirs(case_dir, exist_ok=True)
    path = os.path.join(case_dir, "case.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(case, fh, ensure_ascii=False, indent=2)
    return path


def keys_from_records(records):
    """Identity keys of a set of records: DOI, OpenAlex id, title."""
    keys = {"dois": set(), "openalex": set(), "titles": []}
    for r in records:
        d = C.norm_doi(r.get("doi"))
        if d:
            keys["dois"].add(d)
        oa = C.norm_openalex(r.get("openalex_id"))
        if oa:
            keys["openalex"].add(oa)
        if r.get("title"):
            keys["titles"].append(r["title"])
    return keys


def candidate_keys(result):
    """Identity keys of everything the run traced.

    DOI-only matching under-counts recall: the same paper often comes back as a
    different record (no DOI, or the arXiv DOI instead of the proceedings DOI).
    OpenAlex id + title close that gap.
    """
    canon = result.get("_canonical_result", result)
    seed = (canon.get("seed") or {}).get("resolved") or {}
    records = list(canon.get("candidates") or []) + list(canon.get("nodes") or []) + [seed]
    return keys_from_records(records)


def matches(keys, doi, openalex_id, title):
    if doi and doi in keys["dois"]:
        return True
    if openalex_id and openalex_id in keys["openalex"]:
        return True
    if title:
        for t in keys["titles"]:
            if C.title_similarity(title, t) >= 0.95:
                return True
    return False


def naive_baseline(case, http, mailto):
    """Plain search only: seed title/DOI + the research question, no citation expansion."""
    oa = S.OpenAlex(http, mailto=mailto)
    seed = case.get("seed") or {}
    queries = []
    title = str(seed.get("title") or "").strip()
    if title:
        queries.append(title)
    elif seed.get("doi") or seed.get("arxiv_id"):
        queries.append(str(seed.get("doi") or seed.get("arxiv_id")))
    question = str(case.get("research_question") or "").strip()
    if question:
        queries.append(question[:200])
    hits, seen = [], set()
    for q in queries:
        if not q:
            continue
        try:
            data, meta = oa._get(f"/works?search={S.urllib_quote(q)}&per-page=25"
                                 f"&select=id,doi,title,publication_year")
        except Exception:
            continue
        for w in (data or {}).get("results") or []:
            rec = oa.parse_work(w)
            key = rec.get("openalex_id") or C.title_key(rec.get("title"))
            if key and key not in seen:
                seen.add(key)
                hits.append(rec)
    return hits


def run_case(case_path, out_dir, work_dir, extra_args):
    result_path = os.path.join(out_dir, "result.json")
    cmd = [sys.executable, os.path.join(HERE, "cttrace.py"),
           "--case", case_path, "--out", result_path, "--work", work_dir,
           "--quiet"] + list(extra_args)
    started = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True)
    elapsed = time.time() - started
    payload = None
    if os.path.exists(result_path):
        with open(result_path, encoding="utf-8") as fh:
            payload = json.load(fh)
    return {"returncode": proc.returncode, "stderr": proc.stderr[-800:],
            "result": payload, "elapsed_s": round(elapsed, 1),
            "result_path": result_path}


def evaluate(entry, run, baseline_records, http, mailto):
    """Compare one run against the curated list."""
    spec = entry.get("key_works") or []
    result = run["result"] or {}
    canon = result.get("_canonical_result", result)
    found = candidate_keys(result)
    base_keys = keys_from_records(baseline_records)
    seed_oa = C.norm_openalex(((canon.get("seed") or {}).get("resolved") or {})
                              .get("openalex_id"))
    status = (canon.get("status") or {}).get("state", "missing")
    coverage = canon.get("coverage") or {}
    metrics = canon.get("metrics") or {}
    oa = S.OpenAlex(http, mailto=mailto)

    rows, hit, missed, unverifiable = [], 0, [], []
    for kw in spec:
        doi = C.norm_doi(kw.get("doi"))
        if not doi:
            continue
        # verify the curated DOI actually exists in the source before calling a miss
        try:
            rec, meta = oa.work(doi)
        except Exception:
            rec = None
        exists = bool(rec and rec.get("title"))
        title = kw.get("title") or (rec or {}).get("title")
        rec_oa = C.norm_openalex((rec or {}).get("openalex_id"))
        in_skill = matches(found, doi, rec_oa, title)
        in_base = matches(base_keys, doi, rec_oa, title)
        reason = ""
        if exists and not in_skill:
            refs = ((rec or {}).get("extra") or {}).get("referenced_works") or []
            if kw.get("direction") == "forward" and seed_oa and \
                    f"https://openalex.org/{seed_oa}" not in refs:
                reason = ("not reached: this DOI's record does not list the seed, and the "
                          "traced graph did not reach another record of the same work")
            else:
                reason = "linked (or unknown), but not reached within the node/time budget"
        if not exists:
            unverifiable.append(doi)
            verdict = "unverifiable"
        elif in_skill:
            hit += 1
            verdict = "hit"
        else:
            missed.append({"doi": doi, "title": title,
                           "direction": kw.get("direction"), "reason": reason})
            verdict = "miss"
        rows.append({"doi": doi, "title": title,
                     "direction": kw.get("direction"), "verdict": verdict,
                     "in_skill": in_skill, "in_baseline": in_base,
                     "verifiable": exists, "miss_reason": reason})

    gradable = [r for r in rows if r["verifiable"]]
    recall = round(hit / len(gradable), 3) if gradable else None
    base_hit = sum(1 for r in gradable if r["in_baseline"])
    base_recall = round(base_hit / len(gradable), 3) if gradable else None
    evidence_ratio = 0.0
    cands = canon.get("candidates") or []
    if cands:
        evidence_ratio = round(sum(
            1 for c in cands
            if any((e.get("url") or e.get("source_id")) for e in (c.get("evidence") or []))
        ) / len(cands), 3)
    return {
        "case_id": entry.get("case_id"), "seed": entry.get("seed"),
        "state": status, "recall": recall, "baseline_recall": base_recall,
        "hits": hit, "gradable": len(gradable), "unverifiable": unverifiable,
        "missed": missed, "rows": rows,
        "candidates": len(cands), "nodes": metrics.get("nodes"),
        "edges": metrics.get("edges"), "paths": metrics.get("paths"),
        "backward": coverage.get("backward_nodes"),
        "forward": coverage.get("forward_nodes"),
        "evidence_ratio": evidence_ratio,
        "stop_reasons": (canon.get("status") or {}).get("stop_reasons"),
        "runtime_s": run["elapsed_s"], "returncode": run["returncode"],
    }


def to_markdown(results, spec_meta):
    lines = ["# Benchmark report (self-evaluation)", ""]
    lines.append("Generated by `scripts/benchmark.py`. **This is not a platform score.** "
                 "It measures how many hand-curated key works the traced set contains, "
                 "against a plain search baseline computed from the same source.")
    lines.append("")
    lines.append(f"- curated list version: `{spec_meta.get('version', 'n/a')}`")
    lines.append(f"- cases: {len(results)}")
    lines.append("")
    lines.append("| case | state | key-work recall | naive-search recall | candidates | "
                 "nodes | edges | paths | runtime |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for r in results:
        rec = "—" if r["recall"] is None else f"{r['hits']}/{r['gradable']} = {r['recall']:.2f}"
        base = "—" if r["baseline_recall"] is None else f"{r['baseline_recall']:.2f}"
        lines.append(f"| {r['case_id']} | {r['state']} | {rec} | {base} | {r['candidates']} | "
                     f"{r['nodes']} | {r['edges']} | {r['paths']} | {r['runtime_s']}s |")
    lines.append("")
    lines.append("## Per-case detail")
    lines.append("")
    for r in results:
        lines.append(f"### {r['case_id']}")
        lines.append("")
        seed = r.get("seed") or {}
        lines.append(f"- seed: `{seed.get('doi') or seed.get('arxiv_id') or seed.get('title')}`")
        if r.get("stop_reasons"):
            lines.append(f"- stop reasons: `{', '.join(r['stop_reasons'])}`")
        lines.append(f"- evidence ratio (candidates with a source URL): {r['evidence_ratio']}")
        lines.append("")
        lines.append("| curated key work | direction | found by skill | found by naive search |")
        lines.append("|---|---|---|---|")
        for row in r["rows"]:
            lines.append(f"| {C.trunc(row['title'] or row['doi'], 70)} | {row['direction']} | "
                         f"{'yes' if row['in_skill'] else 'no'} | "
                         f"{'yes' if row['in_baseline'] else 'no'} |")
        lines.append("")
        if r["missed"]:
            lines.append("Missed (check by hand; a miss is a coverage gap, not a wrong answer):")
            for m in r["missed"]:
                why = f" — {m['reason']}" if m.get("reason") else ""
                lines.append(f"- `{m['doi']}` — {m['title']} ({m['direction']}){why}")
            lines.append("")
        if r["unverifiable"]:
            lines.append("Not verifiable in the source (excluded from the recall denominator): "
                         + ", ".join(f"`{d}`" for d in r["unverifiable"]))
            lines.append("")
    lines.append("## How to read this")
    lines.append("")
    lines.append("- `recall` = curated works present anywhere in `nodes` (the traced set), "
                 "not only in the top-k list. Top-k quality is visible in `candidates`.")
    lines.append("- The naive baseline uses one plain search for the seed title/DOI and "
                 "checks the same list; it has no citation expansion, so anything reached "
                 "only by tracing references/citations is invisible to it.")
    lines.append("- The curated lists are short and well known, so recall saturates around "
                 "the set of papers any reasonable trace finds; use the misses, not the "
                 "headline number, to guide the next improvement.")
    lines.append("- Runtime is wall-clock for the run that produced this report. A warm cache "
                 "(the same `--work` directory) makes subsequent runs seconds long, so "
                 "compare runtimes only at equal cache state.")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Self-evaluation benchmark")
    ap.add_argument("--spec", default=DEFAULT_SPEC)
    ap.add_argument("--case-id", action="append", default=[])
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "benchmark-report.md"))
    ap.add_argument("--work", default="")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--max-nodes", type=int, default=None)
    ap.add_argument("--time-budget", type=float, default=None)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    spec = load_spec(args.spec)
    entries = spec.get("cases") or []
    if args.case_id:
        entries = [e for e in entries if e.get("case_id") in set(args.case_id)]
    if not entries:
        print(json.dumps({"ok": False, "error": "no matching cases"}))
        return 2

    work_dir = args.work or os.path.join(ROOT, "tests", ".tmp", "bench-work")
    os.makedirs(work_dir, exist_ok=True)
    run_root = args.out_dir or os.path.join(ROOT, "tests", ".tmp", "bench")
    extra = []
    if args.max_nodes:
        extra += ["--max-nodes", str(args.max_nodes)]
    if args.time_budget:
        extra += ["--time-budget", str(args.time_budget)]
    if args.offline:
        extra += ["--offline"]

    mailto = os.environ.get("CT_MAILTO", "research@example.org")
    http = C.Http(os.path.join(work_dir, "bench-cache"), "citation-trace-benchmark/1.0 "
                  f"(mailto:{mailto})", deadline=time.time() + 3600, max_calls=200,
                  cache_ttl=0)

    results = []
    for entry in entries:
        case_dir = os.path.join(run_root, entry["case_id"])
        case = {
            "case_id": entry["case_id"],
            "research_question": entry.get("research_question", ""),
            "seed": entry["seed"],
            "constraints": entry.get("constraints") or {},
        }
        case_path = write_case(case_dir, case)
        run = run_case(case_path, case_dir, work_dir, extra)
        baseline = naive_baseline(case, http, mailto)
        results.append(evaluate(entry, run, baseline, http, mailto))
        print(f"[benchmark] {entry['case_id']}: recall={results[-1]['recall']} "
              f"({results[-1]['hits']}/{results[-1]['gradable']}) "
              f"baseline={results[-1]['baseline_recall']} "
              f"nodes={results[-1]['nodes']} {results[-1]['runtime_s']}s", file=sys.stderr)

    md = to_markdown(results, spec)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    summary = {
        "ok": all(r["recall"] is not None for r in results),
        "cases": [{k: r[k] for k in ("case_id", "state", "recall", "baseline_recall",
                                      "hits", "gradable", "candidates", "nodes", "runtime_s")}
                  for r in results],
        "report": args.out,
        "note": "self-evaluation on hand-curated key works, not an official score",
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
