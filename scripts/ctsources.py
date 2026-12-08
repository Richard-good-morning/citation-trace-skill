"""Source adapters for citation tracing.

Live sources : OpenAlex, Crossref, Europe PMC, arXiv, DataCite, Semantic Scholar (optional key)
Local source : the case's own material files (JSON / JSONL / BibTeX / RIS / CSV / text / PDF)

Each adapter returns normalized records (see ctcore.blank_record) plus, when the
source exposes them, citation edges as (citing_key, cited_key) pairs of identity
keys. Nothing here fabricates a record: a field that the source did not return
stays empty and is reported as missing downstream.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zlib

import ctcore as C

OA = "https://api.openalex.org"
CR = "https://api.crossref.org"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
ARXIV = "http://export.arxiv.org/api/query"
DATACITE = "https://api.datacite.org"

SELECT_BASIC = ("id,doi,title,publication_year,publication_date,type,"
                "primary_location,authorships,cited_by_count,referenced_works_count,"
                "referenced_works,is_retracted,ids,topics,keywords,"
                "abstract_inverted_index")
SELECT_LEAN = ("id,doi,title,publication_year,type,primary_location,authorships,"
               "cited_by_count,referenced_works_count,is_retracted,ids")
SELECT_BATCH = SELECT_LEAN + ",referenced_works"


def _oa_abstract(inv_index):
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    positions = []
    for word, idxs in inv_index.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return " ".join(w for _, w in positions)[:4000]


def _oa_id(value):
    return C.norm_openalex(value)


def _clean_doi_in_text(text):
    return C.norm_doi(text) if text else ""


class OpenAlex:
    name = "openalex"

    def __init__(self, http, mailto="research@example.org", log=None, api_key=""):
        self.http = http
        self.mailto = mailto
        self.api_key = api_key or os.environ.get("OPENALEX_API_KEY", "") or ""
        self.log = log or (lambda *a: None)
        self.failures = 0

    # -- helpers ---------------------------------------------------------
    def _get(self, path, source="openalex"):
        sep = "&" if "?" in path else "?"
        url = f"{OA}{path}{sep}mailto={self.mailto}"
        if self.api_key:
            url += f"&api_key={self.api_key}"
        data, meta = self.http.get_json(url, source=source, allow_404=True)
        return data, meta

    def parse_work(self, w, with_abstract=False):
        rec = C.blank_record()
        if not isinstance(w, dict):
            return rec
        rec["openalex_id"] = _oa_id(w.get("id"))
        rec["title"] = (w.get("title") or w.get("display_name") or "").strip()
        rec["year"] = C.to_year(w.get("publication_year") or w.get("publication_date"))
        rec["type"] = w.get("type") or ""
        ids = w.get("ids") or {}
        rec["doi"] = C.norm_doi(w.get("doi") or ids.get("doi"))
        rec["pmid"] = C.norm_pmid(ids.get("pmid"))
        rec["pmcid"] = str(ids.get("pmcid") or "").replace("https://www.ncbi.nlm.nih.gov/pmc/articles/", "")
        loc = w.get("primary_location") or {}
        src = (loc.get("source") or {}) if isinstance(loc, dict) else {}
        rec["venue"] = (src.get("display_name") or loc.get("raw_source_name") or "").strip()
        rec["publisher"] = (src.get("host_organization_name") or w.get("publisher") or "").strip()
        rec["url"] = (loc.get("landing_page_url") or w.get("doi") or
                      (f"https://openalex.org/{rec['openalex_id']}" if rec["openalex_id"] else ""))
        rec["cited_by_count"] = w.get("cited_by_count")
        rec["reference_count"] = w.get("referenced_works_count")
        rec["is_retracted"] = bool(w.get("is_retracted")) if "is_retracted" in w else None
        authors = []
        for a in w.get("authorships") or []:
            au = a.get("author") or {}
            insts = [i.get("display_name") for i in (a.get("institutions") or []) if i.get("display_name")]
            authors.append({"name": au.get("display_name") or au.get("orcid") or "",
                            "orcid": au.get("orcid") or "",
                            "position": a.get("author_position") or "",
                            "institutions": insts})
        rec["authors"] = [a for a in authors if a["name"]]
        rec["topics"] = [t.get("display_name") for t in (w.get("topics") or [])
                         if isinstance(t, dict) and t.get("display_name")]
        rec["keywords"] = [k.get("display_name") for k in (w.get("keywords") or [])
                           if isinstance(k, dict) and k.get("display_name")]
        if with_abstract:
            rec["abstract"] = _oa_abstract(w.get("abstract_inverted_index"))
        refs = [_oa_id(r) for r in (w.get("referenced_works") or [])]
        rec["extra"]["referenced_works"] = [r for r in refs if r]
        rec["sources"] = [{
            "source": "openalex", "source_id": rec["openalex_id"],
            "url": f"https://api.openalex.org/works/{rec['openalex_id']}" if rec["openalex_id"] else "",
            "retrieved_at": C.now_iso(), "record_type": "work",
        }]
        return rec

    # -- entry points ----------------------------------------------------
    def work(self, identifier, with_abstract=False):
        """identifier may be a DOI, an OpenAlex id, a PMID or 'pmid:123'."""
        ident = str(identifier or "").strip()
        if not ident:
            return None, None
        oa = C.norm_openalex(ident)
        if oa:
            path = f"/works/{oa}?select={SELECT_BASIC}"
        elif C.norm_doi(ident):
            path = f"/works/doi:{C.norm_doi(ident)}?select={SELECT_BASIC}"
        elif C.norm_pmid(ident):
            path = f"/works/pmid:{C.norm_pmid(ident)}?select={SELECT_BASIC}"
        elif C.norm_arxiv(ident):
            # arXiv-only seeds: OpenAlex indexes most preprints under the DataCite arXiv DOI
            arx = C.norm_arxiv(ident)
            data, meta = self._get(f"/works/doi:10.48550/arxiv.{arx}?select={SELECT_BASIC}")
            if isinstance(data, dict) and data.get("id"):
                return self.parse_work(data, with_abstract=with_abstract), meta
            return self.search(arx)
        elif ident.startswith("W") and ident[1:].isdigit():
            path = f"/works/{ident}?select={SELECT_BASIC}"
        elif re.search(r"[A-Za-z]{3,}", ident):
            return self.search(ident)
        else:
            return None, None
        data, meta = self._get(path)
        if not isinstance(data, dict) or "id" not in data:
            return None, meta
        return self.parse_work(data, with_abstract=with_abstract), meta

    def search(self, title_or_query, per_page=1):
        q = re.sub(r"\s+", " ", str(title_or_query or "")).strip()
        if not q:
            return None, None
        path = (f"/works?search={urllib_quote(q)}&per-page={int(per_page)}"
                f"&select={SELECT_BASIC}")
        data, meta = self._get(path)
        results = (data or {}).get("results") or []
        if not results:
            return None, meta
        return self.parse_work(results[0]), meta

    def citations_of_any(self, ref_ids, limit=50, sort="cited_by_count:desc"):
        """Works citing ANY of `ref_ids` (used for bibliographic coupling)."""
        ids = [i for i in dict.fromkeys(_oa_id(x) for x in ref_ids) if i]
        if not ids:
            return []
        out = []
        for start in range(0, len(ids), 40):
            group = ids[start:start + 40]
            path = (f"/works?filter=cites:{'|'.join(group)}&sort={sort}"
                    f"&per-page={min(50, int(limit))}&select={SELECT_BATCH}")
            data, meta = self._get(path)
            out.extend(self.parse_work(w) for w in (data or {}).get("results") or [])
        return out

    def batch(self, oa_ids, select=SELECT_BATCH, chunk=50):
        """Fetch many works by OpenAlex id. Returns list of records."""
        out = []
        ids = [i for i in dict.fromkeys(_oa_id(x) for x in oa_ids) if i]
        for start in range(0, len(ids), chunk):
            group = ids[start:start + chunk]
            path = (f"/works?filter=ids.openalex:{'|'.join(group)}"
                    f"&per-page={len(group)}&select={select}")
            data, meta = self._get(path)
            for w in (data or {}).get("results") or []:
                out.append(self.parse_work(w))
        return out

    def citations(self, oa_id, limit=50, sort="cited_by_count:desc"):
        """Works that cite `oa_id` (forward direction)."""
        oa = _oa_id(oa_id)
        if not oa:
            return []
        path = (f"/works?filter=cites:{oa}&sort={sort}&per-page={min(50, int(limit))}"
                f"&select={SELECT_LEAN}")
        data, meta = self._get(path)
        return [self.parse_work(w) for w in (data or {}).get("results") or []]

    def citing_subset(self, target_oa_id, candidate_oa_ids, chunk=40):
        """Which of `candidate_oa_ids` cite `target_oa_id`? (intersection query)"""
        target = _oa_id(target_oa_id)
        cands = [i for i in dict.fromkeys(_oa_id(x) for x in candidate_oa_ids) if i]
        hits = []
        for start in range(0, len(cands), chunk):
            group = cands[start:start + chunk]
            path = (f"/works?filter=cites:{target},ids.openalex:{'|'.join(group)}"
                    f"&per-page={len(group)}&select={SELECT_LEAN}")
            data, meta = self._get(path)
            hits.extend(self.parse_work(w) for w in (data or {}).get("results") or [])
        return hits

    def reference_ids(self, rec, limit=200):
        refs = (rec.get("extra") or {}).get("referenced_works")
        if refs:
            return refs[:limit]
        oa = _oa_id(rec.get("openalex_id"))
        if not oa:
            return []
        path = f"/works/{oa}?select=referenced_works,referenced_works_count"
        data, meta = self._get(path)
        refs = [_oa_id(r) for r in (data or {}).get("referenced_works") or []]
        rec.setdefault("extra", {})["referenced_works"] = refs
        return refs[:limit]

    def related(self, oa_id, limit=20):
        oa = _oa_id(oa_id)
        if not oa:
            return []
        data, meta = self._get(f"/works/{oa}?select=related_works")
        ids = [_oa_id(x) for x in (data or {}).get("related_works") or []]
        return ids[:limit]


def urllib_quote(text):
    import urllib.parse
    return urllib.parse.quote(text, safe="")


class Crossref:
    name = "crossref"

    def __init__(self, http, mailto="research@example.org"):
        self.http = http
        self.mailto = mailto

    def _get(self, path):
        sep = "&" if "?" in path else "?"
        url = f"{CR}{path}{sep}mailto={self.mailto}"
        return self.http.get_json(url, source="crossref", allow_404=True)

    def parse(self, msg):
        rec = C.blank_record()
        if not isinstance(msg, dict):
            return rec, []
        titles = msg.get("title") or []
        rec["title"] = (titles[0] if titles else "").strip()
        rec["doi"] = C.norm_doi(msg.get("DOI"))
        issued = ((msg.get("issued") or {}).get("date-parts") or [[None]])[0]
        rec["year"] = C.to_year(issued[0] if issued else None)
        rec["type"] = msg.get("type") or ""
        containers = msg.get("container-title") or []
        rec["venue"] = (containers[0] if containers else "").strip()
        rec["publisher"] = (msg.get("publisher") or "").strip()
        rec["cited_by_count"] = msg.get("is-referenced-by-count")
        rec["reference_count"] = msg.get("references-count")
        rec["url"] = msg.get("URL") or (f"https://doi.org/{rec['doi']}" if rec["doi"] else "")
        authors = []
        for a in msg.get("author") or []:
            name = " ".join(x for x in [a.get("given"), a.get("family")] if x) or a.get("name") or ""
            authors.append({"name": name.strip(), "orcid": a.get("ORCID") or "",
                            "position": "", "institutions": [
                                i.get("name") for i in (a.get("affiliation") or []) if i.get("name")]})
        rec["authors"] = [a for a in authors if a["name"]]
        rec["abstract"] = re.sub(r"<[^>]+>", " ", msg.get("abstract") or "").strip()[:4000]
        rec["sources"] = [{"source": "crossref", "source_id": rec["doi"],
                           "url": f"https://api.crossref.org/works/{rec['doi']}",
                           "retrieved_at": C.now_iso(), "record_type": "work"}]
        refs, edges = [], []
        for r in msg.get("reference") or []:
            doi = C.norm_doi(r.get("DOI"))
            entry = {
                "doi": doi,
                "unstructured": (r.get("unstructured") or "").strip()[:400],
                "article_title": (r.get("article-title") or "").strip(),
                "journal_title": (r.get("journal-title") or "").strip(),
                "year": C.to_year(r.get("year")),
                "key": r.get("key") or "",
                "author": r.get("author") or "",
            }
            refs.append(entry)
            if doi:
                edges.append({"citing": f"doi:{rec['doi']}" if rec["doi"] else "",
                              "cited": f"doi:{doi}", "relation": "reference",
                              "source": "crossref"})
        rec["extra"]["references"] = refs
        rec["extra"]["relations"] = msg.get("relation") or {}
        rec["extra"]["update_to"] = msg.get("update-to") or []
        if msg.get("is_retracted") or (msg.get("update-to") or []) or \
                "retraction" in json.dumps((msg.get("relation") or {}), ensure_ascii=False).lower():
            rec["is_retracted"] = bool(msg.get("is_retracted")) or _has_retraction(msg)
        return rec, edges

    def work(self, doi):
        doi = C.norm_doi(doi)
        if not doi:
            return None, None, []
        data, meta = self._get(f"/works/{urllib_quote(doi)}")
        if not isinstance(data, dict) or "message" not in data:
            return None, meta, []
        rec, edges = self.parse(data["message"])
        return rec, meta, edges

    def search(self, title):
        q = re.sub(r"\s+", " ", str(title or "")).strip()
        if not q:
            return None, None
        data, meta = self._get(f"/works?query.bibliographic={urllib_quote(q)}&rows=3")
        items = ((data or {}).get("message") or {}).get("items") or []
        if not items:
            return None, meta
        rec, _ = self.parse(items[0])
        return rec, meta

    def resolve_dois(self, dois, chunk=10):
        out = {}
        for doi in dict.fromkeys(C.norm_doi(d) for d in dois):
            if not doi:
                continue
            rec, meta, _ = self.work(doi)
            if rec and rec.get("title"):
                out[doi] = rec
        return out


def _has_retraction(msg):
    rel = msg.get("relation") or {}
    for key in ("is-retracted-by", "retraction", "has-retraction"):
        if rel.get(key):
            return True
    for upd in msg.get("update-to") or []:
        if (upd.get("type") or "").lower() in ("retraction", "removal"):
            return True
    return False


class EuropePMC:
    name = "europepmc"

    def __init__(self, http):
        self.http = http

    def _get(self, path):
        return self.http.get_json(f"{EPMC}{path}", source="europepmc", allow_404=True)

    def parse(self, r):
        rec = C.blank_record()
        if not isinstance(r, dict):
            return rec
        rec["title"] = re.sub(r"<[^>]+>", "", r.get("title") or "").strip()
        rec["year"] = C.to_year(r.get("pubYear"))
        rec["doi"] = C.norm_doi(r.get("doi"))
        rec["pmid"] = C.norm_pmid(r.get("pmid"))
        rec["pmcid"] = r.get("pmcid") or ""
        rec["type"] = (r.get("pubType") or "").lower()
        rec["venue"] = (r.get("journalTitle") or r.get("bookOrReportDetails", {}).get("publisher") or "").strip()
        rec["cited_by_count"] = r.get("citedByCount")
        rec["abstract"] = re.sub(r"<[^>]+>", " ", r.get("abstractText") or "").strip()[:4000]
        authors = []
        for part in (r.get("authorList") or {}).get("author") or []:
            nm = part.get("fullName") or " ".join(
                x for x in [part.get("firstName"), part.get("lastName")] if x)
            if nm:
                authors.append({"name": nm.strip(), "position": "",
                                "institutions": [part.get("affiliation")] if part.get("affiliation") else []})
        if not authors and r.get("authorString"):
            authors = [{"name": x.strip(), "position": "", "institutions": []}
                       for x in r["authorString"].split(",") if x.strip()]
        rec["authors"] = authors
        rec["url"] = (f"https://europepmc.org/article/{r.get('source', 'MED')}/{r.get('id')}"
                      if r.get("id") else "")
        rec["sources"] = [{"source": "europepmc", "source_id": str(r.get("id") or ""),
                           "url": rec["url"], "retrieved_at": C.now_iso(),
                           "record_type": "work"}]
        rec["extra"]["keywords"] = (r.get("keywordList") or {}).get("keyword") or []
        rec["keywords"] = rec["extra"]["keywords"]
        return rec

    def search(self, query, page_size=3, result_type="core"):
        q = urllib_quote(query)
        data, meta = self._get(f"/search?query={q}&format=json&pageSize={page_size}"
                               f"&resultType={result_type}")
        results = ((data or {}).get("resultList") or {}).get("result") or []
        return [self.parse(r) for r in results], meta

    def by_doi(self, doi):
        doi = C.norm_doi(doi)
        if not doi:
            return []
        return self.search(f'DOI:"{doi}"', page_size=2)[0]

    def by_pmid(self, pmid):
        pmid = C.norm_pmid(pmid)
        if not pmid:
            return []
        return self.search(f"EXT_ID:{pmid} AND SRC:MED", page_size=1)[0]

    def references(self, pmid):
        pmid = C.norm_pmid(pmid)
        if not pmid:
            return []
        data, meta = self._get(f"/MED/{pmid}/references?format=json&pageSize=100")
        refs = ((data or {}).get("referenceList") or {}).get("reference") or []
        return [self.parse(r) for r in refs]

    def citations(self, pmid, limit=100):
        pmid = C.norm_pmid(pmid)
        if not pmid:
            return []
        data, meta = self._get(f"/MED/{pmid}/citations?format=json&pageSize={min(1000, limit)}")
        items = ((data or {}).get("citationList") or {}).get("citation") or []
        return [self.parse(r) for r in items]


class ArXiv:
    name = "arxiv"

    def __init__(self, http):
        self.http = http

    def _get(self, query_string):
        url = f"{ARXIV}?{query_string}"
        text, meta = self.http.get_text(url, source="arxiv")
        return text, meta

    def parse_entry(self, entry):
        ns = {"a": "http://www.w3.org/2005/Atom"}
        rec = C.blank_record()
        rec["title"] = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
        rec["abstract"] = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()
        published = entry.findtext("a:published", "", ns) or ""
        rec["year"] = C.to_year(published)
        rec["type"] = "preprint"
        rec["venue"] = "arXiv"
        rec["arxiv_id"] = C.norm_arxiv(entry.findtext("a:id", "", ns))
        rec["url"] = entry.findtext("a:id", "", ns)
        authors = []
        for a in entry.findall("a:author", ns):
            nm = (a.findtext("a:name", "", ns) or "").strip()
            if nm:
                authors.append({"name": nm, "position": "", "institutions": []})
        rec["authors"] = authors
        if rec["arxiv_id"]:
            rec["doi"] = f"10.48550/arxiv.{rec['arxiv_id']}"
        rec["sources"] = [{"source": "arxiv", "source_id": rec["arxiv_id"], "url": rec["url"],
                           "retrieved_at": C.now_iso(), "record_type": "preprint"}]
        return rec

    def by_id(self, arxiv_id):
        arx = C.norm_arxiv(arxiv_id)
        if not arx:
            return None, None
        text, meta = self._get(f"id_list={arx}&max_results=1")
        if not text:
            return None, meta
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return None, meta
        entries = root.findall("{http://www.w3.org/2005/Atom}entry")
        if not entries:
            return None, meta
        return self.parse_entry(entries[0]), meta

    def search(self, title, max_results=3):
        q = re.sub(r"\s+", " ", str(title or "")).strip()
        if not q:
            return [], None
        text, meta = self._get(f"search_query=ti:%22{urllib_quote(q)}%22&max_results={max_results}")
        if not text:
            return [], meta
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return [], meta
        return [self.parse_entry(e) for e in root.findall("{http://www.w3.org/2005/Atom}entry")], meta


class DataCite:
    name = "datacite"

    def __init__(self, http):
        self.http = http

    def parse(self, attrs):
        rec = C.blank_record()
        if not isinstance(attrs, dict):
            return rec
        rec["doi"] = C.norm_doi(attrs.get("doi"))
        titles = attrs.get("titles") or []
        rec["title"] = (titles[0].get("title") if titles else "").strip()
        rec["year"] = C.to_year(attrs.get("publicationYear"))
        rec["type"] = (attrs.get("types") or {}).get("resourceTypeGeneral", "").lower()
        rec["publisher"] = attrs.get("publisher") or ""
        rec["url"] = attrs.get("url") or (f"https://doi.org/{rec['doi']}" if rec["doi"] else "")
        authors = []
        for c in attrs.get("creators") or []:
            nm = c.get("name") or " ".join(x for x in [c.get("givenName"), c.get("familyName")] if x)
            if nm:
                authors.append({"name": nm, "position": "", "institutions": []})
        rec["authors"] = authors
        rec["sources"] = [{"source": "datacite", "source_id": rec["doi"],
                           "url": f"https://api.datacite.org/dois/{rec['doi']}",
                           "retrieved_at": C.now_iso(), "record_type": "dataset"}]
        rec["extra"]["related_identifiers"] = attrs.get("relatedIdentifiers") or []
        return rec

    def by_doi(self, doi):
        doi = C.norm_doi(doi)
        if not doi:
            return None, None
        data, meta = self.http.get_json(f"{DATACITE}/dois/{urllib_quote(doi)}",
                                        source="datacite", allow_404=True)
        if not isinstance(data, dict):
            return None, meta
        return self.parse(((data.get("data") or {}).get("attributes") or {})), meta


# --------------------------------------------------------------------------
# local material
# --------------------------------------------------------------------------

_REF_LINE = re.compile(r"^\s*(\[\d+\]|\d+\.)\s+\S")
_BIB_FIELD = re.compile(r"(\w+)\s*=\s*[{\"](.+?)[}\"]\s*,?\s*$", re.S)


def _is_work_like(obj):
    if not isinstance(obj, dict):
        return False
    has_title = any(obj.get(k) for k in ("title", "display_name", "article-title", "paper_title", "标题"))
    has_id = any(obj.get(k) for k in ("doi", "DOI", "pmid", "openalex_id", "id", "arxiv_id", "url"))
    return has_title and (has_id or len(obj) > 5)


def _pick(obj, *names, default=""):
    for n in names:
        if isinstance(obj, dict) and obj.get(n) not in (None, "", []):
            return obj[n]
    return default


def _as_text(value, default=""):
    """Crossref/DataCite fields are sometimes lists or nested dicts; flatten to text."""
    if isinstance(value, (list, tuple)):
        value = next((x for x in value if x not in (None, "", [], {})), default)
    if isinstance(value, dict):
        value = (value.get("title") or value.get("name") or value.get("value")
                 or value.get("text") or default)
    if value is None:
        return default
    return str(value).strip()


def _from_generic(obj, path, locator):
    """Best-effort conversion of an arbitrary work-like object."""
    rec = C.blank_record()
    rec["title"] = _as_text(_pick(obj, "title", "display_name", "article-title", "paper_title", "标题"))
    rec["year"] = C.to_year(_pick(obj, "year", "publication_year", "pubYear", "issued", "published",
                                  "publicationDate", "date"))
    rec["doi"] = C.norm_doi(_as_text(_pick(obj, "doi", "DOI", "identifier")))
    rec["pmid"] = C.norm_pmid(_as_text(_pick(obj, "pmid", "PMID", "pmid_id")))
    rec["arxiv_id"] = C.norm_arxiv(_as_text(_pick(obj, "arxiv_id", "arxiv", "eprint", "id")))
    rec["openalex_id"] = C.norm_openalex(_as_text(_pick(obj, "openalex_id", "id")))
    rec["type"] = _as_text(_pick(obj, "type", "kind", "record_type", "pubType")).lower()
    rec["venue"] = _as_text(_pick(obj, "venue", "journal", "container-title", "journal_title",
                                  "journalTitle", "source"))
    rec["abstract"] = _as_text(_pick(obj, "abstract", "abstractText", "summary"))[:4000]
    rec["cited_by_count"] = _pick(obj, "cited_by_count", "citedByCount", "is-referenced-by-count",
                                  "citation_count", default=None)
    rec["is_retracted"] = obj.get("is_retracted") if isinstance(obj.get("is_retracted"), bool) else None
    authors = _pick(obj, "authors", "author", "authorList", "creators", default=[])
    norm_authors = []
    if isinstance(authors, dict):
        authors = authors.get("author") or [authors]
    if isinstance(authors, str):
        authors = [x.strip() for x in authors.split(";")] or [authors]
    for a in C.as_list(authors):
        if isinstance(a, dict):
            nm = a.get("name") or a.get("fullName") or " ".join(
                x for x in [a.get("given"), a.get("family"), a.get("lastName")] if x)
            if nm:
                norm_authors.append({"name": str(nm).strip(), "position": "", "institutions": []})
        elif isinstance(a, str) and a.strip():
            norm_authors.append({"name": a.strip(), "position": "", "institutions": []})
    rec["authors"] = norm_authors
    rec["sources"] = [{"source": "local_material", "source_id": C.sha1(json.dumps(obj, sort_keys=True))[:12],
                       "url": path, "retrieved_at": C.now_iso(), "record_type": "local",
                       "locator": locator}]
    return rec


def _walk_works(obj, path, locator=""):
    """Yield (obj, locator) for every work-like object in a JSON document."""
    if isinstance(obj, dict):
        # Crossref item
        if "message" in obj and isinstance(obj["message"], dict) and "items" in obj["message"]:
            for i, item in enumerate(obj["message"]["items"]):
                yield item, f"{locator}/message/items/{i}"
            return
        if _is_work_like(obj):
            yield obj, locator or ""
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                yield from _walk_works(v, path, f"{locator}/{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, dict):
                yield from _walk_works(v, path, f"{locator}/{i}")


def _extract_edges(obj, records_by_doi, records_by_title, path):
    """Pull citation edges out of local material, if it declares them."""
    edges = []
    if not isinstance(obj, dict):
        return edges
    for key, rel in (("references", "reference"), ("reference", "reference"),
                     ("cited_by", "citation"), ("cited_by_list", "citation"),
                     ("citations", "citation"), ("citedBy", "citation")):
        if key not in obj:
            continue
        refs = obj[key]
        if isinstance(refs, dict):
            refs = refs.get("reference") or refs.get("item") or refs.get("works") or []
        for r in C.as_list(refs):
            if isinstance(r, str):
                doi = C.norm_doi(r)
                if doi:
                    edges.append({"cited": f"doi:{doi}", "relation": rel})
            elif isinstance(r, dict):
                doi = C.norm_doi(_pick(r, "doi", "DOI"))
                title = _pick(r, "title", "article-title", "article_title")
                if doi:
                    edges.append({"cited": f"doi:{doi}", "relation": rel})
                elif title:
                    edges.append({"cited": f"title:{C.title_key(title)}", "relation": rel})
    # explicit edge lists
    for key in ("edges", "links", "citation_edges", "relations"):
        if isinstance(obj.get(key), list):
            for e in obj[key]:
                if isinstance(e, dict):
                    edges.append({"raw_edge": e, "relation": "explicit"})
    return edges


class LocalCorpus:
    """Reads the case's own material: JSON/JSONL/BibTeX/RIS/CSV/text/PDF."""

    SUFFIXES = {".json", ".jsonl", ".ndjson", ".bib", ".bibtex", ".ris", ".csv", ".tsv",
                ".txt", ".md", ".xml", ".pdf", ".yaml", ".yml"}

    def __init__(self, roots, log=None, max_files=400, max_pdf=40, exclude=None):
        self.roots = [r for r in roots if r]
        self.exclude = {os.path.abspath(p) for p in (exclude or []) if p}
        self.log = log or (lambda *a: None)
        self.max_files = max_files
        self.max_pdf = max_pdf
        self.records = []
        self.edges = []
        self.files = []
        self.errors = []
        self.pdf_notes = []

    # -- discovery -------------------------------------------------------
    def discover(self):
        seen, out = set(), []
        for root in self.roots:
            if not os.path.exists(root):
                self.errors.append({"path": root, "error": "path does not exist"})
                continue
            if os.path.isfile(root):
                if os.path.abspath(root) not in self.exclude:
                    out.append(root)
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in sorted(dirnames)
                               if d not in ("__pycache__", ".git", "node_modules", ".cache")]
                for fn in sorted(filenames):
                    p = os.path.join(dirpath, fn)
                    if p in seen:
                        continue
                    seen.add(p)
                    if os.path.abspath(p) in self.exclude:
                        continue
                    if os.path.splitext(fn)[1].lower() in self.SUFFIXES:
                        out.append(p)
                    if len(out) >= self.max_files:
                        return out
        return out

    # -- main ------------------------------------------------------------
    def load(self):
        files = self.discover()
        pdf_budget = self.max_pdf
        for path in files:
            ext = os.path.splitext(path)[1].lower()
            n_before = len(self.records)
            try:
                if ext in (".json",):
                    self._load_json(path)
                elif ext in (".jsonl", ".ndjson"):
                    self._load_jsonl(path)
                elif ext in (".bib", ".bibtex"):
                    self._load_bib(path)
                elif ext == ".ris":
                    self._load_ris(path)
                elif ext in (".csv", ".tsv"):
                    self._load_csv(path, "\t" if ext == ".tsv" else ",")
                elif ext in (".txt", ".md"):
                    self._load_text(path)
                elif ext == ".pdf":
                    if pdf_budget <= 0:
                        self.errors.append({"path": path, "error": "PDF budget exhausted"})
                        continue
                    pdf_budget -= 1
                    self._load_pdf(path)
                elif ext in (".xml",):
                    self._load_text(path, kind="xml")
            except Exception as exc:  # never let one bad file stop the run
                self.errors.append({"path": path, "error": f"{type(exc).__name__}: {exc}"})
                continue
            self.files.append({"path": path, "kind": ext.lstrip("."),
                               "records": len(self.records) - n_before})
        return self

    def summary(self):
        return {"roots": self.roots, "files_scanned": len(self.files),
                "files": self.files, "records": len(self.records),
                "edges": len(self.edges), "errors": self.errors,
                "pdf_notes": self.pdf_notes}

    # -- per-format ------------------------------------------------------
    def _add(self, rec, path, locator=""):
        if not rec.get("title") and not C.identity_keys(rec):
            return
        if not rec.get("sources"):
            rec["sources"] = [{"source": "local_material", "source_id": C.sha1(path + locator)[:12],
                               "url": path, "retrieved_at": C.now_iso(),
                               "locator": locator, "record_type": "local"}]
        self.records.append(rec)

    def _load_json(self, path):
        size = os.path.getsize(path)
        if size > 8 * 1024 * 1024:
            self.errors.append({"path": path, "error": f"JSON larger than 8MB ({size} bytes); "
                                                       f"skipped to keep the run bounded"})
            return
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            doc = json.load(fh)
        if isinstance(doc, dict) and ("_canonical_result" in doc or
                                      ("candidates" in doc and "status" in doc and
                                       "skill" in doc)):
            self.errors.append({"path": path,
                                "error": "looks like a previous result.json, not source material; "
                                         "skipped"})
            return
        found = 0
        for obj, loc in _walk_works(doc, path):
            rec = _from_generic(obj, path, loc)
            self._add(rec, path, loc)
            found += 1
            for e in _extract_edges(obj, {}, {}, path):
                e["source"] = "local_material"
                e["path"] = path
                e["citing"] = (f"doi:{C.norm_doi(_pick(obj, 'doi', 'DOI'))}"
                               if isinstance(obj, dict) and _pick(obj, "doi", "DOI") else None)
                self.edges.append(e)
        if found == 0:
            self.errors.append({"path": path, "error": "no work-like objects found in JSON"})

    def _load_jsonl(self, path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for lineno, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    self.errors.append({"path": path, "error": f"invalid JSON at line {lineno}"})
                    continue
                if isinstance(obj, dict) and _is_work_like(obj):
                    self._add(_from_generic(obj, path, f"/line/{lineno}"), path, f"/line/{lineno}")

    def _load_bib(self, path):
        text = open(path, "r", encoding="utf-8", errors="replace").read()
        for m in re.finditer(r"@(\w+)\s*\{\s*([^,]+),", text):
            start = m.end()
            depth, end = 1, start
            while end < len(text) and depth > 0:
                if text[end] == "{":
                    depth += 1
                elif text[end] == "}":
                    depth -= 1
                end += 1
            body = text[start:end - 1]
            fields = {}
            for line in body.split(",\n"):
                fm = re.match(r"\s*(\w+)\s*=\s*\{(.*)\}\s*$", line.strip(), re.S)
                if fm:
                    fields[fm.group(1).lower()] = re.sub(r"\s+", " ", fm.group(2)).strip()
            rec = C.blank_record()
            rec["title"] = fields.get("title", "").strip("{} ")
            rec["year"] = C.to_year(fields.get("year") or fields.get("date"))
            rec["doi"] = C.norm_doi(fields.get("doi"))
            rec["venue"] = fields.get("journal") or fields.get("booktitle") or ""
            rec["authors"] = [{"name": a.strip(), "position": "", "institutions": []}
                              for a in re.split(r"\s+and\s+", fields.get("author", "")) if a.strip()]
            rec["abstract"] = fields.get("abstract", "")[:3000]
            rec["sources"] = [{"source": "local_material", "source_id": m.group(2).strip(),
                               "url": path, "retrieved_at": C.now_iso(),
                               "locator": f"@{m.group(1)}{{{m.group(2)}",
                               "record_type": "bibtex"}]
            self._add(rec, path, m.group(2))

    def _load_ris(self, path):
        text = open(path, "r", encoding="utf-8", errors="replace").read()
        entries = re.split(r"\n\s*ER\s*-\s*", text)
        for i, chunk in enumerate(entries):
            if "TY" not in chunk:
                continue
            rec = C.blank_record()
            authors, keywords = [], []
            for line in chunk.splitlines():
                m = re.match(r"\s*([A-Z][A-Z0-9])\s+-\s+(.*)", line)
                if not m:
                    continue
                tag, val = m.group(1), m.group(2).strip()
                if tag == "TI":
                    rec["title"] = val
                elif tag == "PY":
                    rec["year"] = C.to_year(val)
                elif tag == "DO":
                    rec["doi"] = C.norm_doi(val)
                elif tag == "JO" or tag == "T2":
                    rec["venue"] = rec["venue"] or val
                elif tag == "AU":
                    authors.append({"name": val, "position": "", "institutions": []})
                elif tag == "AB":
                    rec["abstract"] = rec["abstract"] + " " + val
                elif tag == "KW":
                    keywords.append(val)
            rec["authors"] = authors
            rec["keywords"] = keywords
            rec["sources"] = [{"source": "local_material", "source_id": f"ris:{i}",
                               "url": path, "retrieved_at": C.now_iso(),
                               "locator": f"entry:{i}", "record_type": "ris"}]
            self._add(rec, path, f"entry:{i}")

    def _load_csv(self, path, delimiter):
        import csv as _csv
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
            sample = fh.read(4096)
            fh.seek(0)
            try:
                dialect = _csv.Sniffer().sniff(sample, delimiters=delimiter + ",")
            except Exception:
                dialect = _csv.excel
            reader = _csv.DictReader(fh, dialect=dialect)
            if not reader.fieldnames:
                return
            lower = {f.lower().strip(): f for f in reader.fieldnames if f}
            def col(*names):
                for n in names:
                    if n in lower:
                        return lower[n]
                return None
            tcol = col("title", "paper", "name", "文献标题")
            dcol = col("doi", "doi_url")
            ycol = col("year", "pub_year", "date")
            vcol = col("venue", "journal", "source", "container")
            acol = col("authors", "author", "creator")
            if not tcol:
                return
            for i, row in enumerate(reader):
                rec = C.blank_record()
                rec["title"] = (row.get(tcol) or "").strip()
                rec["doi"] = C.norm_doi(row.get(dcol)) if dcol else ""
                rec["year"] = C.to_year(row.get(ycol)) if ycol else None
                rec["venue"] = (row.get(vcol) or "").strip() if vcol else ""
                if acol and row.get(acol):
                    rec["authors"] = [{"name": a.strip(), "position": "", "institutions": []}
                                      for a in re.split(r"[;|]", row[acol]) if a.strip()]
                rec["sources"] = [{"source": "local_material", "source_id": f"row:{i + 2}",
                                   "url": path, "retrieved_at": C.now_iso(),
                                   "locator": f"row:{i + 2}", "record_type": "csv"}]
                self._add(rec, path, f"row:{i + 2}")

    def _load_text(self, path, kind="text"):
        text = open(path, "r", encoding="utf-8", errors="replace").read()
        self._harvest_text(text, path, kind)

    def _harvest_text(self, text, path, kind="text"):
        """Extract DOIs / arXiv IDs / PMIDs that appear in prose (never invents titles)."""
        seen = set()
        for m in re.finditer(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9<>]+", text):
            doi = C.norm_doi(m.group(0))
            if not doi or doi in seen:
                continue
            seen.add(doi)
            rec = C.blank_record()
            rec["doi"] = doi
            # context line as a title hint, only if it looks like a title line
            start = max(0, m.start() - 300)
            context = re.sub(r"\s+", " ", text[start:m.end() + 80]).strip()
            rec["extra"]["context"] = context
            if kind == "xml":
                rec["extra"]["note"] = "DOI harvested from XML text; metadata not parsed"
            rec["sources"] = [{"source": "local_material", "source_id": doi, "url": path,
                               "retrieved_at": C.now_iso(), "locator": f"offset:{m.start()}",
                               "record_type": "identifier-only"}]
            self.records.append(rec)
        for m in re.finditer(r"arxiv[:\s/]*(\d{4}\.\d{4,5})(v\d+)?", text, re.I):
            arx = m.group(1)
            if f"arxiv:{arx}" in seen:
                continue
            seen.add(f"arxiv:{arx}")
            rec = C.blank_record()
            rec["arxiv_id"] = arx
            rec["sources"] = [{"source": "local_material", "source_id": arx, "url": path,
                               "retrieved_at": C.now_iso(), "locator": f"offset:{m.start()}",
                               "record_type": "identifier-only"}]
            self.records.append(rec)

    # -- PDF -------------------------------------------------------------
    def _pdf_text(self, path):
        for mod in ("pypdf", "PyPDF2"):
            try:
                module = __import__(mod)
                reader = module.PdfReader(path)
                pages = []
                for page in reader.pages[:40]:
                    try:
                        pages.append(page.extract_text() or "")
                    except Exception:
                        pages.append("")
                text = "\n".join(pages)
                if text.strip():
                    return text, mod
            except Exception:
                continue
        exe = shutil.which("pdftotext")
        if exe:
            try:
                proc = subprocess.run([exe, "-layout", "-l", "40", path, "-"],
                                      capture_output=True, timeout=60)
                text = proc.stdout.decode("utf-8", "replace")
                if text.strip():
                    return text, "pdftotext"
            except Exception:
                pass
        return "", ""

    def _load_pdf(self, path):
        text, backend = self._pdf_text(path)
        if not text:
            self.pdf_notes.append({"path": path,
                                   "note": "no extractable text (scanned PDF or no PDF text "
                                           "backend installed: pypdf/PyPDF2/pdftotext)"})
            self.errors.append({"path": path, "error": "PDF text not extractable"})
            return
        self.pdf_notes.append({"path": path, "note": f"text extracted with {backend}",
                               "chars": len(text)})
        self._harvest_text(text, path, "pdf")
        # cheap reference-section split: DOIs already harvested above
        self.records.append({
            "title": "", "year": None, "type": "pdf_document", "venue": "", "doi": "",
            "pmid": "", "pmcid": "", "arxiv_id": "", "openalex_id": "", "abstract": "",
            "authors": [], "cited_by_count": None, "reference_count": None,
            "is_retracted": None, "topics": [], "keywords": [], "publisher": "", "url": "",
            "sources": [{"source": "local_material", "source_id": C.sha1(path)[:12],
                         "url": path, "retrieved_at": C.now_iso(), "record_type": "pdf"}],
            "extra": {"pdf_text_chars": len(text),
                      "pdf_text_head": text[:1200]},
        })
