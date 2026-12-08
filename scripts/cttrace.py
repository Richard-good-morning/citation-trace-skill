#!/usr/bin/env python3
"""Citation tracing and related-work discovery.

Usage
-----
    python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json

Reads the case input (`case.json`, optional `task.md` and material files), resolves
the seed paper, expands the citation graph in both directions, de-duplicates
preprint/journal identities, discovers related work by co-citation / bibliographic
coupling / author-institution links, explains citation paths and summarises the
network structure. Every claim is tied to a source URL and retrieval time.

Standard library only.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ctcore as C  # noqa: E402
import ctgraph as G  # noqa: E402
import ctsources as S  # noqa: E402

SKILL_NAME = "citation-trace"
SKILL_VERSION = "1.1.0"
UA = ("bohrium-citation-trace/1.0 (skill; mailto:research@example.org) "
      "python-urllib")

TASK_TEXT_KEYS = ("task", "task_description", "instruction", "prompt", "description",
                  "研究任务", "任务", "说明")

GOLD_KEYS = {"gold", "gold_answer", "reference_set", "labels", "answer", "whiteboard",
             "expected", "ground_truth", "rubric", "answer_key", "评分", "答案"}


# --------------------------------------------------------------------------
# case loading
# --------------------------------------------------------------------------

def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception:
        return ""


def load_case(case_path, extra_inputs):
    case, notes = {}, []
    if case_path and os.path.exists(case_path):
        try:
            case = json.loads(_read_text(case_path))
            if not isinstance(case, dict):
                notes.append(f"{case_path}: top-level JSON is not an object "
                             f"({type(case).__name__}); treated as empty")
                case = {"_raw": case}
        except Exception as exc:
            notes.append(f"{case_path}: JSON parse failed ({exc})")
            case = {}
    else:
        notes.append(f"case file not found: {case_path}")

    input_dir = os.path.dirname(os.path.abspath(case_path)) if case_path else "/input"
    task_path = os.path.join(input_dir, "task.md")
    task_text = _read_text(task_path) if os.path.exists(task_path) else ""
    if not task_text:
        task_path = None
        for cand in glob.glob(os.path.join(input_dir, "*.md")):
            task_text = _read_text(cand)
            if task_text:
                task_path = cand
                break
    for extra in extra_inputs:
        if extra and os.path.isdir(extra) and not task_text:
            for cand in glob.glob(os.path.join(extra, "*.md")):
                task_text = _read_text(cand)
                if task_text:
                    task_path = cand
                    break
    return case, task_text, task_path, notes, input_dir


def strip_gold(obj):
    """Drop any field that could leak an organizer answer set."""
    if isinstance(obj, dict):
        return {k: strip_gold(v) for k, v in obj.items()
                if C.norm(k).replace(" ", "_") not in GOLD_KEYS}
    if isinstance(obj, list):
        return [strip_gold(v) for v in obj]
    return obj


def _dig(obj, *names):
    """Case-insensitive recursive-ish lookup of the first matching key."""
    if not isinstance(obj, dict):
        return None
    for name in names:
        for k, v in obj.items():
            if C.norm(k) == C.norm(name):
                return v
    return None


def _flatten_strings(obj, depth=0):
    if depth > 4:
        return
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _flatten_strings(v, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _flatten_strings(v, depth + 1)
    elif isinstance(obj, str):
        yield obj


def extract_question(case, task_text):
    for key in ("research_question", "question", "query", "topic", "research_topic",
                "研究问题", "问题", "主题", "检索问题", "task_question"):
        val = _dig(case, key)
        if isinstance(val, str) and val.strip():
            return val.strip(), f"case.json:{key}"
        if isinstance(val, dict):
            for sub in ("question", "text", "query", "title"):
                if isinstance(val.get(sub), str) and val[sub].strip():
                    return val[sub].strip(), f"case.json:{key}.{sub}"
    for key in TASK_TEXT_KEYS:
        val = _dig(case, key)
        if isinstance(val, str) and val.strip():
            return C.trunc(val.strip(), 500), f"case.json:{key}"
    if task_text:
        for line in task_text.splitlines():
            s = line.strip().lstrip("#").strip()
            if s and not s.lower().startswith(("http", "!", "|", "```")):
                return s[:300], "task.md:title"
    return "", "unresolved"


def extract_constraints(case):
    out = {"year_from": None, "year_to": None, "max_results": None,
           "max_depth": None, "targets": [], "directions": [],
           "must_include": [], "exclude": [], "raw": {}, "ignored": []}
    scope = _dig(case, "constraints", "filters", "scope", "limits", "settings") or {}
    if not isinstance(scope, dict):
        scope = {}
    out["raw"] = scope
    for key in ("year_from", "year_to", "max_results", "max_depth", "top_k",
                "depth", "depth_backward", "depth_forward", "per_node_forward"):
        val = _dig(scope, key) or _dig(case, key)
        if isinstance(val, (int, float)):
            norm_key = {"top_k": "max_results", "depth": "max_depth"}.get(key, key)
            out[norm_key] = int(val)
    # "2018-2024" / ">=2019" style windows anywhere in the scope
    for s in _flatten_strings(scope):
        m = re.search(r"(19|20)\d{2}\s*[-~to]{1,3}\s*((19|20)\d{2})", s)
        if m and out["year_from"] is None:
            out["year_from"] = C.to_year(m.group(0)[:4])
            out["year_to"] = C.to_year(m.group(2))
        m2 = re.search(r"(>=|after|since)\s*((19|20)\d{2})", s, re.I)
        if m2 and out["year_from"] is None:
            out["year_from"] = C.to_year(m2.group(2))
    for key in ("target", "targets", "path_to", "target_paper", "path_targets",
                "目标文献", "目标"):
        val = _dig(scope, key) or _dig(case, key)
        for v in C.as_list(val):
            if isinstance(v, str) and v.strip():
                out["targets"].append(v.strip())
            elif isinstance(v, dict):
                for sub in ("doi", "title", "id", "openalex_id"):
                    if v.get(sub):
                        out["targets"].append(str(v[sub]))
                        break
    for key in ("direction", "directions", "expand", "expansion"):
        val = _dig(scope, key) or _dig(case, key)
        for v in C.as_list(val):
            if isinstance(v, str) and C.norm(v) in ("backward", "forward", "both",
                                                    "references", "citations"):
                out["directions"].append({"references": "backward",
                                          "citations": "forward"}.get(C.norm(v), C.norm(v)))
    for key in ("must_include", "required", "include"):
        out["must_include"] += [str(x) for x in C.as_list(_dig(scope, key)) if isinstance(x, (str, int))]
    for key in ("exclude", "exclude_terms", "blacklist"):
        out["exclude"] += [str(x) for x in C.as_list(_dig(scope, key)) if isinstance(x, (str, int))]
    return out


def seed_hints(case, task_text, local):
    """Collect candidate seed identifiers, most explicit first."""
    hints = []

    def push(kind, value, source):
        value = str(value).strip()
        if not value:
            return
        item = {"kind": kind, "value": value, "source": source}
        if item not in hints:
            hints.append(item)

    containers = []
    for key in ("seed", "seed_paper", "paper", "input", "source_paper", "query_paper",
                "start_paper", "seed_paper_id", "target"):
        val = _dig(case, key)
        if isinstance(val, dict):
            containers.append((val, f"case.json:{key}"))
        elif isinstance(val, str):
            containers.append(({"id": val, "title": val}, f"case.json:{key}"))
    containers.append((case, "case.json"))
    for container, src in containers:
        if not isinstance(container, dict):
            continue
        doi = C.norm_doi(C.first(container.get("doi"), container.get("DOI"),
                                container.get("paper_doi"), container.get("seed_doi"),
                                container.get("doi_url")))
        if doi:
            push("doi", doi, src)
        pmid = C.norm_pmid(C.first(container.get("pmid"), container.get("PMID")))
        if pmid:
            push("pmid", pmid, src)
        arx = C.norm_arxiv(C.first(container.get("arxiv_id"), container.get("arxiv"),
                                  container.get("eprint"), container.get("arxivId")))
        if arx:
            push("arxiv", arx, src)
        oa = C.norm_openalex(C.first(container.get("openalex_id"), container.get("openalex")))
        if oa:
            push("openalex", oa, src)
        for tk in ("title", "paper_title", "seed_title", "name", "标题"):
            t = container.get(tk)
            if isinstance(t, str) and len(t.strip()) > 12:
                push("title", t.strip(), src)
        for tk in ("id", "seed_id", "paper_id", "identifier", "input_id"):
            v = container.get(tk)
            if isinstance(v, str) and v.strip():
                if C.norm_doi(v):
                    push("doi", C.norm_doi(v), src)
                elif C.norm_arxiv(v):
                    push("arxiv", C.norm_arxiv(v), src)
                elif C.norm_openalex(v):
                    push("openalex", C.norm_openalex(v), src)
                elif re.fullmatch(r"\d{5,9}", v.strip()):
                    push("pmid", v.strip(), src)
    if not [h for h in hints if h["kind"] in ("doi", "arxiv", "pmid", "openalex")]:
        for m in re.finditer(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9<>]+", task_text or ""):
            push("doi", C.norm_doi(m.group(0)), "task.md")
            if len([h for h in hints if h["kind"] == "doi"]) >= 3:
                break
        if not [h for h in hints if h["kind"] == "doi"]:
            for m in re.finditer(r"arxiv[:\s/]*(\d{4}\.\d{4,5})", task_text or "", re.I):
                push("arxiv", m.group(1), "task.md")
    # local records that look like a seed (marked)
    for rec, src in local:
        if rec.get("extra", {}).get("is_seed"):
            for kind in ("doi", "arxiv", "pmid", "openalex"):
                val = rec.get(kind if kind != "openalex" else "openalex_id")
                if val:
                    push(kind, val, src)
    # strongest identifiers first: a title is a fallback, not the primary key
    order = {"doi": 0, "openalex": 1, "arxiv": 2, "pmid": 3, "title": 4}
    hints.sort(key=lambda h: order.get(h["kind"], 9))
    return hints


# --------------------------------------------------------------------------
# seed resolution
# --------------------------------------------------------------------------

def resolve_seed(hints, local_records, openalex, crossref, epmc, arxiv, datacite,
                 audit, allow_live=True, log=None, allow_local_fallback=False):
    log = log or (lambda *a: None)
    evidence, alternatives = [], []
    seed = None
    used = None

    def merge_candidate(rec, how, conf):
        nonlocal seed, used
        if rec is None:
            return
        if seed is None:
            rec["extra"]["seed_resolution"] = [{"how": how, "confidence": conf}]
            seed = rec
            used = how
        else:
            seed["extra"].setdefault("seed_resolution", []).append({"how": how, "confidence": conf})
            seed = C.merge_records(seed, rec)
        evidence.append({"step": "resolve", "how": how, "confidence": conf,
                         "source": (rec.get("sources") or [{}])[0].get("source"),
                         "title": rec.get("title"), "doi": C.norm_doi(rec.get("doi"))})

    # 1) local material that matches a hint
    def local_match(hint):
        for rec in local_records:
            if hint["kind"] == "doi" and C.norm_doi(rec.get("doi")) == C.norm_doi(hint["value"]):
                return rec
            if hint["kind"] == "arxiv" and C.norm_arxiv(rec.get("arxiv_id")) == C.norm_arxiv(hint["value"]):
                return rec
            if hint["kind"] == "pmid" and C.norm_pmid(rec.get("pmid")) == C.norm_pmid(hint["value"]):
                return rec
            if hint["kind"] == "openalex" and C.norm_openalex(rec.get("openalex_id")) == C.norm_openalex(hint["value"]):
                return rec
            if hint["kind"] == "title" and rec.get("title") and \
                    C.title_similarity(rec.get("title"), hint["value"]) >= 0.9:
                return rec
        return None

    for hint in hints:
        rec = local_match(hint)
        if rec:
            merge_candidate(rec, f"local_material match on {hint['kind']} "
                            f"(hint from {hint['source']})", "high")

    # 2) live resolution in source-priority order
    need_live = seed is None or not any([
        C.norm_doi(seed.get("doi")), C.norm_arxiv(seed.get("arxiv_id")),
        C.norm_openalex(seed.get("openalex_id")), C.norm_pmid(seed.get("pmid"))])
    if need_live and allow_live:
        for hint in hints:
            rec = None
            meta = None
            try:
                if hint["kind"] == "doi":
                    rec, meta = openalex.work(hint["value"], with_abstract=True)
                    if not rec or not rec.get("title"):
                        cr_rec, cr_meta, _ = crossref.work(hint["value"])
                        if cr_rec and cr_rec.get("title"):
                            rec = cr_rec
                    if not rec or not rec.get("title"):
                        hits = epmc.by_doi(hint["value"])
                        if hits:
                            rec = hits[0]
                elif hint["kind"] == "pmid":
                    hits = epmc.by_pmid(hint["value"])
                    rec = hits[0] if hits else None
                    if rec and allow_live:
                        oa_rec, _ = openalex.work(hint["value"], with_abstract=True)
                        if oa_rec and oa_rec.get("title"):
                            rec = C.merge_records(oa_rec, rec)
                elif hint["kind"] == "arxiv":
                    rec, meta = arxiv.by_id(hint["value"])
                    if rec:
                        oa_rec, _ = openalex.work(hint["value"], with_abstract=True)
                        if oa_rec and oa_rec.get("title"):
                            rec = C.merge_records(oa_rec, rec)
                elif hint["kind"] == "openalex":
                    rec, meta = openalex.work(hint["value"], with_abstract=True)
                elif hint["kind"] == "title":
                    rec = _resolve_title(hint["value"], openalex, crossref, epmc, arxiv,
                                         alternatives, audit)
            except Exception as exc:
                audit.log("seed_resolve_error", hint=hint, error=f"{type(exc).__name__}: {exc}")
                continue
            if rec and rec.get("title"):
                merge_candidate(rec, f"live lookup by {hint['kind']} ({hint['source']})", "high")
                break

    # 3) fall back to description: title-like hint only
    if (seed is None or not any(C.identity_keys(seed))) and allow_live:
        for hint in hints:
            if hint["kind"] != "title":
                continue
            rec = _resolve_title(hint["value"], openalex, crossref, epmc, arxiv,
                                 alternatives, audit)
            if rec and rec.get("title"):
                merge_candidate(rec, f"title search ({hint['source']})", "medium")
                break

    # 4) offline fallback: a single, rich local record may be the seed material.
    #    Deliberately narrow: only when the case parsed and the corpus is tiny, so a
    #    stray JSON file in the input directory can never masquerade as the seed.
    if seed is None and local_records and allow_local_fallback and len(local_records) <= 10:
        best = max(local_records, key=C.record_quality)
        if C.record_quality(best) >= 5:
            merge_candidate(best, "offline fallback: richest local record (low confidence)", "low")

    ambiguous = False
    if seed:
        ids = C.identity_keys(seed)
        for alt in alternatives:
            if alt.get("node_doi") and f"doi:{alt['node_doi']}" not in ids \
                    and alt.get("title_similarity", 1.0) < 0.95:
                ambiguous = True
        seed["extra"]["alternatives"] = alternatives
        seed["extra"]["ambiguous"] = ambiguous
    return seed, evidence, alternatives


def _resolve_title(title, openalex, crossref, epmc, arxiv, alternatives, audit):
    """Try title search across sources; collect near-miss alternatives."""
    cands = []
    try:
        rec, meta = openalex.search(title, per_page=5)
        if rec:
            cands.append(rec)
            data, _ = openalex._get(f"/works?search={S.urllib_quote(title)}&per-page=5"
                                    f"&select=id,doi,title,publication_year,cited_by_count")
            for w in (data or {}).get("results") or []:
                r = openalex.parse_work(w)
                cands.append(r)
    except Exception:
        pass
    try:
        rec, meta = crossref.search(title)
        if rec:
            cands.append(rec)
    except Exception:
        pass
    try:
        recs, meta = epmc.search(f'TITLE:"{title}"', page_size=3)
        cands += recs
    except Exception:
        pass
    try:
        recs, meta = arxiv.search(title, max_results=2)
        cands += recs
    except Exception:
        pass
    scored = []
    seen = set()
    for rec in cands:
        key = C.title_key(rec.get("title"))
        if not key or key in seen:
            continue
        seen.add(key)
        sim = C.title_similarity(title, rec.get("title"))
        score = sim + (0.05 if rec.get("doi") else 0) + \
            min(0.1, (rec.get("cited_by_count") or 0) / 10000.0)
        scored.append((score, sim, rec))
    scored.sort(key=lambda x: -x[0])
    if not scored:
        return None
    best = scored[0][2]
    if scored[0][1] < 0.75:
        if audit:
            audit.log("seed_title_weak", query=C.trunc(title, 120), best=scored[0][1])
        return None
    for score, sim, rec in scored[1:6]:
        if 0.72 <= sim < 0.95 and (rec.get("doi") or "") != (best.get("doi") or ""):
            alternatives.append({
                "title": rec.get("title"), "year": rec.get("year"),
                "doi": C.norm_doi(rec.get("doi")), "node_doi": C.norm_doi(rec.get("doi")),
                "title_similarity": sim,
                "why_non_selected": "lower title similarity / citation-agnostic tie-break",
            })
    return best


# --------------------------------------------------------------------------
# local graph
# --------------------------------------------------------------------------

def find_seed_versions(graph, seed_id, openalex, audit, max_versions=4):
    """Find other indexed versions of the seed (preprint / proceedings / journal).

    The same work is often split across records. If the case hands us the arXiv record
    but citations are recorded against the proceedings record, forward tracing silently
    under-counts. Aliases are merged into the seed node (so identity stays one work) and
    their reference lists are unioned; their citing works are expanded separately.
    """
    node = graph.nodes.get(seed_id) or {}
    title = node.get("title")
    if not title:
        return []
    try:
        data, meta = openalex._get(
            f"/works?search={S.urllib_quote(title)}&per-page=6&select={S.SELECT_BASIC}")
    except Exception as exc:
        audit.log("seed_versions_error", error=f"{type(exc).__name__}: {exc}")
        return []
    found = []
    for w in (data or {}).get("results") or []:
        rec = openalex.parse_work(w)
        oa = rec.get("openalex_id")
        if not oa or oa == node.get("openalex_id"):
            continue
        sim = C.title_similarity(title, rec.get("title"))
        if sim < 0.94:
            continue
        if node.get("year") and rec.get("year") and abs(rec["year"] - node["year"]) > 1:
            continue
        version = {"openalex_id": oa, "doi": C.norm_doi(rec.get("doi")),
                   "title": rec.get("title"), "year": rec.get("year"),
                   "venue": rec.get("venue"), "title_similarity": sim}
        # union the reference lists first: whichever record the citation index split
        # the work across, the seed's backward expansion should see all of them
        refs = set((graph.nodes[seed_id].get("extra") or {}).get("referenced_works") or [])
        refs |= set((rec.get("extra") or {}).get("referenced_works") or [])
        nid = graph.add(rec, depth=0, direction="seed",
                        found_via=f"another indexed version of the seed ({oa})")
        if nid != seed_id:
            graph.merge_nodes(seed_id, nid, "R6_seed_version_alias", evidence=[version])
        # graph.add may have merged the alias immediately (same title + same year), in
        # which case no separate node exists; bind the alias id to the seed explicitly
        graph._by_key["openalex:" + oa] = seed_id
        graph.nodes[seed_id].setdefault("extra", {})["referenced_works"] = \
            [r for r in refs if r]
        found.append(version)
        if len(found) >= max_versions:
            break
    if found:
        audit.log("seed_versions", count=len(found), versions=found)
    return found


def enrich_seed(graph, seed_id, openalex, crossref, epmc, arxiv, audit, allow_live=True):
    """Attach identifiers/abstract to the seed when the case gave only a title or DOI."""
    if not seed_id or not allow_live:
        return
    node = graph.nodes[seed_id]
    attempts = []
    rec = None
    if not node.get("openalex_id"):
        doi = C.norm_doi(node.get("doi"))
        arx = C.norm_arxiv(node.get("arxiv_id"))
        pmid = C.norm_pmid(node.get("pmid"))
        if doi:
            attempts.append(("openalex:doi", lambda: openalex.work(doi, with_abstract=True)))
        if arx and not doi:
            attempts.append(("openalex:arxiv", lambda: openalex.work(
                f"10.48550/arxiv.{arx}", with_abstract=True)))
        if pmid and not doi and not arx:
            attempts.append(("openalex:pmid", lambda: openalex.work(pmid, with_abstract=True)))
        if node.get("title"):
            attempts.append(("openalex:title", lambda: openalex.search(node["title"], per_page=1)))
    for how, fn in attempts:
        try:
            got, meta = fn()
        except Exception as exc:
            audit.log("seed_enrich_error", how=how, error=f"{type(exc).__name__}: {exc}")
            continue
        if got and got.get("title"):
            rec = got
            audit.log("seed_enrich", how=how, openalex_id=got.get("openalex_id"),
                      doi=C.norm_doi(got.get("doi")))
            break
    if rec:
        merged = C.merge_records(node, rec)
        merged.update(node_id=seed_id, depth=node.get("depth") or {"seed": 0},
                      direction=["seed"], found_via=node.get("found_via") or [],
                      relevance=1.0, reasons=["seed paper"], roles=["seed"])
        graph.nodes[seed_id] = merged
        for key in C.identity_keys(merged):
            graph._by_key[key] = seed_id
        node = merged
    if not node.get("openalex_id") and node.get("title"):
        try:
            got, meta = openalex.search(node["title"], per_page=1)
            if got and got.get("openalex_id") and \
                    C.title_similarity(node["title"], got.get("title")) >= 0.8:
                merged = C.merge_records(graph.nodes[seed_id], got)
                merged.update(node_id=seed_id, depth=node.get("depth") or {"seed": 0},
                              direction=["seed"],
                              found_via=graph.nodes[seed_id].get("found_via") or [],
                              relevance=1.0, reasons=["seed paper"], roles=["seed"])
                graph.nodes[seed_id] = merged
                graph._by_key["openalex:" + got["openalex_id"]] = seed_id
                node = merged
                audit.log("seed_enrich", how="openalex:title_search",
                          openalex_id=got["openalex_id"])
        except Exception as exc:
            audit.log("seed_enrich_error", how="openalex:title_search", error=str(exc)[:200])
    if not node.get("abstract") and C.norm_doi(node.get("doi")):
        try:
            cr_rec, meta, _ = crossref.work(node["doi"])
            if cr_rec and cr_rec.get("abstract"):
                graph.nodes[seed_id]["abstract"] = cr_rec["abstract"]
                audit.log("seed_abstract", source="crossref")
        except Exception:
            pass
    if not C.norm_doi(node.get("doi")) and C.norm_arxiv(node.get("arxiv_id")) and allow_live:
        try:
            arx_rec, meta = arxiv.by_id(node["arxiv_id"])
            if arx_rec and arx_rec.get("title"):
                graph.nodes[seed_id]["abstract"] = graph.nodes[seed_id].get("abstract") \
                    or arx_rec.get("abstract") or ""
        except Exception:
            pass


def assign_directions_from_edges(graph, seed_id):
    """Local material carries explicit edges; label their endpoints by direction."""
    if not seed_id or seed_id not in graph.nodes:
        return
    for e in graph.edges:
        if e["citing"] == seed_id:
            nid, direction = e["cited"], "backward"
        elif e["cited"] == seed_id:
            nid, direction = e["citing"], "forward"
        else:
            continue
        node = graph.nodes.get(nid)
        if node is None:
            continue
        if direction not in (node.get("direction") or []):
            node["direction"] = list(node.get("direction") or []) + [direction]
            node["depth"] = dict(node.get("depth") or {})
            node["depth"].setdefault(direction, 1)


def build_local_graph(graph, local, audit):
    """Add local records and their declared edges to the graph."""
    key_to_node = {}
    stats = {"records": 0, "identifier_only": 0, "edges_declared": 0, "edges_resolved": 0}
    for rec in local.records:
        if rec.get("type") == "pdf_document":
            continue
        nid = graph.add(rec, direction=None, found_via="local material")
        for key in C.identity_keys(rec):
            key_to_node[key] = nid
        if rec.get("doi"):
            key_to_node[f"doi:{C.norm_doi(rec['doi'])}"] = nid
        if rec.get("title"):
            key_to_node[f"title:{C.title_key(rec['title'])}"] = nid
        stats["records"] += 1
        if not rec.get("title"):
            stats["identifier_only"] += 1

    def resolve_ref(token):
        if not token:
            return None
        token = str(token)
        if token in key_to_node:
            return key_to_node[token]
        doi = C.norm_doi(token)
        if doi:
            if f"doi:{doi}" in key_to_node:
                return key_to_node[f"doi:{doi}"]
            stub = C.blank_record()
            stub["doi"] = doi
            stub["sources"] = [{"source": "local_material", "source_id": doi,
                                "url": "local reference list", "retrieved_at": C.now_iso(),
                                "record_type": "identifier-only"}]
            nid = graph.add(stub, found_via="reference mentioned in local material")
            key_to_node[f"doi:{doi}"] = nid
            return nid
        tk = C.title_key(token)
        if tk and f"title:{tk}" in key_to_node:
            return key_to_node[f"title:{tk}"]
        return None

    for edge in local.edges:
        stats["edges_declared"] += 1
        citing = resolve_ref(edge.get("citing"))
        cited = resolve_ref(edge.get("cited"))
        if edge.get("raw_edge"):
            raw = edge["raw_edge"]
            if isinstance(raw, dict):
                citing = citing or resolve_ref(C.first(
                    raw.get("citing"), raw.get("source"), raw.get("from"), raw.get("citing_id")))
                cited = cited or resolve_ref(C.first(
                    raw.get("cited"), raw.get("target"), raw.get("to"), raw.get("cited_id")))
                if not cited and raw.get("title"):
                    cited = resolve_ref("title:" + C.title_key(raw["title"]))
        if citing and cited:
            graph.add_edge(citing, cited, source="local_material",
                           url=edge.get("path", ""), relation="reference")
            stats["edges_resolved"] += 1
        elif cited:
            audit.log("local_edge_unresolved", reason="citing side not identified",
                      edge=edge)
    audit.log("local_graph", **stats)
    return stats


def enrich_doi_only_nodes(graph, crossref, audit, limit=25, deadline=None):
    """Resolve metadata for nodes that only have a DOI (from a local reference list)."""
    deadline = deadline or (time.time() + 30)
    pending = [n for n in graph.nodes.values()
               if not n.get("title") and C.norm_doi(n.get("doi"))]
    pending = pending[:limit]
    filled = 0
    for node in pending:
        if time.time() > deadline:
            audit.log("enrich_stop", reason="time budget", remaining=len(pending))
            break
        try:
            rec, meta, _ = crossref.work(node["doi"])
        except Exception as exc:
            audit.log("enrich_error", doi=node["doi"], error=str(exc)[:200])
            continue
        if rec and rec.get("title"):
            merged = C.merge_records(node, rec)
            merged.update(node_id=node["node_id"], depth=node.get("depth"),
                          direction=node.get("direction"), found_via=node.get("found_via"),
                          relevance=node.get("relevance"), reasons=node.get("reasons"),
                          roles=node.get("roles") or [])
            graph.nodes[node["node_id"]] = merged
            filled += 1
    if pending:
        audit.log("enrich_doi_only", attempted=len(pending), filled=filled)
    return {"attempted": len(pending), "filled": filled}


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

def resolve_target_node(graph, token, openalex, crossref, allow_live=True):
    token = str(token).strip()
    doi = C.norm_doi(token)
    if doi:
        for node in graph.nodes.values():
            if C.norm_doi(node.get("doi")) == doi:
                return node["node_id"], "already_in_graph"
        if not allow_live:
            return None, "unresolved_offline"
        rec, meta = openalex.work(doi, with_abstract=False)
        if not rec or not rec.get("title"):
            rec, meta, _ = crossref.work(doi)
        if rec and rec.get("title"):
            return graph.add(rec, found_via=f"target {doi}"), "resolved_by_doi"
        return None, "unresolved"
    hits = [n for n in graph.nodes.values()
            if n.get("title") and C.title_similarity(n["title"], token) >= 0.85]
    if hits:
        return max(hits, key=lambda n: n.get("relevance") or 0)["node_id"], "already_in_graph"
    if not allow_live:
        return None, "unresolved_offline"
    rec = _resolve_title(token, openalex, crossref, None, None, [], None)
    if rec and rec.get("title"):
        return graph.add(rec, found_via="target title lookup"), "resolved_by_title"
    return None, "unresolved"


def bridge_path(graph, seed_id, target_id, openalex, audit):
    """Try one bridging query when the target is disconnected: who cites the target
    and is already in our graph?"""
    target = graph.nodes[target_id]
    target_oa = target.get("openalex_id")
    if not target_oa:
        rec, meta = openalex.work(target.get("doi") or target.get("openalex_id") or "")
        if rec and rec.get("openalex_id"):
            target_oa = rec["openalex_id"]
            graph.nodes[target_id] = C.merge_records(target, rec)
            graph.nodes[target_id]["node_id"] = target_id
    if not target_oa:
        return None
    graph_oa = [n["openalex_id"] for n in graph.nodes.values()
                if n.get("openalex_id") and n["node_id"] != target_id]
    hits = openalex.citing_subset(target_oa, graph_oa)
    if not hits:
        audit.log("bridge_failed", target=target_id, candidates=len(graph_oa))
        return None
    by_oa = {n.get("openalex_id"): n["node_id"] for n in graph.nodes.values() if n.get("openalex_id")}
    connected = []
    for rec in hits:
        nid = by_oa.get(rec["openalex_id"])
        if nid:
            graph.add_edge(nid, target_id, source="openalex",
                           url=f"https://openalex.org/works/{target_oa}",
                           source_id=target_oa, relation="citation")
            if G.shortest_path(graph, seed_id, nid):
                connected.append(nid)
    audit.log("bridge_attempt", target=target_id, citers_found=len(hits),
              connected=len(connected))
    return connected[0] if connected else None


# --------------------------------------------------------------------------
# candidate / evidence assembly
# --------------------------------------------------------------------------

_DATA_TERMS = ("dataset", "data set", "corpus", "benchmark", "database", "annotation",
               "knowledge base", "knowledge graph", "test set", "collection of")
_SOFT_TERMS = ("toolkit", "software", "library", "package", "implementation",
               "codebase", "open-source", "framework")
_SURVEY_TERMS = ("survey", "review", "overview", "tutorial", "primer")


def role_hint(node, direction):
    """Keyword-level hint about what the work is to the seed. Never a full-text claim."""
    text = C.norm(f"{node.get('title')} {' '.join(node.get('keywords') or [])}")
    year, seed_year = node.get("year"), None
    if any(t in text for t in _DATA_TERMS):
        return {"role_hint": "data_or_resource",
                "role_hint_basis": "keyword match on title/keywords; not a full-text judgement"}
    if any(t in text for t in _SURVEY_TERMS):
        return {"role_hint": "survey_or_review",
                "role_hint_basis": "keyword match on title/keywords"}
    if any(t in text for t in _SOFT_TERMS):
        return {"role_hint": "software_or_tool",
                "role_hint_basis": "keyword match on title/keywords"}
    if direction == "backward" or direction == "backward_chain":
        return {"role_hint": "prior_work",
                "role_hint_basis": "appears in the seed's reference list"}
    if direction in ("forward", "forward_chain"):
        return {"role_hint": "citing_work",
                "role_hint_basis": "its reference list contains the seed"}
    return {"role_hint": "related_work",
            "role_hint_basis": "linked by co-citation, coupling or a topic/author prior"}
    return {}


def candidates_from_graph(graph, seed_id, related_items, constraints, top_k=60):
    related_ids = {it["node_id"] for it in related_items.get("items", [])}
    seed = graph.nodes[seed_id]
    ref_pos = {}
    for e in graph.edges:
        if e["citing"] == seed_id and e.get("reference_index") is not None:
            ref_pos[e["cited"]] = e["reference_index"] + 1
    rows = []
    for nid, node in graph.nodes.items():
        if nid == seed_id:
            continue
        rel = node.get("relevance") or 0.0
        if nid in related_ids:
            rel = max(rel, 0.35)
        direction = "related" if nid in related_ids else (
            "bidirectional" if {"forward", "backward"} <= set(node.get("direction") or []) else
            "forward" if "forward" in (node.get("direction") or []) else
            "backward" if "backward" in (node.get("direction") or []) else "unclassified")
        depth = min([v for v in (node.get("depth") or {}).values()] or [0])
        missing = [f for f in ("doi", "year", "venue", "authors") if not node.get(f)]
        if not node.get("title"):
            missing.append("title")
        srcs = node.get("sources") or []
        if node.get("type") == "pdf_document":
            continue
        rows.append({
            "node_id": nid,
            "title": node.get("title") or "",
            "authors": [a.get("name") for a in (node.get("authors") or [])][:12],
            "authors_short": _authors_short(node.get("authors")),
            "year": node.get("year"),
            "venue": node.get("venue") or "",
            "doi": C.norm_doi(node.get("doi")),
            "pmid": node.get("pmid") or "",
            "arxiv_id": node.get("arxiv_id") or "",
            "openalex_id": node.get("openalex_id") or "",
            "type": node.get("type") or "",
            "citation_direction": direction,
            "depth": depth,
            "relevance": round(rel, 4),
            "relevance_reasons": node.get("reasons") or [],
            "cited_by_count": node.get("cited_by_count"),
            "is_retracted": node.get("is_retracted"),
            "metadata_missing": missing,
            "reference_position": ref_pos.get(nid),
            "alternate_ids": node.get("alternate_ids") or [],
            "versions": node.get("versions") or [],
            **role_hint(node, direction),
            "sources": [{"source": s.get("source"), "source_id": s.get("source_id"),
                         "url": s.get("url"), "retrieved_at": s.get("retrieved_at"),
                         "locator": s.get("locator")} for s in srcs][:6],
            "evidence": [{"source": s.get("source"), "url": s.get("url"),
                          "retrieved_at": s.get("retrieved_at"),
                          "locator": s.get("locator"),
                          "supports": "bibliographic metadata for this record"} for s in srcs][:6],
            "found_via": (node.get("found_via") or [])[:4],
        })
    rows = _apply_constraints(rows, constraints)
    rows.sort(key=lambda r: (-r["relevance"], -(r["cited_by_count"] or 0)))
    for i, row in enumerate(rows[:top_k], 1):
        row["rank"] = i
        if row["relevance"] >= 0.45:
            row["relevance_band"] = "high"
        elif row["relevance"] >= 0.25:
            row["relevance_band"] = "medium"
        else:
            row["relevance_band"] = "low"
    return rows[:top_k]


def _authors_short(authors):
    names = [a.get("name") for a in (authors or []) if a.get("name")]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} & {names[1]}"
    return f"{names[0]} et al."


def _apply_constraints(rows, constraints):
    out = []
    yf, yt = constraints.get("year_from"), constraints.get("year_to")
    excl = [C.norm(x) for x in constraints.get("exclude") or [] if len(str(x)) > 2]
    for row in rows:
        if yf and row.get("year") and row["year"] < yf:
            row["screened_out"] = f"year {row['year']} < year_from {yf}"
            continue
        if yt and row.get("year") and row["year"] > yt:
            row["screened_out"] = f"year {row['year']} > year_to {yt}"
            continue
        text = C.norm(f"{row.get('title')} {row.get('venue')}")
        if excl and any(e in text for e in excl):
            row["screened_out"] = "matched an exclude term"
            continue
        out.append(row)
    return out


def provenance_highlights(candidates, limit=15):
    """Shortlist backward works that may carry the seed's method/data provenance.

    Two transparent criteria only, both checkable against the source record:
      * it sits in the first ten entries of the seed's reference list, or
      * its title/keywords match a data/software/resource term.
    This is a reading shortlist, not a claim that the seed used it.
    """
    out = []
    for c in candidates:
        if c.get("citation_direction") not in ("backward", "bidirectional"):
            continue
        pos = c.get("reference_position")
        reasons = []
        if isinstance(pos, int) and pos <= 10:
            reasons.append(f"reference #{pos} in the seed's reference list")
        if c.get("role_hint") in ("data_or_resource", "software_or_tool"):
            reasons.append(f"title/keyword hint: {c['role_hint']}")
        if not reasons:
            continue
        out.append({
            "node_id": c["node_id"], "title": c.get("title"),
            "authors_short": c.get("authors_short"), "year": c.get("year"),
            "doi": c.get("doi"), "venue": c.get("venue"),
            "reference_position": pos,
            "role_hint": c.get("role_hint"),
            "why_shortlisted": "; ".join(reasons),
            "caveat": "shortlist only: the seed's actual use still needs a full-text check",
            "evidence": (c.get("evidence") or [])[:1],
        })
        if len(out) >= limit:
            break
    return {"items": out, "count": len(out),
            "criteria": ["reference position <= 10",
                         "role_hint in (data_or_resource, software_or_tool)"],
            "note": ("ordered by the candidate ranking; absence of an item is not evidence "
                     "that the seed used nothing else")}


def build_evidence(candidates, edges, paths):
    """One evidence record per traceable claim: candidate metadata, citation edge, path hop."""
    out = []
    for c in candidates:
        for ev in (c.get("evidence") or [])[:2]:
            out.append({"kind": "candidate_metadata", "node_id": c.get("node_id"),
                        "title": C.trunc(c.get("title"), 140),
                        "source": ev.get("source"), "url": ev.get("url"),
                        "locator": ev.get("locator"),
                        "retrieved_at": ev.get("retrieved_at"),
                        "supports": ev.get("supports") or "bibliographic metadata"})
    for e in edges:
        out.append({"kind": "citation_edge", "edge_id": e.get("edge_id"),
                    "node_id": e.get("cited_node"),
                    "source": (e.get("sources") or [None])[0],
                    "url": e.get("url"), "source_id": e.get("source_id"),
                    "retrieved_at": e.get("retrieved_at"),
                    "supports": f"{e.get('citing_node')} cites {e.get('cited_node')} "
                                f"({e.get('direction_relative_to_seed')})"})
    for p in paths:
        for hop in p.get("hops") or []:
            out.append({"kind": "path_hop", "edge_id": hop.get("edge_id"),
                        "node_id": hop.get("to"),
                        "source": (hop.get("sources") or [None])[0],
                        "url": (hop.get("evidence") or {}).get("url"),
                        "retrieved_at": (hop.get("evidence") or {}).get("retrieved_at"),
                        "supports": hop.get("answer")})
    counts = Counter(r["kind"] for r in out)
    return {"count": len(out), "by_kind": dict(counts),
            "records": out,
            "note": ("every record points at the source call that produced it; "
                     "url is the exact API/record location, locator is the position inside "
                     "a local file when the case shipped one")}


def build_edges(graph, seed_id):
    out = []
    ancestors = _ancestors(graph, seed_id) if seed_id else set()
    for e in graph.edges:
        if e["citing"] == seed_id:
            direction = "backward"
        elif e["cited"] == seed_id:
            direction = "forward"
        elif e["citing"] in ancestors:
            direction = "backward_chain"
        else:
            direction = "forward_chain"
        citing, cited = graph.nodes.get(e["citing"], {}), graph.nodes.get(e["cited"], {})
        out.append({
            "edge_id": e["edge_id"],
            "citing_node": e["citing"], "citing_title": C.trunc(citing.get("title"), 160),
            "citing_doi": C.norm_doi(citing.get("doi")),
            "cited_node": e["cited"], "cited_title": C.trunc(cited.get("title"), 160),
            "cited_doi": C.norm_doi(cited.get("doi")),
            "relation": e.get("relation"),
            "direction_relative_to_seed": direction,
            "sources": e.get("sources"),
            "source_id": e.get("source_id"),
            "reciprocal": bool(e.get("reciprocal")),
            "url": e.get("url"),
            "retrieved_at": e.get("retrieved_at"),
        })
    return out


def _ancestors(graph, seed_id):
    """Nodes reached by walking backwards from the seed (their reference closure)."""
    seen, stack = set(), [seed_id]
    while stack:
        cur = stack.pop()
        for e in graph.edges:
            if e["citing"] == cur and e["cited"] not in seen:
                seen.add(e["cited"])
                stack.append(e["cited"])
    return seen


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------

def build_report(result, graph, seed_id):
    seed = result["seed"]["resolved"] or {}
    lines = []
    A = lines.append
    A(f"# Citation trace report — `{result['case_id']}`")
    A("")
    A(f"Generated {result['runtime']['finished_at']} · skill `{SKILL_NAME}` {SKILL_VERSION} · "
      f"state `{result['status']['state']}`")
    A("")
    A("## Seed paper")
    A("")
    if seed.get("title"):
        A(f"**{seed['title']}**  ")
        A(f"{seed.get('authors_short', '')} · {seed.get('year', 'n.d.')} · {seed.get('venue', '') or 'venue unknown'}  ")
        ids = [f"DOI `{seed['doi']}`" if seed.get("doi") else "",
               f"PMID `{seed['pmid']}`" if seed.get("pmid") else "",
               f"arXiv `{seed['arxiv_id']}`" if seed.get("arxiv_id") else "",
               f"OpenAlex `{seed['openalex_id']}`" if seed.get("openalex_id") else ""]
        A(" · ".join(x for x in ids if x))
        A("")
        A(f"Resolved from input: {result['seed']['input'].get('value', '')!r} "
          f"({result['seed']['input'].get('source', '')}).")
        for ev in result["seed"]["resolution_evidence"][:6]:
            A(f"- {ev['how']} → *{C.trunc(ev.get('title'), 90)}* "
              f"({ev.get('source')}, confidence {ev['confidence']})")
        versions = result["seed"].get("versions_discovered") or []
        if versions:
            A("")
            A(f"Other indexed versions of the same work were found and merged "
              f"({len(versions)}), so forward citations are counted across versions:")
            for v in versions:
                A(f"- {v.get('venue') or 'version'} {v.get('year') or ''} "
                  f"· DOI `{v.get('doi') or '—'}` · OpenAlex `{v.get('openalex_id')}` "
                  f"(title similarity {v.get('title_similarity')})")
        if result["seed"].get("ambiguous"):
            A("")
            A("**Ambiguous seed identity.** Other candidates with a similar title were found; "
              "they are listed in `seed.alternatives` and were not merged.")
    else:
        ids = [f"DOI `{seed.get('doi')}`" if seed.get("doi") else "",
               f"arXiv `{seed.get('arxiv_id')}`" if seed.get("arxiv_id") else "",
               f"PMID `{seed.get('pmid')}`" if seed.get("pmid") else ""]
        ids = [x for x in ids if x]
        if ids:
            A("**Seed identified by identifier only** — " + " · ".join(ids) + "  ")
            A("No source returned metadata (title/abstract) for this record, so the citation "
              "neighbourhood could not be expanded. This is reported as a gap, not filled in.")
        else:
            A("_No seed could be resolved from the case input._  ")
            A("The run reports this instead of inventing a paper.")
    A("")

    c = result["coverage"]
    A("## What was expanded")
    A("")
    A(f"- Backward (references of the seed): **{c['backward_nodes']}** papers, "
      f"{c['backward_edges']} citation edges")
    A(f"- Forward (papers citing the seed): **{c['forward_nodes']}** papers, "
      f"{c['forward_edges']} citation edges")
    A(f"- Related by co-citation / coupling / author-institution: **{c['related_nodes']}** papers")
    A(f"- Total unique works after identity merging: **{c['unique_records']}** "
      f"(from {c['raw_records']} records)")
    if result["status"].get("stop_reasons"):
        A(f"- Expansion stopped by: {', '.join(result['status']['stop_reasons'])}")
    A("")
    A("## Ranked candidates")
    A("")
    if result["candidates"]:
        A("| # | relevance | direction | year | paper | DOI |")
        A("|---|---|---|---|---|---|")
        for c in result["candidates"][:20]:
            A(f"| {c['rank']} | {c['relevance']:.3f} ({c['relevance_band']}) | "
              f"{c['citation_direction']} | {c.get('year') or 'n.d.'} | "
              f"{C.trunc(c.get('title'), 90)} | {c.get('doi') or '—'} |")
        A("")
        hints = [c for c in result["candidates"]
                 if c.get("role_hint") in ("data_or_resource", "software_or_tool")]
        if hints:
            A("Resource / software candidates found by keyword hint "
              "(to check for method- or data-provenance):")
            A("")
            for c in hints[:8]:
                A(f"- {C.trunc(c.get('title'), 100)} ({c.get('year')}) — {c['role_hint']}, "
                  f"{c['citation_direction']}")
            A("")
    else:
        A("_No candidates: see the status section for the reason._")
        A("")
    A("## Method / data provenance shortlist")
    A("")
    kp = result.get("key_prior_works") or {}
    if kp.get("items"):
        A("Backward works that most plausibly carry the method/data the seed builds on. "
          "Selection is by reference position (≤10) or a data/software keyword hint — a "
          "reading shortlist, **not** a claim that the seed used them.")
        A("")
        A("| # | paper | year | why shortlisted | DOI |")
        A("|---|---|---|---|---|")
        for i, item in enumerate(kp["items"], 1):
            A(f"| {i} | {C.trunc(item.get('title'), 85)} | {item.get('year') or 'n.d.'} | "
              f"{item['why_shortlisted']} | {item.get('doi') or '—'} |")
        A("")
    else:
        A("_No backward work met the shortlist criteria (reference position ≤ 10 or a "
          "data/software keyword hint); this source may not expose reference positions._")
        A("")
    A("## Citation paths")
    A("")
    if result["paths"]:
        for path in result["paths"]:
            A(f"### {path['target_title'] or path['target']} ({path['length']} hop"
              f"{'s' if path['length'] != 1 else ''})")
            A("")
            for i, hop in enumerate(path["hops"], 1):
                A(f"{i}. `{hop['from']}` → `{hop['to']}` — {hop['answer']} "
                  f"({hop['sources'][0] if hop['sources'] else 'source unknown'})")
            A("")
    else:
        A("_No path could be demonstrated inside the expanded graph. This is stated rather "
          "than filled with a plausible-looking chain._")
        A("")
    A("## Related work (not citing the seed directly)")
    A("")
    if result["related"]["items"]:
        A("| # | paper | year | signals | evidence |")
        A("|---|---|---|---|---|")
        for i, item in enumerate(result["related"]["items"][:15], 1):
            sigs = ", ".join(f"{s['kind']}({s['weight']:.2f})" for s in item["signals"])
            ev = item["signals"][0]["evidence"] if item["signals"] else {}
            ev_s = "; ".join(f"{k}={v}" for k, v in ev.items()
                             if k not in ("definition", "note"))[:160]
            A(f"| {i} | {C.trunc(item.get('title'), 80)} | {item.get('year', '')} | {sigs} | {ev_s} |")
    else:
        A("_No related work met the signal threshold._")
    A("")
    A("## Network structure")
    A("")
    net = result["network"]
    for cl in net["clusters"][:6]:
        A(f"- **{cl['cluster_id']} · {cl['label']}** — {cl['size']} works; representative: "
          f"{C.trunc(cl['representative']['title'], 90)} ({cl['representative']['year']})")
    if net["foundational_works"]:
        A("")
        A("Foundational works (most cited inside the traced neighbourhood):")
        for w in net["foundational_works"][:5]:
            A(f"- {C.trunc(w['title'], 100)} ({w['year']}) — {w['why']}")
    if net["bridging_works"]:
        A("")
        A("Bridging works (highest betweenness):")
        for w in net["bridging_works"][:4]:
            A(f"- {C.trunc(w['title'], 100)} ({w['year']}) — betweenness {w['betweenness']}")
    if net["recent_hotspots"]:
        A("")
        A("Recent hotspots citing the seed:")
        for w in net["recent_hotspots"][:5]:
            A(f"- {C.trunc(w['title'], 100)} ({w['year']}) — {w['citations_per_year']} citations/year")
    A("")
    A("## Identity merges")
    A("")
    merges = result["identity_merges"]
    A(f"{len(merges['applied'])} node pair(s) merged; {len(merges['conflicts'])} title collision(s) "
      f"deliberately **not** merged.")
    for m in merges["applied"][:10]:
        A(f"- `{m['kept']}` ← `{m['merged']}` via {m['rule']}")
    for conf in merges["conflicts"][:5]:
        A(f"- kept apart: *{C.trunc(conf['title_a'], 70)}* vs *{C.trunc(conf['title_b'], 70)}* "
          f"({conf['why_not_merged']})")
    A("")
    A("## Status, sources and uncertainty")
    A("")
    A(f"State: **{result['status']['state']}**. Sources: " + ", ".join(
        f"{k}({v.get('calls', 0)} calls, {v.get('errors', 0)} errors)"
        for k, v in result["sources"].items()) + ".")
    A("")
    for item in result["uncertainty"][:8]:
        A(f"- {item}")
    A("")
    A("## Reproduce")
    A("")
    A("```bash")
    A("python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json")
    A("python3 scripts/selfcheck.py --result /app/output/result.json --case /input/case.json")
    A("```")
    A("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Citation tracing and related-work discovery")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--input", action="append", default=[], help="extra material root")
    ap.add_argument("--out", default="/app/output/result.json")
    ap.add_argument("--work", default="", help="work/cache directory")
    ap.add_argument("--seed", default="", help="override the seed (DOI, arXiv id, PMID or title)")
    ap.add_argument("--question", default="", help="override the research question")
    ap.add_argument("--target", action="append", default=[], help="target paper for a path")
    ap.add_argument("--max-nodes", type=int, default=None,
                    help="graph node cap (default 600; a case constraint wins over the default)")
    ap.add_argument("--depth-backward", type=int, default=None)
    ap.add_argument("--depth-forward", type=int, default=None)
    ap.add_argument("--per-node-forward", type=int, default=None)
    ap.add_argument("--top-k", type=int, default=None,
                    help="candidates returned (default: case max_results, else 60)")
    ap.add_argument("--time-budget", type=float, default=300.0)
    ap.add_argument("--offline", action="store_true", help="never call the network")
    ap.add_argument("--no-related", action="store_true")
    ap.add_argument("--cache-ttl", type=float, default=0)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    t0 = time.time()
    deadline = t0 + max(20.0, args.time_budget)
    out_path = args.out
    if os.path.isdir(out_path) or out_path.endswith(os.sep):
        out_path = os.path.join(out_path, "result.json")
    out_dir = os.path.dirname(os.path.abspath(out_path)) or "."
    os.makedirs(out_dir, exist_ok=True)

    work_dir = args.work or os.environ.get("CT_WORK_DIR") or ""
    if not work_dir:
        candidate = "/app/work"
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK):
            work_dir = candidate
        else:
            # makedirs rather than mkdtemp: mkdtemp's 0700 DACL is unwritable under
            # some Windows sandbox tokens, while an ordinary dir inherits normal ACLs
            base = os.path.join(tempfile.gettempdir(), "cttrace-work")
            os.makedirs(base, exist_ok=True)
            work_dir = os.path.join(base, f"run-{int(time.time())}-{os.getpid()}")
            os.makedirs(work_dir, exist_ok=True)
    cache_dir = os.path.join(work_dir, "cache")
    os.makedirs(cache_dir, exist_ok=True)

    audit = C.Audit(os.path.join(out_dir, "run_log.jsonl"))
    log = (lambda *a, **k: None) if args.quiet else (lambda msg: print(msg, file=sys.stderr))
    log(f"[cttrace] case={args.case} out={out_path} work={work_dir}")

    case, task_text, task_path, load_notes, input_dir = load_case(args.case, args.input)
    case_safe = strip_gold(case)
    case_id = str(C.first(case_safe.get("case_id"), case_safe.get("caseId"),
                          case_safe.get("id"), "unknown-case"))
    question, question_source = extract_question(case_safe, task_text)
    if args.question:
        question, question_source = args.question, "cli --question"
    constraints = extract_constraints(case_safe)

    # CLI flag > case constraint > documented default. A case that states its own
    # budget (max_results / depth / per_node_forward) must actually be honoured.
    max_nodes = args.max_nodes or 600
    depth_backward = args.depth_backward or constraints.get("max_depth") or 2
    depth_forward = args.depth_forward or constraints.get("max_depth") or 2
    per_node_forward = args.per_node_forward or constraints.get("per_node_forward") or 50
    top_k = args.top_k or constraints.get("max_results") or 60
    audit.log("budget", max_nodes=max_nodes, depth_backward=depth_backward,
              depth_forward=depth_forward, per_node_forward=per_node_forward,
              top_k=top_k,
              source={"max_nodes": "cli" if args.max_nodes else "default",
                      "depth": "cli" if args.depth_backward else
                               ("case" if constraints.get("max_depth") else "default"),
                      "per_node_forward": "cli" if args.per_node_forward else
                                          ("case" if constraints.get("per_node_forward")
                                           else "default"),
                      "top_k": "cli" if args.top_k else
                               ("case" if constraints.get("max_results") else "default")})

    material_roots = []
    for key in ("materials", "material", "data", "files", "corpus", "documents",
                "reference_graph", "inputs", "attachments", "resources"):
        val = _dig(case_safe, key)
        for v in C.as_list(val):
            if isinstance(v, str):
                p = v if os.path.isabs(v) else os.path.join(input_dir, v)
                material_roots.append(p)
            elif isinstance(v, dict):
                for sub in ("path", "dir", "file", "url"):
                    if isinstance(v.get(sub), str) and not v[sub].startswith("http"):
                        p = v[sub] if os.path.isabs(v[sub]) else os.path.join(input_dir, v[sub])
                        material_roots.append(p)
    for extra in args.input:
        material_roots.append(extra)
    if not material_roots:
        material_roots = [input_dir]

    local = S.LocalCorpus(material_roots, log=lambda m: audit.log("local", msg=str(m)),
                          exclude=[args.case, task_path, out_dir, work_dir,
                                   cache_dir]).load()
    local_summary = local.summary()
    audit.log("local_scan", files=local_summary["files_scanned"],
              records=local_summary["records"], edges=local_summary["edges"],
              errors=len(local_summary["errors"]))
    for err in local_summary["errors"][:20]:
        audit.log("local_error", **err)

    live_enabled = not args.offline
    http = C.Http(cache_dir=cache_dir, user_agent=UA, timeout=20.0, retries=2,
                  deadline=deadline, max_calls=700, cache_ttl=args.cache_ttl,
                  log=lambda m: audit.log("http", msg=str(m)))
    mailto = os.environ.get("CT_MAILTO", "research@example.org")
    openalex = S.OpenAlex(http, mailto=mailto)
    crossref = S.Crossref(http, mailto=mailto)
    epmc = S.EuropePMC(http)
    arxiv = S.ArXiv(http)
    datacite = S.DataCite(http)

    graph = G.Graph()
    try:
        local_stats = build_local_graph(graph, local, audit)
    except Exception as exc:
        local_stats = {"records": 0, "identifier_only": 0, "edges_declared": 0,
                       "edges_resolved": 0, "error": f"{type(exc).__name__}: {exc}"}
        audit.log("local_graph_failed", error=local_stats["error"])
    try:
        enrich = enrich_doi_only_nodes(graph, crossref, audit,
                                       deadline=min(deadline, time.time() + 25)) \
            if live_enabled else {"attempted": 0, "filled": 0}
    except Exception as exc:
        enrich = {"attempted": 0, "filled": 0,
                  "error": f"{type(exc).__name__}: {exc}"}
        audit.log("enrich_failed", error=enrich["error"])

    hints = seed_hints(case_safe, task_text, [])
    if args.seed:
        hints.insert(0, {"kind": ("doi" if C.norm_doi(args.seed) else
                                 "arxiv" if C.norm_arxiv(args.seed) else
                                 "pmid" if C.norm_pmid(args.seed) else "title"),
                         "value": args.seed, "source": "cli --seed"})
    seed_rec, seed_evidence, alternatives = resolve_seed(
        hints, local.records, openalex, crossref, epmc, arxiv, datacite,
        audit, allow_live=live_enabled, log=log,
        allow_local_fallback=bool(case_safe) and len(local.records) <= 10)

    seed_id = None
    seed_versions = []
    if seed_rec is None and hints:
        # The case did give an identifier but no source could resolve it (offline, or the
        # index does not know this record). Keep the identifier as an identifier-only seed
        # instead of pretending the seed is unknown - and say so.
        hint = hints[0]
        stub = C.blank_record()
        if hint["kind"] == "doi":
            stub["doi"] = C.norm_doi(hint["value"])
        elif hint["kind"] == "arxiv":
            stub["arxiv_id"] = C.norm_arxiv(hint["value"])
        elif hint["kind"] == "pmid":
            stub["pmid"] = C.norm_pmid(hint["value"])
        elif hint["kind"] == "openalex":
            stub["openalex_id"] = C.norm_openalex(hint["value"])
        else:
            stub["title"] = hint["value"]
        stub["sources"] = [{"source": "case_input", "source_id": hint["value"],
                            "url": hint["source"], "retrieved_at": C.now_iso(),
                            "record_type": "identifier-only"}]
        stub["extra"]["metadata_resolved"] = False
        seed_rec = stub
        seed_evidence = [{"step": "resolve", "how": f"identifier from {hint['source']} kept "
                                                   f"without metadata (no source resolved it)",
                          "confidence": "low", "source": "case_input",
                          "title": "", "doi": stub["doi"]}]
        audit.log("seed_identifier_only", hint=hint)

    if seed_rec and (seed_rec.get("title") or C.identity_keys(seed_rec)):
        seed_id = graph.add(seed_rec, depth=0, direction="seed",
                            found_via=f"seed resolution ({seed_evidence[0]['how'] if seed_evidence else 'n/a'})")
        graph.nodes[seed_id]["relevance"] = 1.0
        graph.nodes[seed_id]["reasons"] = ["seed paper"]
        graph.nodes[seed_id]["roles"] = ["seed"]
        graph.nodes[seed_id]["direction"] = ["seed"]
        graph.nodes[seed_id]["depth"] = {"seed": 0}
        enrich_seed(graph, seed_id, openalex, crossref, epmc, arxiv, audit,
                    allow_live=live_enabled)
        assign_directions_from_edges(graph, seed_id)
        if live_enabled:
            seed_versions = find_seed_versions(graph, seed_id, openalex, audit)
            if seed_versions and seed_id in graph.nodes:
                graph.nodes[seed_id]["roles"] = ["seed"]
                graph.nodes[seed_id]["direction"] = ["seed"]
                graph.nodes[seed_id]["depth"] = {"seed": 0}

    status_completed, status_not_completed = [], []
    status_errors = [f"case.json: {n}" for n in load_notes]
    stop_reasons = []
    if seed_id and not graph.nodes[seed_id].get("title"):
        status_not_completed.append("seed metadata (title/abstract) could not be resolved; "
                                    "only the identifier from the case is known")
        status_errors.append("seed metadata unresolved: no source returned this record")

    if seed_id:
        if live_enabled:
            expander = G.Expander(
                openalex, graph, audit=audit, deadline=deadline,
                max_nodes=max_nodes,
                depth_backward=max(1, depth_backward),
                depth_forward=max(1, depth_forward),
                per_node_forward=per_node_forward,
                seed_alias_ids=[v["openalex_id"] for v in seed_versions])
            try:
                exp = expander.run(seed_id)
                stop_reasons = exp["stop_reasons"]
                status_completed.append(
                    f"citation graph expanded around the seed (nodes={len(graph.nodes)})")
            except C.BudgetExceeded as exc:
                stop_reasons = list(expander.stop_reasons) + ["http_budget"]
                status_errors.append(f"expansion stopped by budget: {exc}")
            except Exception as exc:  # never lose the partial graph to one bad response
                stop_reasons = list(expander.stop_reasons) + ["expansion_error"]
                status_errors.append(f"expansion failed: {type(exc).__name__}: {exc}")
        else:
            stop_reasons = ["offline_mode"]
            status_completed.append("local material parsed; live expansion disabled (--offline)")
    else:
        status_errors.append("seed paper unresolved; see seed.resolution_evidence")
        status_not_completed.append("seed resolution")

    related = {"items": [], "signals_used": [], "note": "not attempted"}
    if seed_id and not args.no_related and live_enabled:
        try:
            related = G.discover_related(graph, seed_id, openalex, audit=audit, log=log,
                                         deadline=min(deadline, time.time() + 60))
        except C.BudgetExceeded as exc:
            status_errors.append(f"related-work discovery hit the budget: {exc}")
            related = {"items": [], "signals_used": [],
                       "note": "not completed: request budget exhausted"}
        except Exception as exc:
            status_errors.append(f"related-work discovery failed: {type(exc).__name__}: {exc}")
            related = {"items": [], "signals_used": [], "note": "not completed"}

    try:
        merges = G.dedupe_graph(graph, audit=audit, protect=seed_id) if len(graph.nodes) > 1 else \
            {"applied": [], "candidate_merges": [], "conflicts": []}
    except Exception as exc:
        merges = {"applied": [], "candidate_merges": [], "conflicts": [],
                  "error": f"{type(exc).__name__}: {exc}"}
        status_errors.append(f"identity resolution failed: {type(exc).__name__}: {exc}")
    merges["add_time_merges"] = graph.auto_merges[:50]
    merges["add_time_merge_count"] = len(graph.auto_merges)
    if seed_id and seed_id not in graph.nodes:
        seed_id = None  # never merge the seed away

    G.score_relevance(graph, seed_id) if seed_id else None

    paths = []
    if seed_id:
        target_tokens = list(dict.fromkeys(constraints.get("targets") + args.target))
        auto_targets = []
        if not target_tokens:
            direct = set()
            for e in graph.edges:
                if e["citing"] == seed_id:
                    direct.add(e["cited"])
                elif e["cited"] == seed_id:
                    direct.add(e["citing"])
            far = [n for n in graph.nodes.values()
                   if n["node_id"] != seed_id and n["node_id"] not in direct
                   and n.get("title")
                   and min([v for v in (n.get("depth") or {}).values()] or [0]) >= 2]
            far.sort(key=lambda n: -(n.get("relevance") or 0))
            auto_targets = [n["node_id"] for n in far[:3]]
        for token in target_tokens:
            try:
                nid, how = resolve_target_node(graph, token, openalex, crossref,
                                               allow_live=live_enabled)
            except C.BudgetExceeded as exc:
                status_not_completed.append(f"path to target {token!r}: budget ({exc})")
                continue
            except Exception as exc:
                status_not_completed.append(f"path to target {token!r}: "
                                            f"{type(exc).__name__}: {exc}")
                continue
            if not nid:
                status_not_completed.append(f"path to target {token!r}: {how}")
                continue
            p = G.shortest_path(graph, seed_id, nid)
            if not p and live_enabled:
                try:
                    bridge_path(graph, seed_id, nid, openalex, audit)
                except Exception as exc:
                    audit.log("bridge_error", target=nid, error=str(exc)[:200])
                p = G.shortest_path(graph, seed_id, nid)
            if p:
                p["resolution"] = how
                p["target_title"] = graph.nodes[nid].get("title")
                p["target_doi"] = C.norm_doi(graph.nodes[nid].get("doi"))
                paths.append(p)
            else:
                paths.append({"target": nid, "target_title": graph.nodes[nid].get("title"),
                              "target_doi": C.norm_doi(graph.nodes[nid].get("doi")),
                              "hops": [], "length": 0, "direct": False,
                              "complete": False,
                              "note": "no citation chain found within the expanded graph; "
                                      "the two works are not connected by the retained edges"})
        for nid in auto_targets:
            p = G.shortest_path(graph, seed_id, nid)
            if p:
                p["resolution"] = "auto_selected_related_work"
                p["target_title"] = graph.nodes[nid].get("title")
                p["target_doi"] = C.norm_doi(graph.nodes[nid].get("doi"))
                paths.append(p)
            else:
                paths.append({"target": nid, "target_title": graph.nodes[nid].get("title"),
                              "target_doi": C.norm_doi(graph.nodes[nid].get("doi")),
                              "hops": [], "length": 0, "direct": False, "complete": False,
                              "resolution": "auto_selected_related_work",
                              "note": "this work is related by co-citation or bibliographic "
                                      "coupling but no citation edge connects it to the seed in "
                                      "the retained graph, so no hop-by-hop chain is claimed"})
        if paths:
            status_completed.append(f"{len(paths)} citation path(s) explained")

    try:
        network = G.network_structure(graph, seed_id) if seed_id else {
            "clusters": [], "foundational_works": [], "bridging_works": [],
            "recent_hotspots": [], "summary": {"nodes": 0, "edges": 0, "clusters": 0}}
    except Exception as exc:
        network = {"clusters": [], "foundational_works": [], "bridging_works": [],
                   "recent_hotspots": [],
                   "summary": {"nodes": len(graph.nodes), "edges": len(graph.edges),
                               "clusters": 0},
                   "error": f"{type(exc).__name__}: {exc}"}
        status_errors.append(f"network analysis failed: {type(exc).__name__}: {exc}")

    candidates = candidates_from_graph(graph, seed_id, related, constraints,
                                       top_k=max(1, top_k)) if seed_id else []

    nodes_table = [{
        "node_id": nid,
        "title": node.get("title") or "",
        "year": node.get("year"),
        "doi": C.norm_doi(node.get("doi")),
        "openalex_id": node.get("openalex_id") or "",
        "type": node.get("type") or "",
        "direction": ("seed" if nid == seed_id else
                      "related" if nid in {it["node_id"] for it in related.get("items", [])} else
                      "bidirectional" if {"forward", "backward"} <= set(node.get("direction") or []) else
                      "forward" if "forward" in (node.get("direction") or []) else
                      "backward" if "backward" in (node.get("direction") or []) else "unclassified"),
        "depth": min([v for v in (node.get("depth") or {}).values()] or [0]),
        "relevance": round(node.get("relevance") or 0.0, 4),
        "is_retracted": node.get("is_retracted"),
    } for nid, node in graph.nodes.items() if node.get("title") or C.identity_keys(node)]
    nodes_table.sort(key=lambda n: -n["relevance"])
    key_prior = provenance_highlights(candidates, limit=15)
    edges = build_edges(graph, seed_id) if seed_id else []
    evidence = build_evidence(candidates, edges, paths)
    queries = [{"at": e.get("at"), "operation": e.get("kind"),
                "detail": {k: v for k, v in e.items() if k not in ("at", "kind")}}
               for e in audit.entries
               if e.get("kind") in ("backward_expand", "forward_expand", "coupling_query",
                                    "co_citation", "related_prior", "bridge_attempt",
                                    "local_scan", "seed_enrich", "no_references",
                                    "no_citations", "enrich_doi_only", "dedupe",
                                    "expansion_stop")]
    queries = queries[:120]

    # -- coverage -------------------------------------------------------
    back_edges = [e for e in edges if e["direction_relative_to_seed"] in ("backward", "backward_chain")]
    fwd_edges = [e for e in edges if e["direction_relative_to_seed"] in ("forward", "forward_chain")]
    unresolved_refs = sum(1 for n in graph.nodes.values()
                          if not n.get("title") and C.norm_doi(n.get("doi")))
    missing_meta = Counter()
    for row in candidates:
        for f in row["metadata_missing"]:
            missing_meta[f] += 1
    screened = [{"title": r.get("title"), "reason": r.get("screened_out")}
                for r in _apply_constraints(list(graph_rows(graph, seed_id)), constraints)
                if r.get("screened_out")]
    depth_dist = Counter()
    for node in graph.nodes.values():
        if node.get("roles") == ["seed"]:
            continue
        depths = [v for v in (node.get("depth") or {}).values()]
        depth_dist[min(depths) if depths else "unclassified"] += 1
    coverage = {
        "depth_distribution": {str(k): v for k, v in
                               sorted(depth_dist.items(), key=lambda kv: str(kv[0]))},
        "backward_nodes": sum(1 for n in graph.nodes.values()
                              if ("backward" in (n.get("direction") or [])) and n["node_id"] != seed_id),        "forward_nodes": sum(1 for n in graph.nodes.values()
                             if ("forward" in (n.get("direction") or [])) and n["node_id"] != seed_id),
        "related_nodes": len({it["node_id"] for it in related.get("items", [])}),
        "seed_versions": len(seed_versions),
        "backward_edges": len(back_edges),
        "forward_edges": len(fwd_edges),
        "unique_records": max(0, len(graph.nodes) - (1 if seed_id else 0)),
        "candidates_returned": len(candidates),
        "raw_records": graph.stats["records_seen"],
        "records_merged": graph.stats["merged_into_existing"],
        "unresolved_reference_records": unresolved_refs,
        "missing_metadata": dict(missing_meta),
        "screened_out": screened[:20],
        "local_material": {"files": local_summary["files_scanned"],
                           "records": local_summary["records"],
                           "edges_declared": local_stats["edges_declared"],
                           "edges_resolved": local_stats["edges_resolved"],
                           "errors": local_summary["errors"][:10]},
        "gaps": [],
    }
    if not seed_id:
        coverage["gaps"].append("seed paper unresolved: no citation expansion was possible")
    elif not graph.nodes[seed_id].get("title"):
        coverage["gaps"].append("seed metadata unresolved (identifier only); citation expansion "
                                "needs a title/abstract-bearing record from a source")
    if stop_reasons:
        coverage["gaps"].append("expansion stopped early: " + ", ".join(stop_reasons))
    if unresolved_refs:
        coverage["gaps"].append(f"{unresolved_refs} cited work(s) are known only by DOI; their "
                                f"metadata could not be resolved")
    if live_enabled and candidates:
        coverage["gaps"].append(
            f"forward expansion keeps at most {per_node_forward} citing works for the "
            f"seed and {min(20, per_node_forward)} per deeper node (sorted by citation "
            f"count); citing works below that cut-off are not enumerated")
    if live_enabled and not http.calls and not http.cache_hits:
        coverage["gaps"].append("no live source responded; results rely on local material only")

    # -- status ---------------------------------------------------------
    if not seed_id:
        state = "no_seed"
    elif not candidates:
        state = "no_data"
    elif stop_reasons or http.errors:
        state = "partial"
    else:
        state = "ok"
    if not live_enabled:
        state = "partial" if state in ("ok", "partial") else state
    for err in http.errors[:6]:
        status_errors.append(f"source {err['source']}: {err['error']}")
    if http.errors:
        status_not_completed.append(f"{len(http.errors)} source request(s) failed "
                                    f"(see sources.*.last_error)")
    retracted = [c for c in candidates if c.get("is_retracted")]
    if retracted:
        uncertainty.append(f"{len(retracted)} traced work(s) are flagged as retracted "
                           f"(OpenAlex/Crossref); they are kept in the graph but must not be "
                           f"used as method evidence without checking the retraction notice.")
    if (result_seed := (graph.nodes.get(seed_id) if seed_id else None)) and result_seed.get("is_retracted"):
        uncertainty.append("the seed itself is flagged as retracted; its citation neighbourhood "
                           "may be affected by the retraction.")
    source_summary = http.summary()["sources"]
    source_summary["local_material"] = {
        "calls": 0, "cache_hits": 0,
        "errors": len(local_summary["errors"]),
        "last_error": (local_summary["errors"][0]["error"] if local_summary["errors"] else None),
        "files": local_summary["files_scanned"],
        "records": local_summary["records"],
        "edges": local_summary["edges"],
    }
    if not live_enabled:
        source_summary = {"local_material": source_summary["local_material"]}
    uncertainty = []
    if not live_enabled:
        uncertainty.append("offline mode: only the case's local material was read; no live "
                           "citation index was queried, so coverage is limited to what the "
                           "organizer shipped.")
    if live_enabled:
        uncertainty.append("forward expansion uses OpenAlex cited-by with a per-node cap "
                           f"({per_node_forward} most-cited citing works); less-cited "
                           "citing works are not enumerated.")
        uncertainty.append("OpenAlex/Crossref metadata can lag or disagree with the publisher "
                           "record; conflicting fields were merged to the most complete value "
                           "and are visible per record in `sources`.")
    if related.get("items"):
        uncertainty.append("co-citation is estimated from the reference lists of the top citers "
                           "in the graph, not from a complete co-citation index.")
    if merges.get("applied"):
        uncertainty.append("identity merges R4/R5 rely on title similarity plus year/author "
                           "overlap; each merge is listed with its similarity so it can be "
                           "rejected by a reviewer.")
    if not paths:
        uncertainty.append("no citation path to a distant target could be demonstrated; this is "
                           "reported as a gap rather than a fabricated chain.")
    uncertainty.append("relevance scores are heuristic (link + topic + impact + author); they "
                       "rank the traced neighbourhood, they are not a peer-review judgement.")
    limitations = [
        "Citation direction is asserted only where a source provides it (OpenAlex "
        "referenced_works, local reference lists, Europe PMC references/citations).",
        "Retraction status comes from OpenAlex `is_retracted` and Crossref update relations; "
        "absence of the flag is not proof that a paper is not retracted.",
        "No full text was read: method/data provenance claims are inferred from the citation "
        "position and the record metadata, not from the sentences of the papers.",
        "The seed and candidates are limited to works indexed by the queried sources; very new "
        "preprints may have no citations in any index.",
    ]
    if not seed_id:
        status_errors.append("cannot expand citations without a resolved seed")

    reciprocal = [{"citing": e["citing_node"], "cited": e["cited_node"],
                   "citing_title": C.trunc(e.get("citing_title"), 120),
                   "cited_title": C.trunc(e.get("cited_title"), 120)}
                  for e in edges if e.get("reciprocal")]
    data_quality = {
        "reciprocal_citations": reciprocal[:10],
        "reciprocal_citation_count": len(reciprocal),
        "retracted_works": [{"title": C.trunc(c.get("title"), 140), "doi": c.get("doi")}
                            for c in candidates if c.get("is_retracted")][:10],
        "same_title_conflicts": (merges.get("conflicts") or [])[:10],
        "unresolved_identifier_records": unresolved_refs,
        "missing_metadata_counts": dict(missing_meta),
        "note": ("these are data-quality findings from the sources, not errors of the pipeline; "
                 "each one is kept visible instead of being silently normalised away"),
    }
    if reciprocal:
        uncertainty.append(
            f"{len(reciprocal)} pair(s) of works cite each other in the source data (companion "
            f"papers or a reference-list artefact); both directions are retained and the "
            f"affected paths say so.")

    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0))
    result = {
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION,
                  "entry": "scripts/cttrace.py"},
        "case_id": case_id,
        "question": {"text": question, "source": question_source,
                     "task_md": task_path},
        "seed": {
            "input": {"value": (hints[0]["value"] if hints else ""),
                      "kind": (hints[0]["kind"] if hints else ""),
                      "source": (hints[0]["source"] if hints else "")},
            "resolved": _seed_payload(graph, seed_id),
            "resolution_evidence": seed_evidence,
            "versions_discovered": seed_versions,
            "alternatives": alternatives,
            "ambiguous": bool(seed_rec.get("extra", {}).get("ambiguous")) if seed_rec else False,
            "hints": hints[:8],
        },
        "candidates": candidates,
        "nodes": nodes_table,
        "key_prior_works": key_prior,
        "edges": edges,
        "evidence": evidence,
        "queries": queries,
        "related": related,
        "paths": paths,
        "network": network,
        "identity_merges": merges,
        "data_quality": data_quality,
        "coverage": coverage,
        "constraints": constraints,
        "metrics": {
            "candidates": len(candidates),
            "high_relevance": sum(1 for c in candidates if c["relevance_band"] == "high"),
            "edges": len(edges),
            "nodes": len(graph.nodes),
            "paths": len(paths),
            "identity_merges": len(merges.get("applied", [])),
            "source_calls": http.calls,
            "cache_hits": http.cache_hits,
            "runtime_s": round(time.time() - t0, 2),
        },
        "sources": source_summary,
        "status": {"state": state,
                   "completed": status_completed,
                   "not_completed": status_not_completed,
                   "errors": status_errors[:20],
                   "stop_reasons": stop_reasons,
                   "budget": {"http_calls": http.calls, "max_http_calls": http.max_calls,
                              "elapsed_s": round(time.time() - t0, 2),
                              "time_budget_s": args.time_budget,
                              "nodes": len(graph.nodes), "max_nodes": max_nodes}},
        "uncertainty": uncertainty,
        "limitations": limitations,
        "change_log": [
            {"at": C.now_iso(), "change": "parsed case", "detail": {
                "materials": material_roots, "hints": len(hints), "local_records": local_summary["records"]}},
            {"at": C.now_iso(), "change": "seed resolved", "detail": {"node": seed_id,
                                                                     "how": seed_evidence[0]["how"] if seed_evidence else None}},
            {"at": C.now_iso(), "change": "citation graph expanded", "detail": graph.stats_summary()},
            {"at": C.now_iso(), "change": "identity resolution", "detail": {
                "merged": len(merges.get("applied", [])),
                "conflicts_kept_apart": len(merges.get("conflicts", []))}},
            {"at": C.now_iso(), "change": "related work discovery", "detail": {
                "items": len(related.get("items", [])), "signals": related.get("signals_used")}},
            {"at": C.now_iso(), "change": "paths and network summarised", "detail": {
                "paths": len(paths), "clusters": len(network.get("clusters", []))}},
        ],
        "artifacts": {},
        "runtime": {"started_at": started, "finished_at": C.now_iso(),
                    "python": sys.version.split()[0], "cwd": os.getcwd(),
                    "offline": not live_enabled},
    }

    fields, spec = C.extract_contract(case)
    canonical, contract_cov = C.apply_contract(result, fields, spec)
    # the contract projection keeps case_id and full payload; artifacts are added afterwards
    report_path = os.path.join(out_dir, "report.md")
    edges_csv = os.path.join(out_dir, "edges.csv")
    cand_csv = os.path.join(out_dir, "candidates.csv")
    paths_json = os.path.join(out_dir, "paths.json")
    artifacts = {"report": report_path, "edges_csv": edges_csv,
                 "candidates_csv": cand_csv, "paths_json": paths_json,
                 "run_log": audit.path, "cache_dir": cache_dir}
    result["artifacts"] = artifacts
    canonical["artifacts"] = artifacts

    C.write_csv(edges_csv, edges, ["edge_id", "citing_node", "citing_title", "citing_doi",
                                   "cited_node", "cited_title", "cited_doi", "relation",
                                   "direction_relative_to_seed", "sources", "source_id",
                                   "url", "retrieved_at"])
    C.write_csv(cand_csv, candidates, ["rank", "node_id", "title", "authors_short", "year",
                                       "venue", "doi", "pmid", "arxiv_id", "openalex_id",
                                       "type", "citation_direction", "depth", "relevance",
                                       "relevance_band", "cited_by_count", "is_retracted",
                                       "reference_position", "role_hint", "metadata_missing",
                                       "relevance_reasons"])
    C.write_json(paths_json, {"case_id": case_id, "paths": paths})
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write(build_report(result, graph, seed_id) if seed_id else
                 _no_seed_report(result))
    audit.log("finished", state=state, candidates=len(candidates), nodes=len(graph.nodes),
              edges=len(edges), paths=len(paths))

    payload = canonical if fields else result
    C.write_json(out_path, payload)
    C.write_json(os.path.join(out_dir, "run_summary.json"), {
        "case_id": case_id, "state": state, "candidates": len(candidates),
        "nodes": len(graph.nodes), "edges": len(edges), "paths": len(paths),
        "runtime_s": result["metrics"]["runtime_s"],
        "sources": result["sources"], "contract": contract_cov,
    })
    summary = {"ok": state in ("ok", "partial", "no_data"), "state": state,
               "has_results": bool(candidates), "case_id": case_id,
               "seed": (result["seed"]["resolved"] or {}).get("title"),
               "candidates": len(candidates), "edges": len(edges), "paths": len(paths),
               "merged": len(merges.get("applied", [])), "runtime_s": result["metrics"]["runtime_s"],
               "result": out_path}
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if state in ("ok", "partial", "no_data") else 1


def graph_rows(graph, seed_id):
    for nid, node in graph.nodes.items():
        if nid == seed_id:
            continue
        yield {"title": node.get("title"), "year": node.get("year"),
               "venue": node.get("venue")}


def _seed_payload(graph, seed_id):
    if not seed_id or seed_id not in graph.nodes:
        return {}
    node = graph.nodes[seed_id]
    return {
        "node_id": seed_id,
        "title": node.get("title"),
        "authors": [a.get("name") for a in (node.get("authors") or [])][:12],
        "authors_short": _authors_short(node.get("authors")),
        "year": node.get("year"),
        "venue": node.get("venue"),
        "doi": C.norm_doi(node.get("doi")),
        "pmid": node.get("pmid") or "",
        "arxiv_id": node.get("arxiv_id") or "",
        "openalex_id": node.get("openalex_id") or "",
        "type": node.get("type") or "",
        "cited_by_count": node.get("cited_by_count"),
        "reference_count": node.get("reference_count"),
        "is_retracted": node.get("is_retracted"),
        "sources": node.get("sources") or [],
        "abstract": C.trunc(node.get("abstract"), 1500),
    }


def _no_seed_report(result):
    lines = [f"# Citation trace report — `{result['case_id']}`", "",
             f"Generated {result['runtime']['finished_at']} · state `{result['status']['state']}`",
             "", "## Seed paper", "",
             "**No seed paper could be resolved.**", ""]
    if result["seed"].get("hints"):
        lines += ["Candidate identifiers found in the input:", ""]
        for h in result["seed"]["hints"]:
            lines.append(f"- `{h['kind']}` = {h['value']!r} (from {h['source']})")
        lines.append("")
    lines += ["Nothing was expanded, and no paper was invented to fill the gap. "
              "Re-run with `--seed <DOI|arXiv id|PMID|title>` once the identifier is known.",
              "", "## Status", ""]
    for c in result["status"]["completed"]:
        lines.append(f"- completed: {c}")
    for c in result["status"]["not_completed"]:
        lines.append(f"- not completed: {c}")
    for c in result["status"]["errors"]:
        lines.append(f"- error: {c}")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
