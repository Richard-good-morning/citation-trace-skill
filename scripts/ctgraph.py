"""Citation graph: building, direction-aware expansion, identity de-duplication,
related-work discovery, path explanation and network structure.

Design rules
------------
* An edge is stored as (citing -> cited): "the citing work references the cited work".
  Direction relative to the seed is derived, never guessed: a reference found in the
  seed's reference list is a BACKWARD edge; a work whose reference list contains the
  seed is a FORWARD edge.
* Every node and edge keeps the source URL/id and the retrieval time it came from.
* Budgets are explicit; when one is hit the reason is logged, not hidden.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict, deque

import copy

import ctcore as C

STOP = {"a", "an", "the", "of", "on", "in", "for", "and", "to", "with", "by", "from",
        "at", "as", "is", "are", "via", "using", "toward", "towards", "into", "under",
        "between", "its", "their", "this", "that", "we", "can", "how", "why", "what",
        "study", "analysis", "based", "new", "novel", "approach", "method", "results"}


def _terms(text, limit=8):
    toks = [t for t in re.findall(r"[a-z][a-z0-9\-]{2,}", C.norm(text)) if t not in STOP]
    return [t for t, _ in Counter(toks).most_common(limit)]


class Graph:
    def __init__(self, log=None):
        self.nodes = {}
        self.edges = []
        self._edge_index = {}
        self._by_key = {}
        self._by_title = {}
        self._next = 1
        self.log = log or (lambda *a, **k: None)
        self.auto_merges = []
        self.stats = {"records_seen": 0, "merged_into_existing": 0, "created": 0,
                      "edges_added": 0, "edges_deduped": 0}

    # -- nodes -----------------------------------------------------------
    def node(self, nid):
        return self.nodes.get(nid)

    def _new_id(self):
        nid = f"P{self._next:04d}"
        self._next += 1
        return nid

    def find(self, rec):
        for key in C.identity_keys(rec):
            if key in self._by_key:
                return self._by_key[key]
        tk = C.title_key(rec.get("title"))
        if tk and tk in self._by_title:
            nid = self._by_title[tk]
            a = self.nodes[nid]
            ay, by = a.get("year"), rec.get("year")
            # exact title + same year: almost certainly the same record arriving twice.
            # A year gap means preprint/publisher versions, which the dedupe pass
            # handles explicitly so the merge decision stays visible.
            if ay is None or by is None or ay == by:
                return nid
        return None

    def add(self, rec, depth=None, direction=None, found_via=None):
        """Add a normalized record, merging with an existing node when it is the same work."""
        self.stats["records_seen"] += 1
        nid = self.find(rec)
        if nid:
            self.stats["merged_into_existing"] += 1
            node = self.nodes[nid]
            if node is not rec and not set(C.identity_keys(node)) & set(C.identity_keys(rec)):
                self.auto_merges.append({
                    "rule": "R0_same_title_same_year",
                    "kept": nid,
                    "title": node.get("title"),
                    "incoming": {"title": rec.get("title"), "doi": C.norm_doi(rec.get("doi")),
                                 "year": rec.get("year"), "source": (rec.get("sources") or [{}])[0]},
                    "why": "identical normalized title and equal (or unknown) publication year",
                })
            if node is rec:
                merged = node
            else:
                merged = C.merge_records(node, rec)
            merged["node_id"] = nid
            merged["depth"] = _min_depth(merged.get("depth"), (rec.get("depth") if node is not rec else None))
            merged["direction"] = sorted(set(merged.get("direction") or []) |
                                         set((rec.get("direction") if node is not rec else []) or []))
            merged["found_via"] = list(merged.get("found_via") or [])
            for k, v in (rec.get("extra") or {}).items():
                merged["extra"].setdefault(k, v)
            self.nodes[nid] = merged
        else:
            nid = self._new_id()
            node = dict(rec)
            node["extra"] = copy.deepcopy(rec.get("extra") or {})
            node["sources"] = copy.deepcopy(rec.get("sources") or [])
            node["node_id"] = nid
            node["depth"] = {}
            node["direction"] = []
            node["found_via"] = []
            node["relevance"] = 0.0
            node["reasons"] = []
            node["roles"] = []
            self.nodes[nid] = node
            self.stats["created"] += 1
            for key in C.identity_keys(node):
                self._by_key.setdefault(key, nid)
            tk = C.title_key(node.get("title"))
            if tk:
                self._by_title.setdefault(tk, nid)
        node = self.nodes[nid]
        if direction:
            if direction not in node["direction"]:
                node["direction"].append(direction)
            if depth is not None:
                prev = node["depth"].get(direction)
                node["depth"][direction] = depth if prev is None else min(prev, depth)
        if found_via:
            node["found_via"].append(found_via)
        return nid

    def merge_nodes(self, keep_id, drop_id, reason, evidence=None):
        """Fuzzy-merge two nodes that strict identity keys did not catch."""
        keep, drop = self.nodes.get(keep_id), self.nodes.get(drop_id)
        if not keep or not drop or keep_id == drop_id:
            return keep_id
        merged = C.merge_records(keep, drop)
        merged["node_id"] = keep_id
        merged["depth"] = _min_depth(keep.get("depth"), drop.get("depth"))
        merged["direction"] = sorted(set(keep.get("direction") or []) | set(drop.get("direction") or []))
        merged["found_via"] = (keep.get("found_via") or []) + [
            f"{x} (merged from {drop_id})" for x in (drop.get("found_via") or [])]
        merged["roles"] = keep.get("roles") or []
        merged["relevance"] = max(keep.get("relevance") or 0, drop.get("relevance") or 0)
        merged["reasons"] = (keep.get("reasons") or []) + (drop.get("reasons") or [])
        merged["merge_evidence"] = (keep.get("merge_evidence") or []) + [{
            "reason": reason, "dropped_node": drop_id,
            "dropped_title": drop.get("title"), "evidence": evidence or []
        }]
        alt = list(keep.get("alternate_ids") or [])
        for key in C.identity_keys(drop):
            if key not in C.identity_keys(merged) and key not in alt:
                alt.append(key)
        if alt:
            merged["alternate_ids"] = alt
            merged["versions"] = (keep.get("versions") or []) + [{
                "doi": C.norm_doi(drop.get("doi")), "year": drop.get("year"),
                "venue": drop.get("venue"), "type": drop.get("type"),
                "source": (drop.get("sources") or [{}])[0].get("source"),
                "merged_because": reason,
            }]
        self.nodes[keep_id] = merged
        del self.nodes[drop_id]
        for key, nid in list(self._by_key.items()):
            if nid == drop_id:
                self._by_key[key] = keep_id
        for key, nid in list(self._by_title.items()):
            if nid == drop_id:
                self._by_title[key] = keep_id
        for e in self.edges:
            if e["citing"] == drop_id:
                e["citing"] = keep_id
            if e["cited"] == drop_id:
                e["cited"] = keep_id
        # re-wiring can create duplicate or self edges: rebuild the index and fold them
        rebuilt, index = [], {}
        for e in self.edges:
            if e["citing"] == e["cited"]:
                continue
            key = (e["citing"], e["cited"])
            if key in index:
                target = index[key]
                for s in e.get("sources") or []:
                    if s not in target["sources"]:
                        target["sources"].append(s)
                continue
            index[key] = e
            rebuilt.append(e)
        self.edges = rebuilt
        self._edge_index = index
        return keep_id

    # -- edges -----------------------------------------------------------
    def add_edge(self, citing, cited, source, url="", source_id="", retrieved_at=None,
                 context="", relation="reference", extra=None):
        if not citing or not cited or citing == cited:
            return False
        if citing not in self.nodes or cited not in self.nodes:
            return False
        key = (citing, cited)
        if key in self._edge_index:
            e = self._edge_index[key]
            if source and source not in e["sources"]:
                e["sources"].append(source)
            if context and not e.get("context"):
                e["context"] = context
            self.stats["edges_deduped"] += 1
            return False
        edge = {
            "edge_id": f"E{len(self.edges) + 1:05d}",
            "citing": citing, "cited": cited, "relation": relation,
            "sources": [source] if source else [],
            "url": url, "source_id": source_id,
            "retrieved_at": retrieved_at or C.now_iso(),
            "context": context or "",
        }
        if extra:
            edge.update(extra)
        self.edges.append(edge)
        self._edge_index[key] = edge
        reverse = self._edge_index.get((cited, citing))
        if reverse:
            edge["reciprocal"] = True
            reverse["reciprocal"] = True
        self.stats["edges_added"] += 1
        return True

    def neighbors(self, nid):
        out = set()
        for e in self.edges:
            if e["citing"] == nid:
                out.add(e["cited"])
            elif e["cited"] == nid:
                out.add(e["citing"])
        return out

    def in_degree(self, nid):
        return sum(1 for e in self.edges if e["cited"] == nid)

    def out_degree(self, nid):
        return sum(1 for e in self.edges if e["citing"] == nid)

    def edge_between(self, a, b):
        return self._edge_index.get((a, b)) or self._edge_index.get((b, a))

    def edge_direction(self, from_id, to_id):
        if (from_id, to_id) in self._edge_index:
            return "forward"       # from_id cites to_id, i.e. we move further back in time
        if (to_id, from_id) in self._edge_index:
            return "backward"
        return "none"

    def stats_summary(self):
        return dict(self.stats, nodes=len(self.nodes), edges=len(self.edges))


def _min_depth(a, b):
    a, b = a or {}, b or {}
    out = dict(a)
    for k, v in b.items():
        out[k] = v if k not in out else min(out[k], v)
    return out


# --------------------------------------------------------------------------
# relevance
# --------------------------------------------------------------------------

def _topic_set(node):
    s = set()
    for t in (node.get("topics") or []):
        s |= set(C.title_tokens(t))
    for k in (node.get("keywords") or []):
        s |= set(C.title_tokens(k))
    s |= set(C.title_tokens(node.get("title")))
    return {x for x in s if x not in STOP and len(x) > 2}


def score_relevance(graph, seed_id, current_year=None):
    """Score every node 0..1 with explicit, inspectable reasons."""
    current_year = current_year or time.gmtime().tm_year
    seed = graph.nodes[seed_id]
    seed_topics = _topic_set(seed)
    seed_authors = set(C.author_surnames(seed.get("authors")))
    direct = set()
    for e in graph.edges:
        if e["citing"] == seed_id:
            direct.add(e["cited"])
        elif e["cited"] == seed_id:
            direct.add(e["citing"])
    one_hop = set()
    for nid in direct:
        one_hop |= graph.neighbors(nid)

    for nid, node in graph.nodes.items():
        if nid == seed_id:
            node["relevance"] = 1.0
            node["reasons"] = ["seed paper"]
            continue
        reasons = []
        if nid in direct:
            link = 1.0
            reasons.append("direct citation link with the seed (+0.42)")
        elif nid in one_hop:
            link = 0.55
            reasons.append("two hops from the seed in the citation graph (+0.23)")
        else:
            link = 0.25
        topics = _topic_set(node)
        overlap = len(seed_topics & topics) / max(1, min(len(seed_topics), len(topics))) \
            if seed_topics and topics else 0.0
        overlap = min(1.0, overlap)
        if overlap > 0.05:
            shared = sorted(seed_topics & topics)[:6]
            reasons.append(f"topic overlap {overlap:.2f} on {', '.join(shared)} (+{0.24 * overlap:.2f})")
        cites = node.get("cited_by_count") or 0
        impact = min(1.0, math.log10(1 + cites) / 4.0) if cites else 0.0
        if impact:
            reasons.append(f"cited_by_count={cites} (impact {impact:.2f}, +{0.16 * impact:.2f})")
        auth = len(seed_authors & set(C.author_surnames(node.get("authors")))) \
            / max(1, len(seed_authors)) if seed_authors else 0.0
        if auth:
            reasons.append(f"shared author(s) {auth:.2f} (+{0.10 * auth:.2f})")
        depth = min([v for v in (node.get("depth") or {}).values()] or [3])
        depth_pen = 0.0 if depth <= 1 else (0.04 if depth == 2 else 0.09)
        if depth_pen:
            reasons.append(f"depth {depth} penalty (-{depth_pen:.2f})")
        recency = 0.0
        if "forward" in (node.get("direction") or []) and node.get("year"):
            age = max(0, current_year - node["year"])
            recency = max(0.0, 0.06 - 0.01 * age)
            if recency:
                reasons.append(f"recent citing work ({node['year']}, +{recency:.2f})")
        score = 0.42 * link + 0.24 * overlap + 0.16 * impact + 0.10 * auth + recency - depth_pen
        node["relevance"] = round(C.clamp(score), 4)
        node["reasons"] = reasons
    return graph


# --------------------------------------------------------------------------
# expansion
# --------------------------------------------------------------------------

class Expander:
    def __init__(self, openalex, graph, audit=None, log=None, deadline=None,
                 max_nodes=300, depth_backward=2, depth_forward=2,
                 per_node_forward=40, per_node_backward=80,
                 per_node_forward_deep=20, per_node_backward_deep=20,
                 min_new_ratio=0.04, seed_alias_ids=()):
        self.oa = openalex
        self.g = graph
        self.audit = audit
        self.log = log or (lambda *a, **k: None)
        self.deadline = deadline or (time.time() + 300)
        self.max_nodes = max_nodes
        self.depth_backward = depth_backward
        self.depth_forward = depth_forward
        self.per_node_forward = per_node_forward
        self.per_node_backward = per_node_backward
        self.per_node_forward_deep = per_node_forward_deep
        self.per_node_backward_deep = per_node_backward_deep
        self.min_new_ratio = min_new_ratio
        self.seed_alias_ids = list(dict.fromkeys(x for x in seed_alias_ids if x))
        self.stop_reasons = []
        self.calls = Counter()

    def _a(self, kind, **kw):
        if self.audit:
            self.audit.log(kind, **kw)

    def _budget_ok(self, reserve=8.0):
        return time.time() < self.deadline - reserve

    def _stopped(self, reason, detail=""):
        if reason not in self.stop_reasons:
            self.stop_reasons.append(reason)
        self._a("expansion_stop", reason=reason, detail=detail)

    def _ensure_seed(self, seed_id):
        node = self.g.nodes[seed_id]
        if not node.get("openalex_id") and node.get("doi"):
            rec, meta = self.oa.work(node["doi"])
            if rec and rec.get("openalex_id"):
                merged = C.merge_records(node, rec)
                merged.update(node_id=seed_id, depth=node["depth"],
                              direction=node["direction"], found_via=node["found_via"],
                              relevance=1.0, reasons=["seed paper"], roles=[])
                self.g.nodes[seed_id] = merged
                self.g._by_key["openalex:" + rec["openalex_id"]] = seed_id
        return self.g.nodes[seed_id]

    # -- backward --------------------------------------------------------
    def _expand_backward_level(self, frontier, depth, node_cap):
        new_nodes, remaining = [], []
        ordered = sorted(frontier, key=lambda n: -(self.g.nodes[n].get("relevance") or 0))
        for i, nid in enumerate(ordered):
            if not self._budget_ok():
                self._stopped("time_budget", f"before backward depth {depth}")
                remaining = ordered[i:]
                break
            if len(self.g.nodes) >= node_cap:
                remaining = ordered[i:]
                break
            node = self.g.nodes[nid]
            # depth 2 spreads over many nodes: a handful of papers with ~50 references each
            # must not consume the whole layer, so the per-node list is shorter there
            limit = self.per_node_backward if depth <= 1 else self.per_node_backward_deep
            ref_ids = self.oa.reference_ids(node, limit=limit)
            self.calls["backward_nodes"] += 1
            if not ref_ids:
                self._a("no_references", node=nid, title=C.trunc(node.get("title"), 120),
                        openalex_id=node.get("openalex_id"),
                        note="no reference list available from OpenAlex for this record")
                continue
            recs = self.oa.batch(ref_ids, chunk=50)
            missing = len(ref_ids) - len(recs)
            self._a("backward_expand", node=nid, refs_listed=len(ref_ids),
                    refs_resolved=len(recs), refs_missing=missing)
            order = {rid: i for i, rid in enumerate(ref_ids)}
            for rec in recs:
                rid = self.g.add(rec, depth=depth, direction="backward",
                                 found_via=f"reference list of {nid}")
                pos = order.get(rec.get("openalex_id"))
                if self.g.add_edge(nid, rid, source="openalex",
                                   url=f"https://openalex.org/works/{node.get('openalex_id') or ''}",
                                   source_id=node.get("openalex_id") or "",
                                   relation="reference",
                                   extra={"reference_index": pos} if pos is not None else None):
                    new_nodes.append(rid)
                    if pos is not None and pos < 3:
                        self._a("early_reference", node=nid, position=pos + 1,
                                title=C.trunc(rec.get("title"), 120))
            if missing:
                self._a("unresolved_references", node=nid, count=missing)
        return [n for n in dict.fromkeys(new_nodes) if n in self.g.nodes], remaining

    # -- forward ---------------------------------------------------------
    def _expand_forward_level(self, frontier, depth, node_cap):
        new_nodes, remaining = [], []
        ordered = sorted(frontier, key=lambda n: -(self.g.nodes[n].get("relevance") or 0))
        for i, nid in enumerate(ordered):
            if not self._budget_ok():
                self._stopped("time_budget", f"before forward depth {depth}")
                remaining = ordered[i:]
                break
            if len(self.g.nodes) >= node_cap:
                remaining = ordered[i:]
                break
            node = self.g.nodes[nid]
            oa = node.get("openalex_id") or ""
            if not oa:
                continue
            limit = self.per_node_forward if depth <= 1 else self.per_node_forward_deep
            citers = self.oa.citations(oa, limit=limit,
                                       sort="cited_by_count:desc")
            self.calls["forward_nodes"] += 1
            self._a("forward_expand", node=nid, returned=len(citers),
                    requested=limit,
                    note="OpenAlex returns at most 50 per page sorted by cited_by_count")
            if not citers:
                self._a("no_citations", node=nid,
                        note="no forward citation records found (common for very recent preprints)")
            for rec in citers:
                cid = self.g.add(rec, depth=depth, direction="forward",
                                 found_via=f"cites {nid}")
                if self.g.add_edge(cid, nid, source="openalex",
                                   url=f"https://openalex.org/works/{oa}",
                                   source_id=oa, relation="citation"):
                    new_nodes.append(cid)
        return [n for n in dict.fromkeys(new_nodes) if n in self.g.nodes], remaining

    def _expand_alias_citations(self, seed_id, alias_oa_ids, node_cap):
        """Forward citations of the seed's *other versions* (preprint / proceedings /
        journal). A citer of the conference version is a citer of the same work, so the
        edge points at the seed node; otherwise version fragmentation silently hides
        forward citations behind whichever record the case happened to supply."""
        new_nodes = []
        for oa in alias_oa_ids:
            if not self._budget_ok():
                self._stopped("time_budget", "before alias-version citations")
                break
            if len(self.g.nodes) >= node_cap:
                break
            citers = self.oa.citations(oa, limit=self.per_node_forward,
                                       sort="cited_by_count:desc")
            self.calls["alias_forward_nodes"] += 1
            self._a("alias_forward_expand", seed=seed_id, version_openalex=oa,
                    returned=len(citers))
            for rec in citers:
                cid = self.g.add(rec, depth=1, direction="forward",
                                 found_via=f"cites another version of the seed ({oa})")
                if self.g.add_edge(cid, seed_id, source="openalex",
                                   url=f"https://openalex.org/works/{oa}",
                                   source_id=oa, relation="citation",
                                   extra={"via_seed_version": oa}):
                    new_nodes.append(cid)
        return [n for n in dict.fromkeys(new_nodes) if n in self.g.nodes]

    def run(self, seed_id):
        """Staged expansion with a leftover pass.

        Budget is split so that a paper with 200 references cannot starve the
        forward direction (and vice versa): depth 1 backward, depth 1 forward,
        depth 2 backward, depth 2 forward. Whatever budget is left after those
        four stages is spent on the frontier nodes the caps skipped, so a large
        ``--max-nodes`` is actually used instead of being left on the floor.
        """
        self._ensure_seed(seed_id)
        self.g.nodes[seed_id]["direction"] = ["seed"]
        score_relevance(self.g, seed_id)
        base = len(self.g.nodes)
        total = max(0, self.max_nodes - base)
        level_back, level_fwd = [], []
        pending_back, pending_fwd = [], []
        if self.depth_backward >= 1:
            cap = base + int(total * 0.30)
            level_back, pending_back = self._expand_backward_level([seed_id], 1, cap)
            self._a("backward_level", depth=1, new_nodes=len(level_back),
                    total=len(self.g.nodes))
            score_relevance(self.g, seed_id)
            if not level_back:
                self._stopped("no_new_backward", "depth 1 produced no new nodes")
        if self.depth_forward >= 1:
            cap = base + int(total * 0.58)
            level_fwd, pending_fwd = self._expand_forward_level([seed_id], 1, cap)
            self._a("forward_level", depth=1, new_nodes=len(level_fwd),
                    total=len(self.g.nodes))
            score_relevance(self.g, seed_id)
            if not level_fwd:
                self._stopped("no_new_forward", "depth 1 produced no new nodes")
        if self.depth_forward >= 1 and self.seed_alias_ids:
            cap = base + int(total * 0.70)
            alias_nodes = self._expand_alias_citations(seed_id, self.seed_alias_ids, cap)
            level_fwd = list(dict.fromkeys(level_fwd + alias_nodes))
            self._a("alias_forward_level", new_nodes=len(alias_nodes),
                    versions=len(self.seed_alias_ids), total=len(self.g.nodes))
            score_relevance(self.g, seed_id)
        if self.depth_backward >= 2 and level_back:
            cap = base + int(total * 0.74)
            deeper, rest = self._expand_backward_level(level_back, 2, cap)
            pending_back = rest + pending_back
            self._a("backward_level", depth=2, new_nodes=len(deeper), total=len(self.g.nodes))
            score_relevance(self.g, seed_id)
            if not deeper and "no_new_backward" not in self.stop_reasons:
                self._stopped("no_new_backward", "depth 2 produced no new nodes")
        if self.depth_forward >= 2 and level_fwd:
            cap = base + int(total * 0.92)
            deeper, rest = self._expand_forward_level(level_fwd, 2, cap)
            pending_fwd = rest + pending_fwd
            self._a("forward_level", depth=2, new_nodes=len(deeper), total=len(self.g.nodes))
            score_relevance(self.g, seed_id)
            if not deeper and "no_new_forward" not in self.stop_reasons:
                self._stopped("no_new_forward", "depth 2 produced no new nodes")

        # leftover pass: keep expanding skipped frontier nodes until the node cap
        # or the time budget is actually reached (max 6 extra rounds)
        rounds = 0
        while rounds < 6 and (pending_back or pending_fwd) and self._budget_ok(10.0) \
                and len(self.g.nodes) < self.max_nodes:
            rounds += 1
            before = len(self.g.nodes)
            if pending_back:
                fresh, pending_back = self._expand_backward_level(pending_back, 2,
                                                                  self.max_nodes)
            else:
                fresh = []
            if pending_fwd:
                more, pending_fwd = self._expand_forward_level(pending_fwd, 2,
                                                               self.max_nodes)
                fresh = fresh + more
            self._a("leftover_pass", round=rounds, new_nodes=len(fresh),
                    pending_back=len(pending_back), pending_fwd=len(pending_fwd),
                    total=len(self.g.nodes))
            score_relevance(self.g, seed_id)
            if len(self.g.nodes) == before:
                break
        if pending_back or pending_fwd:
            self._stopped("node_budget" if len(self.g.nodes) >= self.max_nodes else "time_budget",
                          f"leftover frontier {len(pending_back)}+{len(pending_fwd)} nodes "
                          f"not expanded")
        else:
            # not a truncation: the whole reachable frontier was expanded
            self._a("frontier_exhausted", total=len(self.g.nodes))
        return {"stop_reasons": self.stop_reasons, "calls": dict(self.calls)}


# --------------------------------------------------------------------------
# identity de-duplication
# --------------------------------------------------------------------------

def dedupe_graph(graph, audit=None, protect=None):
    """Merge nodes that are the same work but arrived under different identifiers.

    Rules, strongest first:
      R1 same DOI (normalized)                      -> merge, no doubt
      R2 same arXiv id                              -> merge
      R3 same PMID                                  -> merge
      R4 title similarity >= 0.94 and |year| <= 1    -> merge (preprint/publisher)
      R5 title similarity >= 0.82, same first author, |year| <= 2
                                                    -> merge and record the weaker rule
      R6 title similarity >= 0.96 but disjoint authors and |year| >= 3
                                                    -> DO NOT merge; flag same-title-different-work
    """
    merges, conflicts = [], []
    ids = [nid for nid in graph.nodes if not graph.nodes[nid].get("roles") == ["seed"]]
    # union-find over nodes
    parent = {nid: nid for nid in graph.nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_doi, by_arxiv, by_pmid = {}, {}, {}
    for nid, node in graph.nodes.items():
        if node.get("doi") and C.norm_doi(node["doi"]) in by_doi:
            union(by_doi[C.norm_doi(node["doi"])], nid)
            merges.append({"rule": "R1_same_doi", "kept": by_doi[C.norm_doi(node["doi"])],
                           "merged": nid, "doi": C.norm_doi(node["doi"])})
        elif node.get("doi"):
            by_doi[C.norm_doi(node["doi"])] = nid
        if node.get("arxiv_id"):
            if node["arxiv_id"] in by_arxiv:
                union(by_arxiv[node["arxiv_id"]], nid)
                merges.append({"rule": "R2_same_arxiv", "kept": by_arxiv[node["arxiv_id"]],
                               "merged": nid, "arxiv": node["arxiv_id"]})
            else:
                by_arxiv[node["arxiv_id"]] = nid
        pmid = C.norm_pmid(node.get("pmid"))
        if pmid:
            if pmid in by_pmid:
                union(by_pmid[pmid], nid)
                merges.append({"rule": "R3_same_pmid", "kept": by_pmid[pmid],
                               "merged": nid, "pmid": pmid})
            else:
                by_pmid[pmid] = nid

    # fuzzy pass, bounded to keep it O(n * candidates)
    nodes = [n for n in graph.nodes.values() if n.get("title")]
    buckets = defaultdict(list)
    for node in nodes:
        toks = sorted(C.title_tokens(node.get("title")))[:3]
        if toks:
            buckets[" ".join(toks)].append(node["node_id"])
    candidates = set()
    for _, group in buckets.items():
        if len(group) > 1:
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    candidates.add((group[i], group[j]))

    for a, b in candidates:
        if find(a) == find(b):
            continue
        na, nb = graph.nodes[a], graph.nodes[b]
        sim = C.title_similarity(na.get("title"), nb.get("title"))
        ay, by = na.get("year"), nb.get("year")
        dy = abs((ay or 0) - (by or 0))
        if sim < 0.90:
            continue
        auth = C.author_overlap(na.get("authors"), nb.get("authors"))
        sa = C.author_surnames(na.get("authors"))
        sb = C.author_surnames(nb.get("authors"))
        first_a = sa[0] if sa else ""
        first_b = sb[0] if sb else ""
        doi_a, doi_b = C.norm_doi(na.get("doi")), C.norm_doi(nb.get("doi"))
        different_dois = bool(doi_a and doi_b and doi_a != doi_b)
        preprintish = any(x.get("type") == "preprint" or x.get("arxiv_id") for x in (na, nb))
        same_venue = bool(na.get("venue") and C.norm(na.get("venue")) == C.norm(nb.get("venue")))

        # near-identical titles with disjoint authors and a real year gap: two works
        if auth == 0 and dy >= 3 and first_a != first_b:
            conflicts.append({
                "kind": "same_title_different_work",
                "node_a": a, "node_b": b,
                "title_a": na.get("title"), "title_b": nb.get("title"),
                "year_a": ay, "year_b": by,
                "why_not_merged": "titles nearly identical but authors disjoint and years "
                                  "differ by >= 3; kept as separate works",
                "similarity": sim,
            })
            continue

        # publishers often host two genuinely different surveys under near-identical
        # titles; without a preprint/venue/author bridge, different DOIs stay apart
        if different_dois and not preprintish and not same_venue and sim < 0.99:
            if sim >= 0.90:
                conflicts.append({
                    "kind": "near_identical_title_different_doi",
                    "node_a": a, "node_b": b,
                    "title_a": na.get("title"), "title_b": nb.get("title"),
                    "doi_a": doi_a, "doi_b": doi_b,
                    "similarity": sim, "author_overlap": auth, "year_gap": dy,
                    "why_not_merged": "different publisher DOIs, no preprint/venue link "
                                      "and title similarity below 0.99; treated as distinct",
                })
            continue

        if sim >= 0.96 and dy <= 1 and (auth >= 0.5 or first_a == first_b):
            union(a, b)
            merges.append({"rule": "R4_title_version", "kept": a, "merged": b,
                           "similarity": sim, "author_overlap": auth, "year_gap": dy})
        elif sim >= 0.92 and dy <= 1 and first_a == first_b and auth >= 0.5 and preprintish:
            union(a, b)
            merges.append({"rule": "R5_preprint_publisher", "kept": a, "merged": b,
                           "similarity": sim, "author_overlap": auth, "year_gap": dy})

    # apply merges: keep the highest-quality node of each group
    groups = defaultdict(list)
    for nid in graph.nodes:
        groups[find(nid)].append(nid)
    applied = []
    for root, members in groups.items():
        if len(members) < 2:
            continue
        keep = max(members, key=lambda n: (C.record_quality(graph.nodes[n]) >= 8,
                                           n == protect,
                                           graph.nodes[n].get("relevance") or 0,
                                           C.record_quality(graph.nodes[n])))
        for nid in members:
            if nid == keep:
                continue
            if nid == members[0] and keep != members[0]:
                pass
            reason = "identity_merge_group"
            for m in merges:
                if {m["kept"], m["merged"]} == {keep, nid}:
                    reason = m["rule"]
                    break
            graph.merge_nodes(keep, nid, reason, evidence=[
                {"source": "identity_keys", "kept_ids": C.identity_keys(graph.nodes[keep]),
                 "dropped_ids": C.identity_keys(graph.nodes.get(nid, {}))}])
            applied.append({"kept": keep, "merged": nid, "rule": reason})
    if audit:
        audit.log("dedupe", merges_applied=len(applied), conflicts=len(conflicts),
                  rules=Counter(m["rule"] for m in merges).most_common())
    return {"applied": applied, "candidate_merges": merges, "conflicts": conflicts,
            "note": ("R4/R5 merges are probabilistic title-based identity resolution; every "
                     "decision is listed with its similarity and year gap so a reviewer can "
                     "accept or reject it.")}


# --------------------------------------------------------------------------
# related-work discovery
# --------------------------------------------------------------------------

def discover_related(graph, seed_id, openalex, audit=None, log=None, max_items=25,
                     deadline=None):
    """Co-citation, bibliographic coupling, shared authors and topic neighbourhood."""
    log = log or (lambda *a, **k: None)
    deadline = deadline or (time.time() + 120)
    seed = graph.nodes[seed_id]
    oa = seed.get("openalex_id")
    signals = {}

    def add_signal(nid, kind, weight, evidence):
        if not nid or nid == seed_id:
            return
        sig = signals.setdefault(nid, {"node_id": nid, "signals": [], "score": 0.0,
                                       "evidence": [], "shared_references": [],
                                       "co_cited_by": []})
        if kind not in [s["kind"] for s in sig["signals"]]:
            sig["signals"].append({"kind": kind, "weight": weight, "evidence": evidence})
            sig["score"] += weight
        sig["evidence"].append(evidence)

    # 1) co-citation: seed and X both appear in the reference list of the same citer
    citers = [n for n in graph.nodes.values()
              if "forward" in (n.get("direction") or [])
              and (n.get("depth") or {}).get("forward") == 1]
    citers.sort(key=lambda n: -(n.get("cited_by_count") or 0))
    co_counts = Counter()
    co_sources = defaultdict(list)
    for citer in citers[:15]:
        refs = (citer.get("extra") or {}).get("referenced_works") or []
        refset = set(refs)
        if oa and oa in refset:
            for rid in refset:
                if rid == oa:
                    continue
                co_counts[rid] += 1
                if len(co_sources[rid]) < 3:
                    co_sources[rid].append(citer.get("node_id"))
    if co_counts:
        if audit:
            audit.log("co_citation", pairs=len(co_counts), citers_examined=min(15, len(citers)))
        # resolve ids that are already nodes
        by_oa = {n.get("openalex_id"): n["node_id"] for n in graph.nodes.values()
                 if n.get("openalex_id")}
        for rid, cnt in co_counts.most_common(20):
            nid = by_oa.get(rid)
            if nid and nid != seed_id:
                add_signal(nid, "co_citation", min(1.0, 0.15 * cnt),
                           {"co_cited_by_count": cnt,
                            "co_cited_by": co_sources[rid],
                            "definition": "cited together with the seed by the same paper"})

    # 2) bibliographic coupling: X cites many of the seed's references
    seed_refs = [r for r in (seed.get("extra") or {}).get("referenced_works") or [] if r]
    if seed_refs:
        cands = openalex.citations_of_any(seed_refs[:40], limit=50)
        if audit:
            audit.log("coupling_query", seed_refs=len(seed_refs[:40]), candidates=len(cands))
        for rec in cands:
            shared = set((rec.get("extra") or {}).get("referenced_works") or []) & set(seed_refs)
            if len(shared) < 2:
                continue
            nid = graph.add(rec, depth=1, direction="related",
                            found_via="bibliographic coupling with the seed")
            by_oa = {n.get("openalex_id"): n["node_id"] for n in graph.nodes.values()
                     if n.get("openalex_id")}
            siblings = [by_oa[s] for s in shared if s in by_oa]
            add_signal(nid, "bibliographic_coupling", min(1.0, 0.12 * len(shared)),
                       {"shared_reference_count": len(shared),
                        "shared_reference_openalex_ids": sorted(shared)[:10],
                        "shared_reference_nodes": siblings[:5],
                        "definition": "cites at least two of the seed's references"})

    # 3) OpenAlex related_works (topic-similarity prior, weak)
    if oa:
        rel_ids = openalex.related(oa, limit=15)
        if rel_ids:
            recs = openalex.batch(rel_ids[:15])
            by_oa = {n.get("openalex_id"): n["node_id"] for n in graph.nodes.values()
                     if n.get("openalex_id")}
            for rec in recs:
                nid = graph.add(rec, depth=1, direction="related",
                                found_via="OpenAlex related_works")
                add_signal(nid, "openalex_related", 0.2,
                           {"definition": "OpenAlex related_works neighbour of the seed",
                            "note": "topic-level prior only; not a citation link"})
            if audit:
                audit.log("related_prior", returned=len(recs))

    # 4) shared authors / institutions among the already-collected neighbourhood
    seed_auth = set(C.author_surnames(seed.get("authors")))
    seed_inst = set()
    for a in seed.get("authors") or []:
        for inst in a.get("institutions") or []:
            seed_inst.add(C.norm(inst))
    for node in graph.nodes.values():
        nid = node["node_id"]
        if nid == seed_id:
            continue
        shared = seed_auth & set(C.author_surnames(node.get("authors")))
        if shared and nid in signals:
            add_signal(nid, "author_overlap", 0.1,
                       {"shared_authors": sorted(shared)[:5],
                        "definition": "shares at least one author with the seed"})
        elif shared:
            add_signal(nid, "author_overlap", 0.1,
                       {"shared_authors": sorted(shared)[:5],
                        "definition": "shares at least one author with the seed"})
        insts = set()
        for a in node.get("authors") or []:
            for inst in a.get("institutions") or []:
                insts.add(C.norm(inst))
        if seed_inst and insts & seed_inst and nid in signals:
            add_signal(nid, "institution_overlap", 0.05,
                       {"shared_institutions": sorted(seed_inst & insts)[:3],
                        "definition": "shares an institution with the seed"})

    items = sorted(signals.values(), key=lambda s: -s["score"])[:max_items]
    for item in items:
        node = graph.nodes.get(item["node_id"]) or {}
        item.update({
            "title": node.get("title"), "year": node.get("year"),
            "doi": node.get("doi"), "venue": node.get("venue"),
            "cited_by_count": node.get("cited_by_count"),
            "relation_evidence": [s["evidence"] for s in item["signals"]],
            "why_related": "; ".join(
                f"{s['kind']} (weight {s['weight']:.2f})" for s in item["signals"]),
        })
        # datasets / task linkage: DataCite type or explicit dataset keywords
        kind = C.norm(node.get("type"))
        if kind in ("dataset", "software", "collection"):
            item["resource_type"] = kind
    return {"items": items,
            "signals_used": sorted({s["kind"] for it in items for s in it["signals"]}),
            "co_citation_pool": len(co_counts),
            "note": ("related works do not cite the seed directly; each one is backed by a "
                     "named signal (co-citation, coupling, author/institution, topic prior)")}


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

def shortest_path(graph, seed_id, target_id, max_hops=6):
    """BFS over undirected citation links; each hop keeps its citation direction."""
    if target_id not in graph.nodes or seed_id not in graph.nodes:
        return None
    adj = defaultdict(list)
    for e in graph.edges:
        adj[e["citing"]].append((e["cited"], "backward"))   # seed -> its reference
        adj[e["cited"]].append((e["citing"], "forward"))    # seed -> paper citing it
    prev = {seed_id: None}
    q = deque([(seed_id, 0)])
    while q:
        nid, d = q.popleft()
        if nid == target_id:
            break
        if d >= max_hops:
            continue
        for nxt, direction in adj[nid]:
            if nxt not in prev:
                prev[nxt] = (nid, direction)
                q.append((nxt, d + 1))
    if target_id not in prev:
        return None
    hops = []
    cur = target_id
    while prev[cur] is not None:
        p, direction = prev[cur]
        edge = graph.edge_between(p, cur) or {}
        hops.append({
            "from": p, "to": cur,
            "from_title": C.trunc(graph.nodes[p].get("title"), 160),
            "to_title": C.trunc(graph.nodes[cur].get("title"), 160),
            "citation_direction": ("forward" if direction == "forward" else "backward"),
            "answer": ("the next paper cites the previous one" if direction == "forward"
                       else "the previous paper cites the next one"),
            "relation": edge.get("relation", "citation"),
            "sources": edge.get("sources", []),
            "edge_id": edge.get("edge_id"),
            "reciprocal": bool(edge.get("reciprocal")),
            "note": ("the two works cite each other in the source data; both directions are "
                     "retained and this hop shows one of them" if edge.get("reciprocal") else ""),
            "evidence": {"url": edge.get("url"), "retrieved_at": edge.get("retrieved_at")},
        })
        cur = p
    hops.reverse()
    return {"target": target_id, "hops": hops, "length": len(hops),
            "direct": len(hops) == 1}


# --------------------------------------------------------------------------
# network structure
# --------------------------------------------------------------------------

def _brandes(graph):
    adj = defaultdict(set)
    for nid in graph.nodes:
        adj[nid]
    for e in graph.edges:
        adj[e["citing"]].add(e["cited"])
        adj[e["cited"]].add(e["citing"])
    cb = {v: 0.0 for v in adj}
    for s in adj:
        stack, pred = [], {v: [] for v in adj}
        sigma = dict.fromkeys(adj, 0.0)
        sigma[s] = 1.0
        dist = dict.fromkeys(adj, -1)
        dist[s] = 0
        q = deque([s])
        while q:
            v = q.popleft()
            stack.append(v)
            for w in adj[v]:
                if dist[w] < 0:
                    dist[w] = dist[v] + 1
                    q.append(w)
                if dist[w] == dist[v] + 1:
                    sigma[w] += sigma[v]
                    pred[w].append(v)
        delta = dict.fromkeys(adj, 0.0)
        while stack:
            w = stack.pop()
            for v in pred[w]:
                if sigma[w]:
                    delta[v] += sigma[v] / sigma[w] * (1 + delta[w])
            if w != s:
                cb[w] += delta[w]
    n = len(adj)
    if n > 2:
        scale = 1.0 / ((n - 1) * (n - 2))
        for v in cb:
            cb[v] *= scale
    return cb


def _louvain_communities(graph, exclude=None, resolution=1.0, passes=6):
    """Local-moving modularity optimisation (Louvain phase 1) on the undirected graph.

    Plain label propagation collapses into one giant community whenever the seed's
    neighbourhood has hubs; modularity gain does not.
    """
    adj = defaultdict(dict)
    for nid in graph.nodes:
        adj[nid]
    for e in graph.edges:
        a, b = e["citing"], e["cited"]
        if a == b:
            continue
        adj[a][b] = adj[a].get(b, 0) + 1
        adj[b][a] = adj[b].get(a, 0) + 1
    if exclude is not None:
        adj.pop(exclude, None)
        for nid in list(adj):
            adj[nid].pop(exclude, None)
    m = sum(sum(nb.values()) for nb in adj.values()) / 2.0
    if m <= 0:
        return {nid: [nid] for nid in adj}
    comm = {nid: nid for nid in adj}
    degree = {nid: sum(nb.values()) for nid, nb in adj.items()}
    tot = dict(degree)
    order = sorted(adj)
    for _ in range(passes):
        moved = 0
        for nid in order:
            if not adj[nid]:
                continue
            ci = comm[nid]
            to_comm = Counter()
            for nb, w in adj[nid].items():
                to_comm[comm[nb]] += w
            # remove the node from its current community before scoring moves
            tot[ci] -= degree[nid]
            best, best_gain = ci, to_comm.get(ci, 0) - resolution * tot[ci] * degree[nid] / (2 * m)
            for c, w in to_comm.items():
                gain = w - resolution * tot.get(c, 0) * degree[nid] / (2 * m)
                if gain > best_gain + 1e-9:
                    best, best_gain = c, gain
            tot[best] += degree[nid]
            comm[nid] = best
            if best != ci:
                moved += 1
        if not moved:
            break
    groups = defaultdict(list)
    for nid, c in comm.items():
        groups[c].append(nid)
    return groups


def network_structure(graph, seed_id, audit=None):
    current_year = time.gmtime().tm_year
    seed = graph.nodes[seed_id]
    cb = _brandes(graph)
    groups = _louvain_communities(graph, exclude=seed_id)

    # name clusters by their distinctive title terms
    clusters = []
    for lab, members in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(members) < 2:
            continue
        terms = Counter()
        for nid in members:
            for t in _terms(graph.nodes[nid].get("title"), limit=6):
                terms[t] += 1
        rep = max(members, key=lambda n: (graph.nodes[n].get("relevance") or 0))
        clusters.append({
            "cluster_id": f"K{len(clusters) + 1}",
            "size": len(members),
            "label": ", ".join(t for t, _ in terms.most_common(4)) or "unnamed",
            "representative": {"node_id": rep, "title": graph.nodes[rep].get("title"),
                               "year": graph.nodes[rep].get("year"),
                               "doi": graph.nodes[rep].get("doi")},
            "members": members[:40],
            "member_count_total": len(members),
        })

    foundational, bridges, hotspots = [], [], []
    seed_year = seed.get("year") or current_year
    for nid, node in graph.nodes.items():
        if nid == seed_id:
            continue
        indeg = graph.in_degree(nid)
        cites = node.get("cited_by_count") or 0
        year = node.get("year") or 0
        # "foundational" means older than (or contemporaneous with) the seed and
        # repeatedly cited inside the traced neighbourhood - not merely popular yet
        if year and year > seed_year + 1:
            is_foundational = False
        else:
            is_foundational = indeg >= 2 or (indeg >= 1 and cites >= 500)
        if is_foundational:
            score = indeg * math.log10(2 + cites)
            foundational.append({
                "node_id": nid, "title": C.trunc(node.get("title"), 180),
                "year": node.get("year"), "doi": node.get("doi"),
                "in_graph_in_degree": indeg, "cited_by_count": cites,
                "score": round(score, 3),
                "why": f"{indeg} in-graph citation(s) and {cites} total citations",
            })
    foundational.sort(key=lambda x: -x["score"])
    foundational = foundational[:8]

    cb_sorted = sorted(((v, k) for k, v in cb.items() if k != seed_id and v > 0), reverse=True)
    for val, nid in cb_sorted[:6]:
        node = graph.nodes[nid]
        bridges.append({
            "node_id": nid, "title": C.trunc(node.get("title"), 180),
            "year": node.get("year"), "doi": node.get("doi"),
            "betweenness": round(val, 4),
            "why": "lies on citation paths between otherwise separate parts of the network",
        })

    recent_cutoff = max(seed.get("year") or 0, current_year - 4)
    for nid, node in graph.nodes.items():
        if nid == seed_id or "forward" not in (node.get("direction") or []):
            continue
        year = node.get("year") or 0
        if year < recent_cutoff:
            continue
        age = max(1, current_year - year + 1)
        velocity = (node.get("cited_by_count") or 0) / age
        hotspots.append({
            "node_id": nid, "title": C.trunc(node.get("title"), 180),
            "year": year, "doi": node.get("doi"),
            "cited_by_count": node.get("cited_by_count"),
            "citations_per_year": round(velocity, 2),
            "why": f"published {year}, cites the seed, {velocity:.1f} citations/year",
        })
    hotspots.sort(key=lambda x: -x["citations_per_year"])
    hotspots = hotspots[:6]

    if audit:
        audit.log("network", clusters=len(clusters), foundational=len(foundational),
                  bridges=len(bridges), hotspots=len(hotspots))
    return {
        "clusters": clusters,
        "foundational_works": foundational,
        "bridging_works": bridges,
        "recent_hotspots": hotspots,
        "summary": {
            "nodes": len(graph.nodes), "edges": len(graph.edges),
            "clusters": len(clusters),
            "note": ("cluster labels are the most frequent title terms of the community; they "
                     "describe a lineage, not a peer-reviewed taxonomy"),
        },
        "method": {"betweenness": "Brandes, unweighted undirected simple graph",
                   "clusters": "Louvain phase-1 modularity local moving on the undirected "
                               "citation graph, seed excluded so it does not glue every "
                               "neighbour into one community"},
    }
