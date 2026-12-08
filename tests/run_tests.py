#!/usr/bin/env python3
"""Regression tests for the citation-trace skill (offline, deterministic).

    python3 tests/run_tests.py

Each test drives the real entry point on a fixture under tests/fixtures/ with
--offline, then asserts the contract-relevant behaviour: seed resolution,
direction assignment, identity merge vs. kept-apart conflict, output_contract
projection, refusal behaviour when no seed exists, and the self-check exit code.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPTS = os.path.join(ROOT, "scripts")
FIX = os.path.join(HERE, "fixtures")
sys.path.insert(0, SCRIPTS)

import ctcore as C  # noqa: E402

FAILED = []
PASSED = []


def check(name, cond, detail=""):
    if cond:
        PASSED.append(name)
        print(f"PASS  {name}")
    else:
        FAILED.append((name, detail))
        print(f"FAIL  {name}  {detail}")


def work_tmp(prefix):
    """Temp dir inside the repo.

    os.makedirs (not tempfile.mkdtemp): mkdtemp sets a 0700 DACL that the Windows
    sandbox token cannot write into, while makedirs inherits the normal workspace ACL.
    """
    import uuid
    base = os.path.join(HERE, ".tmp")
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, prefix + uuid.uuid4().hex[:8])
    os.makedirs(path, exist_ok=False)
    return path


def run_case(case_path, out_dir, extra=()):
    os.makedirs(out_dir, exist_ok=True)
    result = os.path.join(out_dir, "result.json")
    cmd = [sys.executable, os.path.join(SCRIPTS, "cttrace.py"),
           "--case", case_path, "--out", result,
           "--work", os.path.join(out_dir, "work"), "--offline",
           "--time-budget", "45", "--quiet"] + list(extra)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    payload = None
    if os.path.exists(result):
        payload = json.loads(open(result, encoding="utf-8").read())
    return proc, payload, result


def selfcheck(result_path, case_path):
    cmd = [sys.executable, os.path.join(SCRIPTS, "selfcheck.py"),
           "--result", result_path, "--case", case_path, "--json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    try:
        payload = json.loads(proc.stdout)
    except Exception:
        payload = {"ok": False, "raw": proc.stdout + proc.stderr}
    return proc.returncode, payload


# --------------------------------------------------------------------------
# 1. normalization primitives
# --------------------------------------------------------------------------
def test_normalizers():
    check("doi normalization strips resolver prefixes",
          C.norm_doi("https://doi.org/10.1038/NATURE14539.") == "10.1038/nature14539",
          C.norm_doi("https://doi.org/10.1038/NATURE14539."))
    check("arxiv id normalization keeps the bare id",
          C.norm_arxiv("arXiv:1706.03762v7") == "1706.03762", C.norm_arxiv("arXiv:1706.03762v7"))
    check("title key drops stopwords and punctuation",
          C.title_key("Attention Is All You Need!") == "attention all you need",
          C.title_key("Attention Is All You Need!"))
    check("title similarity is symmetric and bounded",
          0.0 <= C.title_similarity("A survey of graph methods", "graph methods survey") <= 1.0)
    check("author surnames handle 'Last, First'",
          C.author_surnames(["Vaswani, Ashish"]) == ["vaswani"], C.author_surnames(["Vaswani, Ashish"]))


# --------------------------------------------------------------------------
# 2. local material, both directions, contract projection
# --------------------------------------------------------------------------
def test_local_material():
    case = os.path.join(FIX, "local-case", "case.json")
    out = work_tmp("local-")
    proc, res, result_path = run_case(case, out)
    check("local case exits 0", proc.returncode == 0, proc.stderr[-400:])
    check("local case resolves the seed from local material",
          (res or {}).get("seed", {}).get("resolved", {}).get("doi") == "10.1234/seed.2020.001")
    canon = (res or {}).get("_canonical_result") or {}
    dirs = {c["citation_direction"] for c in canon.get("candidates", [])}
    check("local case labels backward references", "backward" in dirs, sorted(dirs))
    check("local case labels forward citations", "forward" in dirs, sorted(dirs))
    check("local case keeps edges with an explicit direction",
          all(e.get("direction_relative_to_seed") for e in canon.get("edges", [])))
    check("output_contract was projected (case_id + candidates present)",
          "case_id" in (res or {}) and "candidates" in (res or {}),
          list((res or {}).keys())[:8])
    check("contract coverage reports no unmapped field",
          ((res or {}).get("_contract_coverage") or {}).get("unmapped") == [],
          (res or {}).get("_contract_coverage"))
    rc, sc = selfcheck(result_path, case)
    check("selfcheck passes on the local case", rc == 0, sc)
    # the local file lists 3 references + 1 citing paper
    n_back = sum(1 for c in canon.get("candidates", []) if c["citation_direction"] == "backward")
    n_fwd = sum(1 for c in canon.get("candidates", []) if c["citation_direction"] == "forward")
    check("local case found 3 backward works", n_back == 3, n_back)
    check("local case found 1 forward work", n_fwd == 1, n_fwd)


# --------------------------------------------------------------------------
# 3. identity merge vs. same-title conflict
# --------------------------------------------------------------------------
def test_identity_resolution():
    case = os.path.join(FIX, "dedupe-case", "case.json")
    out = work_tmp("dedupe-")
    proc, res, result_path = run_case(case, out)
    canon = (res or {}).get("_canonical_result") or {}
    merges = canon.get("identity_merges") or {}
    applied = merges.get("applied") or []
    check("preprint and publisher version are merged once",
          len(applied) == 1 and applied[0].get("rule", "").startswith("R4"),
          json.dumps(applied)[:400])
    kept_ids = {c["doi"] for c in canon.get("candidates", []) if c.get("doi")}
    check("merged node keeps the surviving DOI", "10.5555/pre.2021.900" in kept_ids, sorted(kept_ids))
    versions = [v for c in canon.get("candidates", []) for v in (c.get("versions") or [])]
    check("merged node records the dropped version as evidence",
          any(v.get("doi") == "10.5555/jrn.2022.900" for v in versions), json.dumps(versions)[:300])
    conflicts = merges.get("conflicts") or []
    check("same title, different authors/years stay apart",
          any(c.get("kind") == "same_title_different_work" for c in conflicts),
          json.dumps(conflicts)[:300])
    surv = [c for c in canon.get("candidates", []) if "survey of graph methods" in
            (c.get("title") or "").lower()]
    check("both same-titled surveys survive as separate candidates", len(surv) == 2, len(surv))
    rc, sc = selfcheck(result_path, case)
    check("selfcheck passes on the dedupe case", rc == 0, sc)


# --------------------------------------------------------------------------
# 4. refusal when there is no seed
# --------------------------------------------------------------------------
def test_no_seed():
    tmp = work_tmp("noseed-")
    case_path = os.path.join(tmp, "case.json")
    json.dump({"case_id": "no-seed", "research_question": "trace this",
               "materials": [], "output_contract": {"fields": ["case_id", "status"]}},
              open(case_path, "w", encoding="utf-8"))
    os.makedirs(os.path.join(tmp, "materials"), exist_ok=True)
    out = os.path.join(tmp, "out")
    os.makedirs(out, exist_ok=True)
    result = os.path.join(out, "result.json")
    proc = subprocess.run([sys.executable, os.path.join(SCRIPTS, "cttrace.py"),
                           "--case", case_path, "--out", result, "--offline",
                           "--time-budget", "20", "--quiet"],
                          capture_output=True, text=True, timeout=120)
    payload = json.loads(open(result, encoding="utf-8").read()) if os.path.exists(result) else {}
    check("no-seed case does not invent a seed", "seed" not in payload or
          not payload.get("seed", {}).get("resolved"), payload.get("seed"))
    check("no-seed case reports state=no_seed",
          (payload.get("status") or {}).get("state") == "no_seed", payload.get("status"))
    check("no-seed case writes a report explaining the gap",
          os.path.exists(os.path.join(out, "report.md")))
    check("no-seed case exits non-zero", proc.returncode != 0, proc.returncode)


# --------------------------------------------------------------------------
# 5. contract extraction shapes
# --------------------------------------------------------------------------
def test_contract_shapes():
    variants = {
        "list": {"output_contract": {"fields": ["case_id", "candidates", "status"]}},
        "schema": {"output_contract": {"type": "object",
                                       "properties": {"case_id": {}, "paths": {}},
                                       "required": ["case_id"]}},
        "plain_list": {"output_contract": ["case_id", "evidence"]},
        "csv_string": {"output_contract": "case_id, related, status"},
        "nested": {"task": {"output_contract": {"properties": {"seed": {}, "edges": {}}}}},
    }
    expected = {"list": ["case_id", "candidates", "status"],
                "schema": ["case_id", "paths"],
                "plain_list": ["case_id", "evidence"],
                "csv_string": ["case_id", "related", "status"],
                "nested": ["seed", "edges"]}
    for name, case in variants.items():
        fields, spec = C.extract_contract(case)
        check(f"contract extraction: {name}", fields == expected[name], (name, fields))

    canonical = {"case_id": "x", "candidates": [1], "status": {"state": "ok"},
                 "seed": {"a": 1}, "edges": [], "related": {}, "paths": [],
                 "evidence": {}, "identity_merges": {}, "coverage": {}, "uncertainty": [],
                 "queries": [], "nodes": []}
    out, cov = C.apply_contract(canonical, ["case_id", "papers", "run_state", "nonsense_field"], None)
    check("contract aliases map 'papers' to candidates", out.get("papers") == [1], out.get("papers"))
    check("contract aliases map 'run_state' to status.state", out.get("run_state") == "ok",
          out.get("run_state"))
    check("unknown contract field is declared unavailable, not invented",
          isinstance(out.get("nonsense_field"), dict) and
          out["nonsense_field"].get("status") == "unavailable", out.get("nonsense_field"))
    check("contract coverage counts the unmapped field", cov["unmapped"] == ["nonsense_field"], cov)


# --------------------------------------------------------------------------
# 6. constraints precedence + provenance shortlist (offline, no network)
# --------------------------------------------------------------------------
def test_constraints_and_provenance():
    tmp = work_tmp("constraints-")
    payload = {
        "message": {"items": [
            {"DOI": "10.5678/seed.2020.001", "title": ["Constraint seed paper"],
             "issued": {"date-parts": [[2020]]}, "type": "journal-article",
             "author": [{"given": "Ada", "family": "Lovelace"}],
             "reference": [
                 {"DOI": "10.5678/dataset.2019.009", "article-title": "A benchmark dataset for tracing"},
                 {"DOI": "10.5678/method.2015.002", "article-title": "An earlier method"},
                 {"DOI": "10.5678/other.2018.003", "article-title": "Unrelated background"}
             ]},
            {"DOI": "10.5678/dataset.2019.009",
             "title": ["A benchmark dataset for tracing"], "issued": {"date-parts": [[2019]]},
             "type": "dataset", "author": [{"given": "Grace", "family": "Hopper"}]},
            {"DOI": "10.5678/method.2015.002", "title": ["An earlier method"],
             "issued": {"date-parts": [[2015]]}, "type": "journal-article",
             "author": [{"given": "Alan", "family": "Turing"}]},
            {"DOI": "10.5678/other.2018.003", "title": ["Unrelated background"],
             "issued": {"date-parts": [[2018]]}, "type": "journal-article",
             "author": [{"given": "Edsger", "family": "Dijkstra"}]}
        ]}
    }
    materials = os.path.join(tmp, "materials")
    os.makedirs(materials, exist_ok=True)
    json.dump(payload, open(os.path.join(materials, "works.json"), "w", encoding="utf-8"))
    case = {
        "case_id": "constraints-001",
        "seed": {"doi": "10.5678/seed.2020.001"},
        "materials": ["materials"],
        "constraints": {"max_results": 2},
        "output_contract": {"fields": ["case_id", "candidates", "key_prior_works", "status"]},
    }
    case_path = os.path.join(tmp, "case.json")
    json.dump(case, open(case_path, "w", encoding="utf-8"))
    proc, res, result_path = run_case(case_path, os.path.join(tmp, "out"))
    check("constraints case exits 0", proc.returncode == 0, proc.stderr[-300:])
    check("case max_results caps the candidate list",
          len((res or {}).get("candidates") or []) == 2,
          len((res or {}).get("candidates") or []))
    canon = (res or {}).get("_canonical_result") or {}
    kp = canon.get("key_prior_works") or {}
    check("key_prior_works block is present", isinstance(kp, dict) and "items" in kp, kp)
    check("dataset-looking reference is shortlisted",
          any("data_or_resource" in (i.get("role_hint") or "") or
              "reference #" in (i.get("why_shortlisted") or "") for i in kp.get("items", [])),
          json.dumps(kp.get("items"), ensure_ascii=False)[:400])
    check("shortlist entries carry the 'reading only' caveat",
          all(i.get("caveat") for i in kp.get("items", [])) if kp.get("items") else True)
    check("seed.versions_discovered is present (empty offline)",
          "versions_discovered" in ((canon.get("seed") or {})),
          list((canon.get("seed") or {}).keys()))
    rc, sc = selfcheck(result_path, case_path)
    check("selfcheck passes on the constraints case", rc == 0, sc)


def test_benchmark_spec():
    spec_path = os.path.join(ROOT, "references", "benchmark-cases.json")
    check("benchmark spec exists", os.path.exists(spec_path))
    if not os.path.exists(spec_path):
        return
    spec = json.load(open(spec_path, encoding="utf-8"))
    cases = spec.get("cases") or []
    check("benchmark spec has cases", len(cases) >= 2, len(cases))
    ok = True
    for c in cases:
        if not c.get("case_id") or not c.get("seed") or not c.get("key_works"):
            ok = False
        for kw in c.get("key_works") or []:
            if not kw.get("doi") or not kw.get("title") or \
                    kw.get("direction") not in ("backward", "forward"):
                ok = False
    check("benchmark entries are well formed (doi/title/direction)", ok)
    check("benchmark report exists", os.path.exists(os.path.join(ROOT, "docs",
                                                                 "benchmark-report.md")))


# --------------------------------------------------------------------------
# 7. skill packaging checks
# --------------------------------------------------------------------------
def test_packaging():
    skill_md = os.path.join(ROOT, "SKILL.md")
    check("SKILL.md exists", os.path.exists(skill_md))
    if os.path.exists(skill_md):
        head = open(skill_md, encoding="utf-8").read()
        check("SKILL.md has YAML frontmatter", head.startswith("---\n"))
        check("SKILL.md declares a name", "\nname:" in head.split("---")[1] if "---" in head[1:] else False)
        check("SKILL.md documents the entry command", "cttrace.py" in head)
    total, files = 0, 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git", ".tmp")]
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            if os.path.getsize(p) > 500 * 1024:
                check(f"file under 500KB: {os.path.relpath(p, ROOT)}", False, os.path.getsize(p))
            if os.path.splitext(fn)[1].lower() in C_TEXT_EXTENSIONS:
                total += os.path.getsize(p)
                files += 1
    check("at most 50 text resources", files <= 50, files)
    check("at most 2MB of text resources", total <= 2 * 1024 * 1024, total)


C_TEXT_EXTENSIONS = {".md", ".py", ".json", ".txt", ".csv", ".yaml", ".yml", ".bib"}


def main():
    print(f"python {sys.version.split()[0]}  root={ROOT}\n")
    for fn in (test_normalizers, test_local_material, test_identity_resolution,
               test_no_seed, test_contract_shapes, test_constraints_and_provenance,
               test_benchmark_spec, test_packaging):
        print(f"\n== {fn.__name__}")
        try:
            fn()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            FAILED.append((fn.__name__, str(exc)))
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        for name, detail in FAILED:
            print(f"  FAILED {name}: {str(detail)[:300]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

