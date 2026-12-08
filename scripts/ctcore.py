"""Core utilities for citation tracing: HTTP with cache, normalization, dedupe,
output-contract projection and artifact writing.

Standard library only (Python 3.8+). Every network read is cached on disk so a
re-run is cheap and auditable.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def norm(text) -> str:
    """Lowercase, fold accents/dashes, collapse whitespace."""
    if text is None:
        return ""
    s = str(text)
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("\u2010", "-").replace("\u2011", "-").replace("\u2012", "-")
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def as_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def first(*values, default=None):
    for v in values:
        if v not in (None, "", [], {}):
            return v
    return default


def to_year(value):
    if value in (None, ""):
        return None
    if isinstance(value, int):
        return value if 1000 < value < 2100 else None
    m = re.search(r"(1[5-9]\d{2}|20\d{2}|21\d{2})", str(value))
    return int(m.group(1)) if m else None


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def trunc(text, n=240):
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "\u2026"


# --------------------------------------------------------------------------
# identifiers
# --------------------------------------------------------------------------

_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9<>]+", re.I)
_ARXIV_RE = re.compile(r"(?:arxiv[:\s/]*|abs/)(\d{4}\.\d{4,5})(v\d+)?", re.I)
_PMID_RE = re.compile(r"(?:pmid[:\s]*)(\d{5,9})", re.I)


def norm_doi(value) -> str:
    if not value:
        return ""
    s = str(value).strip()
    s = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", s, flags=re.I)
    s = re.sub(r"^doi:\s*", "", s, flags=re.I)
    m = _DOI_RE.search(s)
    if not m:
        return ""
    return m.group(0).rstrip(".,;:)]}'\"<>").lower()


def norm_arxiv(value) -> str:
    if not value:
        return ""
    s = str(value).strip()
    m = re.search(r"(?:arxiv[:\s/]*|abs/)(\d{4}\.\d{4,5})(v\d+)?", s, re.I)
    if m:
        return m.group(1)
    # a bare identifier is a valid arXiv id too ("2312.00752" / "1706.03762v7")
    m = re.fullmatch(r"(\d{4}\.\d{4,5})(v\d+)?", s)
    return m.group(1) if m else ""


def norm_pmid(value) -> str:
    if not value:
        return ""
    s = str(value).strip()
    m = _PMID_RE.search(s)
    if m:
        return m.group(1)
    return s if s.isdigit() and len(s) <= 9 else ""


def norm_openalex(value) -> str:
    if not value:
        return ""
    m = re.search(r"(W\d{4,})", str(value))
    return m.group(1) if m else ""


_TITLE_STOP = {"a", "an", "the", "of", "on", "in", "for", "and", "to", "with",
               "by", "from", "at", "as", "is", "are", "via", "using", "toward",
               "towards", "into", "under", "between", "its", "their", "this", "that"}


def title_key(title) -> str:
    """Aggressive title key used for block-matching duplicates."""
    s = norm(title)
    s = re.sub(r"^arxiv[:\s]*\d{4}\.\d{4,5}(v\d+)?\s*", "", s)
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", s)
    toks = [t for t in s.split() if t and t not in _TITLE_STOP]
    return " ".join(toks)


def title_tokens(title) -> set:
    return set(title_key(title).split())


def title_similarity(a, b) -> float:
    """0..1 similarity on normalized title tokens (Jaccard + containment)."""
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    jac = inter / len(ta | tb)
    cont = inter / min(len(ta), len(tb))
    return round(0.5 * jac + 0.5 * cont, 4)


def author_surnames(authors) -> list:
    out = []
    for a in authors or []:
        if isinstance(a, dict):
            name = a.get("name") or a.get("author") or ""
        else:
            name = str(a)
        name = name.strip()
        if not name:
            continue
        # "Last, First" or "First Last"
        if "," in name:
            sur = name.split(",")[0]
        else:
            parts = name.split()
            sur = parts[-1] if parts else name
        sur = norm(sur)
        sur = re.sub(r"[^a-z\u4e00-\u9fff\- ]", "", sur).strip()
        if sur:
            out.append(sur)
    return out


def author_overlap(a, b) -> float:
    sa, sb = set(author_surnames(a)), set(author_surnames(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


# --------------------------------------------------------------------------
# HTTP client with disk cache, retries and budgets
# --------------------------------------------------------------------------

class BudgetExceeded(Exception):
    pass


class Http:
    """Cached JSON client.

    cache_ttl=0 means: reuse any cached response for this run (a run-scoped
    corpus). Set cache_ttl>0 to refetch stale entries.
    """

    def __init__(self, cache_dir, user_agent, timeout=20.0, retries=2,
                 deadline=None, max_calls=600, min_interval=0.05, log=None,
                 cache_ttl=0):
        self.cache_dir = cache_dir
        self.ua = user_agent
        self.timeout = timeout
        self.retries = retries
        self.deadline = deadline or (time.time() + 3600)
        self.max_calls = max_calls
        self.min_interval = min_interval
        self.cache_ttl = cache_ttl
        self.log = log or (lambda *a, **k: None)
        self.calls = 0
        self.cache_hits = 0
        self.bytes = 0
        self.errors = []
        self.stats = {}
        self._lock = threading.Lock()
        self._host_next = {}
        self._host_lock = threading.Lock()
        os.makedirs(cache_dir, exist_ok=True)

    # -- stats ------------------------------------------------------------
    def _stat(self, source):
        st = self.stats.setdefault(source, {"calls": 0, "errors": 0,
                                            "cache_hits": 0, "last_error": None})
        return st

    def remaining(self):
        return self.deadline - time.time()

    def record_error(self, source, msg):
        with self._lock:
            st = self._stat(source)
            st["errors"] += 1
            st["last_error"] = msg[:300]
            self.errors.append({"source": source, "error": msg[:300], "at": now_iso()})

    # -- cache ------------------------------------------------------------
    def _cache_path(self, url):
        return os.path.join(self.cache_dir, sha1(url)[:2], sha1(url) + ".json")

    def _read_cache(self, url):
        path = self._cache_path(url)
        if not os.path.exists(path):
            return None
        try:
            if self.cache_ttl and time.time() - os.path.getmtime(path) > self.cache_ttl:
                return None
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            if payload.get("url") != url:
                return None
            payload["_cached"] = True
            return payload
        except Exception:
            return None

    def _write_cache(self, url, payload):
        path = self._cache_path(url)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as exc:  # cache is best effort
            self.log(f"cache write failed: {exc}")

    def _pace(self, host):
        if self.min_interval <= 0:
            return
        with self._host_lock:
            nxt = self._host_next.get(host, 0.0)
            now = time.time()
            wait = max(0.0, nxt - now)
            self._host_next[host] = max(now, nxt) + self.min_interval
        if wait > 0:
            time.sleep(min(wait, 2.0))

    # -- main -------------------------------------------------------------
    def get_json(self, url, source="unknown", allow_404=False):
        cached = self._read_cache(url)
        if cached is not None:
            with self._lock:
                self.cache_hits += 1
                self._stat(source)["cache_hits"] += 1
            return cached.get("data"), cached

        with self._lock:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"http call budget ({self.max_calls}) exhausted")
            self.calls += 1
            self._stat(source)["calls"] += 1
        if self.remaining() < 2.0:
            raise BudgetExceeded("time budget exhausted")

        host = urllib.parse.urlsplit(url).netloc
        last = None
        for attempt in range(self.retries + 1):
            self._pace(host)
            timeout = max(3.0, min(self.timeout, self.remaining() - 1.0))
            req = urllib.request.Request(url, headers={
                "User-Agent": self.ua,
                "Accept": "application/json",
            })
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    self.bytes += len(raw)
                    data = json.loads(raw.decode("utf-8", "replace"))
                payload = {"url": url, "retrieved_at": now_iso(),
                           "status": 200, "source": source, "data": data}
                self._write_cache(url, payload)
                return data, payload
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                last = f"HTTP {exc.code} {url} {body}"
                if exc.code == 404:
                    if allow_404:
                        payload = {"url": url, "retrieved_at": now_iso(),
                                   "status": 404, "source": source, "data": None}
                        self._write_cache(url, payload)
                        return None, payload
                    self.record_error(source, last)
                    return None, {"url": url, "retrieved_at": now_iso(),
                                  "status": 404, "source": source, "data": None}
                if exc.code in (400, 401, 403, 422):
                    self.record_error(source, last)
                    return None, {"url": url, "retrieved_at": now_iso(),
                                  "status": exc.code, "source": source, "data": None}
                if exc.code == 429 or 500 <= exc.code < 600:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    try:
                        wait = min(8.0, float(retry_after))
                    except Exception:
                        wait = 0.6 * (2 ** attempt)
                    time.sleep(wait)
                    continue
                self.record_error(source, last)
                return None, {"url": url, "retrieved_at": now_iso(),
                              "status": exc.code, "source": source, "data": None}
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc} {url}"
                if attempt < self.retries:
                    time.sleep(0.5 * (2 ** attempt))
                    continue
        self.record_error(source, last or "unknown error")
        return None, {"url": url, "retrieved_at": now_iso(), "status": 0,
                      "source": source, "data": None}

    def get_text(self, url, source="unknown"):
        """Fetch text (used for PDFs / non-JSON endpoints). Cached as text."""
        path = self._cache_path(url) + ".txt"
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read(), {"url": url, "status": 200, "retrieved_at": now_iso(),
                                   "source": source, "cached": True}
        with self._lock:
            if self.calls >= self.max_calls:
                raise BudgetExceeded(f"http call budget ({self.max_calls}) exhausted")
            self.calls += 1
            self._stat(source)["calls"] += 1
        host = urllib.parse.urlsplit(url).netloc
        self._pace(host)
        req = urllib.request.Request(url, headers={"User-Agent": self.ua})
        try:
            with urllib.request.urlopen(req, timeout=max(3.0, min(self.timeout, self.remaining() - 1))) as resp:
                raw = resp.read()
            self.bytes += len(raw)
            text = raw.decode("utf-8", "replace")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            return text, {"url": url, "status": 200, "retrieved_at": now_iso(), "source": source}
        except Exception as exc:
            self.record_error(source, f"{type(exc).__name__}: {exc} {url}")
            return "", {"url": url, "status": 0, "retrieved_at": now_iso(), "source": source}

    def summary(self):
        return {
            "requests": self.calls,
            "cache_hits": self.cache_hits,
            "bytes_downloaded": self.bytes,
            "errors": len(self.errors),
            "sources": {k: dict(v) for k, v in sorted(self.stats.items())},
        }


# --------------------------------------------------------------------------
# record normalization / identity
# --------------------------------------------------------------------------

RECORD_FIELDS = ("title", "year", "type", "venue", "doi", "pmid", "pmcid",
                 "arxiv_id", "openalex_id", "abstract", "authors",
                 "cited_by_count", "reference_count", "is_retracted",
                 "topics", "keywords", "publisher", "url")


def blank_record():
    return {
        "title": "", "year": None, "type": "", "venue": "", "doi": "",
        "pmid": "", "pmcid": "", "arxiv_id": "", "openalex_id": "",
        "abstract": "", "authors": [], "cited_by_count": None,
        "reference_count": None, "is_retracted": None, "topics": [],
        "keywords": [], "publisher": "", "url": "",
        "sources": [], "extra": {},
    }


def record_quality(rec) -> float:
    """How complete a record is; used when merging duplicates."""
    score = 0.0
    for field, weight in (("title", 3), ("doi", 3), ("year", 2), ("venue", 1),
                          ("authors", 2), ("abstract", 1), ("openalex_id", 1),
                          ("pmid", 1), ("arxiv_id", 1), ("cited_by_count", 1)):
        val = rec.get(field)
        if val not in (None, "", [], 0):
            score += weight
    return score


def identity_keys(rec) -> list:
    """Keys that mean 'same work' (merge candidates)."""
    keys = []
    doi = norm_doi(rec.get("doi"))
    if doi:
        keys.append("doi:" + doi)
    oa = norm_openalex(rec.get("openalex_id"))
    if oa:
        keys.append("openalex:" + oa)
    arx = norm_arxiv(rec.get("arxiv_id"))
    if arx:
        keys.append("arxiv:" + arx)
    pmid = norm_pmid(rec.get("pmid"))
    if pmid:
        keys.append("pmid:" + pmid)
    return keys


def merge_records(base, other):
    """Field-wise merge, preferring non-empty values from `other` for weak fields."""
    if base is other:
        return dict(base)
    out = dict(base)
    out_sources = list(base.get("sources") or [])
    for field in RECORD_FIELDS:
        a, b = base.get(field), other.get(field)
        if field in ("title",):
            out[field] = a if len(str(a or "")) >= len(str(b or "")) else b
        elif field in ("year", "cited_by_count", "reference_count", "is_retracted"):
            out[field] = first(a, b)
        elif field in ("authors", "topics", "keywords"):
            if len(b or []) > len(a or []):
                out[field] = b
            else:
                out[field] = a
        elif field == "abstract":
            out[field] = a if len(str(a or "")) >= len(str(b or "")) else b
        else:
            out[field] = first(a, b)
    for src in other.get("sources") or []:
        if src not in out_sources:
            out_sources.append(src)
    out["sources"] = out_sources
    extra = dict(base.get("extra") or {})
    for k, v in (other.get("extra") or {}).items():
        # never append a value onto itself: that is how a cyclic reference gets built
        if k not in extra or extra.get(k) in (None, "", [], {}):
            extra[k] = v
    out["extra"] = extra
    return out


# --------------------------------------------------------------------------
# output contract
# --------------------------------------------------------------------------

CONTRACT_KEYS = ("output_contract", "outputcontract", "contract", "output_schema",
                 "required_fields", "output_fields", "result_contract",
                 "expected_output", "expected_outputs", "交付字段", "输出字段")

_ALIASES = {
    "case_id": ["case_id", "caseid", "id", "input_id", "案例编号", "案例id", "输入标识"],
    "seed": ["seed", "seed_paper", "seed_paper_id", "source_paper", "query_paper",
             "start_paper", "种子", "种子论文", "起始论文"],
    "candidates": ["candidates", "papers", "results", "documents", "records", "items",
                   "literature", "ranked_results", "retrieved", "citation_candidates",
                   "候选文献", "候选集", "文献集", "论文列表", "结果集", "文献"],
    "edges": ["edges", "citation_edges", "citation_graph", "links", "citations",
              "references", "引用边", "引文边", "引用关系", "引文网络"],
    "nodes": ["nodes", "works", "graph_nodes", "all_works", "node_table", "节点",
              "文献节点"],
    "related": ["related", "related_works", "related_papers", "similar", "parallel_works",
                "related_literature", "关联文献", "相关文献", "平行工作"],
    "key_prior_works": ["key_prior_works", "method_sources", "data_sources",
                        "provenance_works", "key_references", "方法出处", "数据出处",
                        "关键参考文献"],
    "network": ["network", "network_structure", "graph_structure", "structure", "clusters",
                "communities", "citation_network", "网络", "网络结构", "聚类", "群落"],
    "paths": ["paths", "path", "citation_paths", "chains", "path_explanations", "routes",
              "路径", "引用路径", "引用链", "链路"],
    "identity_merges": ["identity_merges", "merges", "dedupe", "deduplication",
                        "dedup", "duplicates", "entity_merges", "identity_resolution",
                        "去重", "合并", "身份合并", "实体对齐"],
    "evidence": ["evidence", "evidence_log", "provenance", "source_trace", "sources",
                 "justification", "rationale", "证据", "证据记录", "来源", "溯源",
                 "依据"],
    "queries": ["queries", "query_log", "query_plan", "search_steps", "operations",
                "trace_log", "查询", "查询记录", "检索步骤", "操作记录"],
    "coverage": ["coverage", "gaps", "missing", "omissions", "completeness", "scope",
                 "覆盖", "覆盖度", "遗漏", "缺口", "范围"],
    "metrics": ["metrics", "scores", "statistics", "stats", "summary_metrics", "指标",
                "统计"],
    "uncertainty": ["uncertainty", "uncertainties", "limitations", "caveats", "risks",
                    "不确定", "不确定性", "局限", "风险"],
    "status": ["status", "run_status", "state", "execution_status", "状态", "状态说明",
               "运行状态"],
    "notes": ["notes", "comments", "remarks", "explanation", "method_notes",
              "change_log", "说明", "备注", "方法", "变更记录"],
}

_KEYWORD_HINTS = [
    (("path", "chain", "route", "链", "路径"), "paths"),
    (("merge", "dedup", "duplicate", "identity", "align", "去重", "合并", "对齐"), "identity_merges"),
    (("related", "parallel", "similar", "co-citation", "coupling", "关联", "相关"), "related"),
    (("network", "cluster", "communit", "bridge", "网络", "聚类", "桥"), "network"),
    (("edge", "link", "引用边", "引文边"), "edges"),
    (("seed", "种子"), "seed"),
    (("uncertain", "limitation", "caveat", "risk", "不确定", "局限"), "uncertainty"),
    (("coverage", "gap", "omission", "missing", "complete", "覆盖", "遗漏"), "coverage"),
    (("metric", "score", "statistic", "指标"), "metrics"),
    (("evidenc", "source", "provenance", "trace", "justif", "证据", "来源"), "evidence"),
    (("quer", "step", "operation", "查询", "步骤"), "queries"),
    (("status", "state", "状态"), "status"),
    (("note", "change", "说明", "变更"), "notes"),
    (("paper", "candidate", "result", "document", "literature", "文献", "结果"), "candidates"),
    (("case", "案例"), "case_id"),
]


def _contract_spec(case):
    if not isinstance(case, dict):
        return None
    for k, v in case.items():
        if norm(k).replace(" ", "_") in CONTRACT_KEYS:
            return v
    # some cases nest it one level down
    for key in ("task", "input", "spec", "requirements"):
        nested = case.get(key)
        if isinstance(nested, dict):
            found = _contract_spec(nested)
            if found is not None:
                return found
    return None


def extract_contract(case):
    """Return (field_names, raw_spec)."""
    spec = _contract_spec(case)
    if spec is None:
        return [], None
    names = []
    if isinstance(spec, dict):
        if isinstance(spec.get("properties"), dict):
            names = list(spec["properties"].keys())
        elif isinstance(spec.get("fields"), (list, dict)):
            f = spec["fields"]
            names = list(f.keys()) if isinstance(f, dict) else [
                (x.get("name") or x.get("field") or x.get("key") if isinstance(x, dict) else str(x))
                for x in f]
        elif isinstance(spec.get("required"), list):
            names = [str(x) for x in spec["required"]]
        else:
            names = [k for k in spec.keys() if not str(k).startswith("$")]
    elif isinstance(spec, list):
        names = [(x.get("name") or x.get("field") or x.get("key") if isinstance(x, dict) else str(x))
                 for x in spec]
    elif isinstance(spec, str):
        names = [x.strip() for x in re.split(r"[,;/\n]", spec) if x.strip()]
    return [n for n in names if n], spec


def _alias_for(field):
    f = norm(field).replace(" ", "_").replace("-", "_")
    for canon, aliases in _ALIASES.items():
        if f == canon or f in aliases:
            return canon
    for canon, aliases in _ALIASES.items():
        for a in aliases:
            if a in f or f in a:
                return canon
    for keys, canon in _KEYWORD_HINTS:
        if any(k in f for k in keys):
            return canon
    return None


def apply_contract(canonical, fields, spec):
    if not fields:
        return canonical, {"declared_fields": [], "mapped": {}, "unmapped": [],
                           "coverage": 1.0, "note": "case declared no output_contract"}
    out = {}
    mapping, missing = {}, []
    for f in fields:
        canon = _alias_for(f)
        if canon and canon in canonical:
            val = canonical[canon]
            if canon == "status" and isinstance(val, dict) and "state" in norm(f):
                val = val.get("state")
            out[f] = val
            mapping[f] = canon
        else:
            out[f] = {"status": "unavailable",
                      "reason": ("the case's output_contract names a field this pipeline does "
                                 "not produce; see _canonical_result for the full payload")}
            missing.append(f)
    out.setdefault("case_id", canonical.get("case_id", ""))
    out["_canonical_result"] = canonical
    out["_contract_coverage"] = {"declared_fields": fields, "mapped": mapping,
                                 "unmapped": missing,
                                 "coverage": round(len(mapping) / max(1, len(fields)), 3)}
    return out, out["_contract_coverage"]


# --------------------------------------------------------------------------
# artifact writers
# --------------------------------------------------------------------------

def write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def write_csv(path, rows, fieldnames):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for row in rows:
            w.writerow(row)


class Audit:
    """Append-only JSONL audit log: every query, decision, merge and stop rule."""

    def __init__(self, path=None, enabled=True):
        self.path = path
        self.enabled = enabled
        self.entries = []
        self._lock = threading.Lock()
        if path and enabled:
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
            open(path, "w", encoding="utf-8").close()

    def log(self, kind, **kw):
        entry = {"at": now_iso(), "kind": kind}
        entry.update(kw)
        with self._lock:
            self.entries.append(entry)
            if self.path and self.enabled:
                try:
                    with open(self.path, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                except Exception:
                    pass
        return entry
