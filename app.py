"""AI Research Scientist — Vercel-compatible FastAPI application.

This Vercel-compatible FastAPI application federates scholarly discovery across
public APIs including OpenAlex, Semantic Scholar, Crossref, arXiv, Europe PMC,
OpenAIRE, DataCite, DBLP, PubMed, Zenodo, and ERIC. CORE is optional with a
free developer key; Scopus and Web of Science require licensed access. Google
Scholar is not scraped because Google does not offer public bulk-search API access.

No credentials are stored in source code. Configure secrets as Vercel
Environment Variables. SQLite/local disk is deliberately not used for durable
state because Vercel Functions have ephemeral filesystems.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait
from collections import Counter, OrderedDict
from copy import deepcopy
from threading import Lock
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote_plus, urlparse

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    import psycopg
except ImportError:  # Database features remain optional.
    psycopg = None

APP_NAME = "AI Research Scientist"
APP_VERSION = "6.0.0-expanded-discovery"
OPENALEX_API = "https://api.openalex.org/works"
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
SEMANTIC_SCHOLAR_API_KEY = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()
SCOPUS_API_KEY = os.getenv("SCOPUS_API_KEY", "").strip()
SCOPUS_INST_TOKEN = os.getenv("SCOPUS_INST_TOKEN", "").strip()
WOS_API_KEY = os.getenv("WOS_API_KEY", "").strip()
WOS_DATABASE_ID = os.getenv("WOS_DATABASE_ID", "WOS").strip() or "WOS"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"
ENABLE_PUBLIC_AI_SYNTHESIS = os.getenv("ENABLE_PUBLIC_AI_SYNTHESIS", "false").lower() in {"1", "true", "yes"}
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "").strip()
CORE_API_KEY = os.getenv("CORE_API_KEY", "").strip()
NCBI_API_KEY = os.getenv("NCBI_API_KEY", "").strip()
OPENAIRE_TOKEN = os.getenv("OPENAIRE_TOKEN", "").strip()
MAX_QUERY_CHARS = 180
MAX_RESULTS = 50
API_SOURCE_IDS = [
    "openalex", "semantic_scholar", "crossref", "arxiv", "europe_pmc",
    "openaire", "datacite", "dblp", "pubmed", "zenodo", "eric", "core",
    "scopus", "web_of_science",
]
SOURCE_LABELS = {
    "openalex": "OpenAlex",
    "semantic_scholar": "Semantic Scholar",
    "crossref": "Crossref",
    "arxiv": "arXiv",
    "europe_pmc": "Europe PMC",
    "openaire": "OpenAIRE",
    "datacite": "DataCite",
    "dblp": "DBLP",
    "pubmed": "PubMed",
    "zenodo": "Zenodo",
    "eric": "ERIC",
    "core": "CORE",
    "scopus": "Scopus",
    "web_of_science": "Web of Science",
}
MAX_ABSTRACT_CHARS = 12_000
MAX_SYNTHESIS_PAPERS = 8
MAX_SYNTHESIS_ABSTRACT_CHARS = 1_800
SEARCH_CACHE_TTL_SECONDS = 120
SEARCH_CACHE_MAX_ENTRIES = 80
SEARCH_CACHE: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()
SEARCH_CACHE_LOCK = Lock()
STOPWORDS = set("""
a about above after again against all also am an and any are as at be because been
before being below between both but by can could did do does doing down during each
few for from further had has have having he her here hers herself him himself his
how i if in into is it its itself just more most my no nor not of off on once only
or other our ours ourselves out over own same she should so some such than that the
their theirs them themselves then there these they this those through to too under
until up very was we were what when where which while who whom why will with would
you your
""".split())

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("ai_research_scientist_vercel")

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": (f"{APP_NAME}/{APP_VERSION} (mailto:{CONTACT_EMAIL})" if CONTACT_EMAIL else f"{APP_NAME}/{APP_VERSION}"),
    "Accept": "application/json",
})
_RETRY = Retry(
    total=1,
    connect=1,
    read=0,
    status=1,
    backoff_factor=0.15,
    status_forcelist=(500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=False,
)
SESSION.mount("https://", HTTPAdapter(max_retries=_RETRY, pool_connections=5, pool_maxsize=5))

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(
    title=APP_NAME,
    version=APP_VERSION,
    description=(
        "Research workspace API for scholarly paper discovery, analytics, "
        "paper comparison, optional AI synthesis, bookmarks, history, and exports."
    ),
)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    field: Literal["All fields", "Title", "Author", "Abstract"] = "All fields"
    sort: Literal["Most relevant", "Newest first", "Most downloaded", "Most viewed", "Open access first"] = "Most relevant"
    limit: int = Field(default=10, ge=1, le=MAX_RESULTS)
    year_from: int | None = Field(default=None, ge=1800, le=2100)
    year_to: int | None = Field(default=None, ge=1800, le=2100)
    work_type: Literal["All types", "Journal article", "Conference paper", "Preprint", "Review", "Book", "Dataset"] = "All types"
    access: Literal["Any access", "Open access only", "PDF available"] = "Any access"
    # Source selection is automatic; public visitors do not see infrastructure controls.
    # Optional paid indexes are included only when server-side access credentials exist.
    sources: list[str] | None = Field(default=None, max_length=20)


class PaperInput(BaseModel):
    title: str = Field(min_length=1, max_length=2_000)
    authors: list[str] = Field(default_factory=list, max_length=100)
    abstract: str = Field(default="", max_length=MAX_ABSTRACT_CHARS)
    url: str = Field(default="", max_length=2_000)
    published: str = Field(default="", max_length=40)
    updated: str = Field(default="", max_length=40)
    categories: list[str] = Field(default_factory=list, max_length=30)
    doi: str = Field(default="", max_length=300)
    source: str = Field(default="", max_length=100)
    sources: list[str] = Field(default_factory=list, max_length=20)
    pdf_url: str = Field(default="", max_length=2_000)
    citation_count: int | None = None
    citation_count_source: str | None = None
    download_count: int | None = None
    download_count_source: str | None = None
    view_count: int | None = None
    view_count_source: str | None = None
    is_open_access: bool | None = None
    full_text_available: bool | None = None

    @property
    def author_text(self) -> str:
        safe_authors = [str(a)[:300] for a in self.authors if str(a).strip()]
        if len(safe_authors) <= 8:
            return ", ".join(safe_authors) or "Not listed"
        return ", ".join(safe_authors[:8]) + f" et al. ({len(safe_authors)} authors)"


class CompareRequest(BaseModel):
    papers: list[PaperInput] = Field(min_length=2, max_length=4)


class MultiPaperRequest(BaseModel):
    papers: list[PaperInput] = Field(min_length=1, max_length=MAX_RESULTS)


class SynthesisRequest(BaseModel):
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    papers: list[PaperInput] = Field(min_length=1, max_length=MAX_SYNTHESIS_PAPERS)


def normalize_query(value: str) -> str:
    query = " ".join((value or "").replace("\x00", " ").split())
    if len(query) > MAX_QUERY_CHARS:
        raise HTTPException(status_code=422, detail=f"Keep the search query under {MAX_QUERY_CHARS} characters.")
    return query


def safe_external_url(value: str) -> str:
    """Accept safe HTTPS publication links from OpenAlex metadata.

    OpenAlex's primary locations often point to publisher or repository domains
    (for example journal sites), not only to OpenAlex/DOI. The old narrow host
    allow-list silently replaced those legitimate links with the OpenAlex home
    page, which made users think the paper link was broken.
    """
    text = str(value or "").strip()
    if not text or len(text) > 2_048 or any(ord(ch) < 32 for ch in text):
        return ""
    parsed = urlparse(text)
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return ""
    return text


def normalize_doi_url(value: Any) -> tuple[str, str]:
    """Return a clean DOI and HTTPS resolver URL, if supplied."""
    raw = str(value or "").strip()
    if not raw:
        return "", ""
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw, flags=re.IGNORECASE)
    doi = re.sub(r"^doi:\s*", "", doi, flags=re.IGNORECASE).strip()
    doi_url = safe_external_url("https://doi.org/" + doi) if doi else ""
    return doi, doi_url


def _location_dicts(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Return OpenAlex locations in useful preference order."""
    result: list[dict[str, Any]] = []
    for key in ("best_oa_location", "primary_location"):
        value = item.get(key)
        if isinstance(value, dict):
            result.append(value)
    extra = item.get("locations")
    if isinstance(extra, list):
        result.extend(location for location in extra if isinstance(location, dict))
    return result


def _first_location_url(locations: list[dict[str, Any]], key: str) -> str:
    for location in locations:
        value = safe_external_url(location.get(key) or "")
        if value:
            return value
    return ""


def reconstruct_abstract(inverted_index: Any) -> str:
    if not isinstance(inverted_index, dict):
        return ""
    positions: dict[int, str] = {}
    for word, indexes in inverted_index.items():
        if not isinstance(indexes, list):
            continue
        for index in indexes:
            if isinstance(index, int) and 0 <= index < 100_000:
                positions[index] = str(word)
    return " ".join(positions[i] for i in sorted(positions))[:MAX_ABSTRACT_CHARS]


def parse_openalex(payload: dict[str, Any]) -> list[dict[str, Any]]:
    papers: list[dict[str, Any]] = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        title = " ".join(str(item.get("title") or "Untitled paper").split())
        authors: list[str] = []
        for authorship in item.get("authorships") or []:
            if not isinstance(authorship, dict):
                continue
            author = (authorship.get("author") or {}).get("display_name")
            if author:
                authors.append(str(author))
        published = str(item.get("publication_date") or "")[:10]
        updated = str(item.get("updated_date") or "")[:10]
        locations = _location_dicts(item)
        landing_url = _first_location_url(locations, "landing_page_url")
        pdf_url = _first_location_url(locations, "pdf_url")
        open_access = item.get("open_access") if isinstance(item.get("open_access"), dict) else {}
        # OpenAlex's oa_url can be either a landing page or a direct PDF.
        # Use its path suffix only to distinguish an explicitly PDF-shaped URL.
        oa_url = safe_external_url(open_access.get("oa_url") or "")
        if oa_url and not pdf_url and urlparse(oa_url).path.lower().endswith(".pdf"):
            pdf_url = oa_url
        if oa_url and not landing_url and not urlparse(oa_url).path.lower().endswith(".pdf"):
            landing_url = oa_url
        doi, doi_url = normalize_doi_url(item.get("doi"))
        raw_openalex_url = item.get("id") or (item.get("ids") or {}).get("openalex")
        openalex_url = safe_external_url(raw_openalex_url or "")
        if openalex_url and (urlparse(openalex_url).hostname or "").lower() not in {"openalex.org", "www.openalex.org"}:
            openalex_url = ""
        publication_url = landing_url or doi_url or openalex_url
        primary_source = next(
            (location.get("source") for location in locations if isinstance(location.get("source"), dict)),
            {},
        )
        source_name = str(primary_source.get("display_name") or "").strip()
        categories: list[str] = []
        for topic in (item.get("topics") or [])[:8]:
            name = topic.get("display_name") if isinstance(topic, dict) else None
            if name:
                categories.append(str(name))
        if not categories:
            for concept in (item.get("concepts") or [])[:5]:
                name = concept.get("display_name") if isinstance(concept, dict) else None
                if name:
                    categories.append(str(name))
        papers.append({
            "title": title,
            "authors": authors,
            "abstract": reconstruct_abstract(item.get("abstract_inverted_index")),
            # `url` is the best available publication landing page, DOI page,
            # or OpenAlex work record. Never substitute the generic OpenAlex
            # homepage when a record lacks a resolvable source URL.
            "url": publication_url,
            "landing_url": landing_url,
            "pdf_url": pdf_url,
            "openalex_url": openalex_url,
            "full_text_available": bool(pdf_url),
            "is_open_access": bool(open_access.get("is_oa")),
            "open_access_status": str(open_access.get("oa_status") or ""),
            "source_name": source_name,
            "work_type": str(item.get("type") or ""),
            "published": published,
            "updated": updated,
            "categories": categories,
            "doi": doi,
            "doi_url": doi_url,
            "source": "OpenAlex",
            "sources": ["OpenAlex"],
            "citation_count": item.get("cited_by_count"),
            "download_count": None,
        })
    return papers


def openalex_search_params(query: str, field: str, sort: str, limit: int) -> dict[str, Any]:
    params: dict[str, Any] = {
        "search": query,
        "per-page": max(1, min(int(limit), MAX_RESULTS)),
        "mailto": CONTACT_EMAIL,
    }
    if OPENALEX_API_KEY:
        params["api_key"] = OPENALEX_API_KEY
    if field == "Title":
        params["filter"] = "title.search:" + query
        params.pop("search", None)
    elif field == "Author":
        params["filter"] = "authorships.author.display_name.search:" + query
        params.pop("search", None)
    if sort == "Newest first":
        params["sort"] = "publication_date:desc"
    elif sort == "Most cited":
        params["sort"] = "cited_by_count:desc"
    return {key: value for key, value in params.items() if value not in (None, "")}


def request_openalex(params: dict[str, Any]) -> dict[str, Any]:
    response = SESSION.get(OPENALEX_API, params=params, timeout=(3, 8))
    response.raise_for_status()
    if len(response.content) > 15_000_000:
        raise RuntimeError("OpenAlex returned an unexpectedly large response.")
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("OpenAlex returned an unexpected response format.")
    return payload


def _plain_text(value: Any, max_chars: int = MAX_ABSTRACT_CHARS) -> str:
    """Convert publisher/API HTML fragments into safe plain text."""
    import html as html_module
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = " ".join(str(part) for part in value)
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = html_module.unescape(text)
    return " ".join(text.split())[:max_chars]


def _date_from_crossref(item: dict[str, Any]) -> str:
    for field in ("published", "published-online", "published-print", "issued", "created"):
        value = item.get(field)
        parts = ((value or {}).get("date-parts") or []) if isinstance(value, dict) else []
        if parts and isinstance(parts[0], list) and parts[0]:
            nums = [int(n) for n in parts[0][:3] if str(n).isdigit()]
            if nums:
                return "-".join(str(n).zfill(2) if i else str(n) for i, n in enumerate(nums))
    return ""


def _canonical_paper(
    *, title: Any, authors: Any = None, abstract: Any = "", published: Any = "",
    url: Any = "", pdf_url: Any = "", doi: Any = "", categories: Any = None,
    work_type: Any = "", source: str, source_name: Any = "", citation_count: Any = None,
    download_count: Any = None, view_count: Any = None, is_open_access: Any = None, full_text_available: Any = None,
) -> dict[str, Any] | None:
    clean_title = " ".join(str(title or "").split())
    if not clean_title or clean_title.lower() in {"untitled", "untitled paper", "no title"}:
        return None
    if isinstance(authors, str):
        author_list = [a.strip() for a in re.split(r";|,\s+(?=[A-Z])", authors) if a.strip()]
    else:
        author_list = [str(a).strip() for a in (authors or []) if str(a).strip()]
    doi_value, doi_url = normalize_doi_url(doi)
    landing = safe_external_url(url)
    pdf = safe_external_url(pdf_url)
    category_list = []
    for value in (categories or []):
        if isinstance(value, dict):
            value = value.get("name") or value.get("display_name") or value.get("term") or ""
        if value and str(value).strip():
            category_list.append(str(value).strip())
    try:
        citations = max(0, int(citation_count)) if citation_count is not None else None
    except (ValueError, TypeError):
        citations = None
    try:
        downloads = max(0, int(download_count)) if download_count is not None else None
    except (ValueError, TypeError):
        downloads = None
    try:
        views = max(0, int(view_count)) if view_count is not None else None
    except (ValueError, TypeError):
        views = None
    published_text = str(published or "")[:20]
    oa_value = bool(is_open_access) if is_open_access is not None else None
    full_text_value = bool(full_text_available) if full_text_available is not None else bool(pdf)
    return {
        "title": clean_title[:2_000],
        "authors": author_list[:100],
        "abstract": _plain_text(abstract),
        "url": landing or doi_url,
        "landing_url": landing or doi_url,
        "pdf_url": pdf,
        "full_text_available": full_text_value,
        "is_open_access": oa_value,
        "open_access_status": ("Open-access status reported by source" if oa_value is True else ("Source reports restricted access" if oa_value is False else "Open-access status not reported")),
        "source_name": str(source_name or "").strip()[:300],
        "work_type": str(work_type or "Scholarly work")[:100],
        "published": published_text,
        "updated": "",
        "categories": list(dict.fromkeys(category_list))[:12],
        "doi": doi_value,
        "doi_url": doi_url,
        "source": source,
        "sources": [source],
        "citation_count": citations,
        "citation_count_source": source if citations is not None else None,
        "download_count": downloads,
        "download_count_source": source if downloads is not None else None,
        "view_count": views,
        "view_count_source": source if views is not None else None,
    }


def search_semantic_scholar(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    params = {
        "query": query,
        "limit": limit,
        "fields": "paperId,title,authors,abstract,year,publicationDate,externalIds,url,openAccessPdf,fieldsOfStudy,venue,citationCount",
    }
    headers = {}
    if SEMANTIC_SCHOLAR_API_KEY:
        headers["x-api-key"] = SEMANTIC_SCHOLAR_API_KEY
    response = SESSION.get(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params=params, headers=headers, timeout=(3, 7),
    )
    response.raise_for_status()
    items = response.json().get("data") or []
    papers = []
    for item in items:
        external = item.get("externalIds") or {}
        oa = item.get("openAccessPdf") or {}
        paper_url = item.get("url") or (f"https://www.semanticscholar.org/paper/{item.get('paperId')}" if item.get("paperId") else "")
        authors = [a.get("name", "") for a in item.get("authors") or [] if isinstance(a, dict)]
        categories = [v for v in item.get("fieldsOfStudy") or [] if v]
        paper = _canonical_paper(
            title=item.get("title"), authors=authors, abstract=item.get("abstract"),
            published=item.get("publicationDate") or item.get("year"), url=paper_url,
            pdf_url=oa.get("url"), doi=external.get("DOI"), categories=categories,
            work_type=item.get("publicationTypes", [""])[0] if item.get("publicationTypes") else "",
            source="Semantic Scholar", source_name=item.get("venue"),
            citation_count=item.get("citationCount"),
            is_open_access=bool(oa.get("url")), full_text_available=bool(oa.get("url")),
        )
        if paper:
            papers.append(paper)
    return papers


def search_crossref(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"rows": limit, "select": "DOI,title,author,published,published-print,published-online,issued,abstract,URL,type,publisher,container-title,link,is-referenced-by-count,subject"}
    if CONTACT_EMAIL:
        params["mailto"] = CONTACT_EMAIL
    if field == "Author":
        params["query.author"] = query
    else:
        # query.bibliographic is Crossref's supported combined bibliographic query.
        params["query.bibliographic"] = query
    if sort == "Newest first":
        params.update({"sort": "published", "order": "desc"})
    elif sort == "Most cited":
        params.update({"sort": "is-referenced-by-count", "order": "desc"})
    response = SESSION.get("https://api.crossref.org/works", params=params, timeout=(3, 7))
    response.raise_for_status()
    message = response.json().get("message") or {}
    papers = []
    for item in message.get("items") or []:
        authors = []
        for author in item.get("author") or []:
            name = " ".join(part for part in [author.get("given"), author.get("family")] if part)
            if name:
                authors.append(name)
        container = item.get("container-title") or []
        pdf_url = ""
        for link in item.get("link") or []:
            if str(link.get("content-type", "")).lower() == "application/pdf":
                pdf_url = link.get("URL", "")
                break
        subjects = item.get("subject") or []
        paper = _canonical_paper(
            title=(item.get("title") or [""])[0], authors=authors,
            abstract=item.get("abstract"), published=_date_from_crossref(item),
            url=item.get("URL") or ("https://doi.org/" + str(item.get("DOI")) if item.get("DOI") else ""),
            pdf_url=pdf_url, doi=item.get("DOI"), categories=subjects,
            work_type=item.get("type"), source="Crossref",
            source_name=(container[0] if container else item.get("publisher")),
            citation_count=item.get("is-referenced-by-count"),
        )
        if paper:
            papers.append(paper)
    return papers


def _arxiv_query(query: str, field: str) -> str:
    escaped = query.replace('"', ' ').strip()
    prefix = {"Title": "ti", "Author": "au", "Abstract": "abs"}.get(field, "all")
    return f'{prefix}:"{escaped}"'


def search_arxiv(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    params = {
        "search_query": _arxiv_query(query, field),
        "start": 0,
        "max_results": limit,
        "sortBy": "submittedDate" if sort == "Newest first" else "relevance",
        "sortOrder": "descending",
    }
    response = SESSION.get("https://export.arxiv.org/api/query", params=params, headers={"Accept": "application/atom+xml"}, timeout=(3, 8))
    response.raise_for_status()
    root = ET.fromstring(response.content)
    ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    papers = []
    for entry in root.findall("atom:entry", ns):
        title = entry.findtext("atom:title", default="", namespaces=ns)
        authors = [node.findtext("atom:name", default="", namespaces=ns) for node in entry.findall("atom:author", ns)]
        categories = [node.attrib.get("term", "") for node in entry.findall("atom:category", ns)]
        links = entry.findall("atom:link", ns)
        landing = entry.findtext("atom:id", default="", namespaces=ns)
        pdf = next((link.attrib.get("href", "") for link in links if link.attrib.get("title", "").lower() == "pdf" or link.attrib.get("type") == "application/pdf"), "")
        paper = _canonical_paper(
            title=title, authors=authors, abstract=entry.findtext("atom:summary", default="", namespaces=ns),
            published=entry.findtext("atom:published", default="", namespaces=ns),
            url=landing, pdf_url=pdf, categories=categories, work_type="Preprint",
            source="arXiv", source_name="arXiv", is_open_access=True, full_text_available=True,
        )
        if paper:
            papers.append(paper)
    return papers


def _europepmc_query(query: str, field: str) -> str:
    escaped = query.replace('"', ' ').strip()
    prefix = {"Title": "TITLE", "Author": "AUTH", "Abstract": "ABSTRACT"}.get(field)
    return f'{prefix}:"{escaped}"' if prefix else query


def search_europe_pmc(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    params = {
        "query": _europepmc_query(query, field),
        "format": "json",
        "resultType": "core",
        "pageSize": limit,
    }
    if sort == "Newest first":
        params["sort_date"] = "DESC"
    response = SESSION.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", params=params, timeout=(3, 7))
    response.raise_for_status()
    items = (response.json().get("resultList") or {}).get("result") or []
    papers = []
    for item in items:
        full_urls = ((item.get("fullTextUrlList") or {}).get("fullTextUrl") or [])
        landing = ""
        pdf = ""
        for link in full_urls:
            href = link.get("url", "")
            style = str(link.get("documentStyle", "")).lower()
            if not landing and href:
                landing = href
            if href and (style == "pdf" or urlparse(href).path.lower().endswith(".pdf")):
                pdf = href
        pmcid = item.get("pmcid")
        pmid = item.get("pmid")
        if not landing:
            landing = f"https://europepmc.org/articles/{pmcid}" if pmcid else (f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else "")
        doi = item.get("doi", "")
        author_string = item.get("authorString") or ""
        authors = [a.strip() for a in author_string.split(",") if a.strip()]
        paper = _canonical_paper(
            title=item.get("title"), authors=authors, abstract=item.get("abstractText"),
            published=item.get("firstPublicationDate") or item.get("pubYear"),
            url=landing, pdf_url=pdf, doi=doi,
            categories=[item.get("journalTitle", "")] if item.get("journalTitle") else [],
            work_type=item.get(" pubType") or item.get("pubType") or "Article",
            source="Europe PMC", source_name=item.get("journalTitle"),
            citation_count=item.get("citedByCount"),
        )
        if paper:
            papers.append(paper)
    return papers



def _extract_doi_from_pids(pids: Any) -> str:
    if not isinstance(pids, list):
        return ""
    for item in pids:
        if isinstance(item, dict) and str(item.get("scheme", "")).lower() == "doi":
            return str(item.get("value") or "")
    return ""


def search_openaire(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search the public OpenAIRE Graph for publications and linked OA copies."""
    params: dict[str, Any] = {
        "search": query,
        "type": "publication",
        "page": 1,
        "pageSize": min(100, max(1, limit)),
    }
    if sort == "Newest first":
        params["sortBy"] = "publicationDate DESC"
    elif sort == "Most cited":
        params["sortBy"] = "citationCount DESC"
    headers = {"Accept": "application/json"}
    if OPENAIRE_TOKEN:
        headers["Authorization"] = f"Bearer {OPENAIRE_TOKEN}"
    response = SESSION.get(
        "https://api.openaire.eu/graph/v3/research-products",
        params=params, headers=headers, timeout=(2, 6),
    )
    response.raise_for_status()
    payload = response.json()
    items = payload.get("results") or []
    papers = []
    for item in items:
        if not isinstance(item, dict):
            continue
        authors = [a.get("fullName") or " ".join(x for x in [a.get("name"), a.get("surname")] if x)
                   for a in item.get("authors") or [] if isinstance(a, dict)]
        descriptions = item.get("descriptions") or []
        abstract = _plain_text(" ".join(str(v) for v in descriptions if v))
        doi = _extract_doi_from_pids(item.get("pids"))
        instances = item.get("instances") or []
        urls = []
        for instance in instances:
            if isinstance(instance, dict):
                urls.extend(v for v in (instance.get("urls") or []) if v)
        pdf = next((v for v in urls if urlparse(str(v)).path.lower().endswith(".pdf")), "")
        landing = next((v for v in urls if not urlparse(str(v)).path.lower().endswith(".pdf")), "")
        if not landing and doi:
            landing = f"https://doi.org/{doi}"
        best_access = item.get("bestAccessRight") or {}
        is_oa = str(best_access.get("label") or "").lower() in {"open", "open access"}
        citation_impact = ((item.get("indicators") or {}).get("citationImpact") or {})
        subjects = []
        for subject in item.get("subjects") or []:
            if isinstance(subject, dict):
                value = (subject.get("subject") or {}).get("value")
                if value:
                    subjects.append(value)
        container = item.get("container") or {}
        paper = _canonical_paper(
            title=item.get("mainTitle"), authors=authors, abstract=abstract,
            published=item.get("publicationDate"), url=landing, pdf_url=pdf, doi=doi,
            categories=subjects, work_type=(instances[0].get("type") if instances and isinstance(instances[0], dict) else item.get("type")),
            source="OpenAIRE", source_name=container.get("name"),
            citation_count=citation_impact.get("citationCount"),
            is_open_access=is_oa or bool(pdf), full_text_available=bool(pdf),
        )
        if paper:
            papers.append(paper)
    return papers


def search_datacite(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search DataCite's unauthenticated public DOI metadata API."""
    params: dict[str, Any] = {"query": query, "page[size]": min(100, max(1, limit)), "page[number]": 1}
    if sort == "Newest first":
        params["sort"] = "-publicationYear"
    response = SESSION.get("https://api.datacite.org/dois", params=params, timeout=(2, 6))
    response.raise_for_status()
    papers = []
    for record in response.json().get("data") or []:
        attrs = record.get("attributes") or {}
        titles = attrs.get("titles") or []
        title = next((t.get("title") for t in titles if isinstance(t, dict) and t.get("title")), "")
        creators = attrs.get("creators") or []
        authors = [c.get("name") or " ".join(x for x in [c.get("givenName"), c.get("familyName")] if x)
                   for c in creators if isinstance(c, dict)]
        descriptions = attrs.get("descriptions") or []
        abstract = next((d.get("description") for d in descriptions if isinstance(d, dict) and d.get("descriptionType", "").lower() in {"abstract", "other"}), "")
        doi = attrs.get("doi") or ""
        url = attrs.get("url") or (f"https://doi.org/{doi}" if doi else "")
        type_obj = attrs.get("types") or {}
        resource_type = type_obj.get("resourceTypeGeneral") or type_obj.get("resourceType") or "Research output"
        rights = attrs.get("rightsList") or []
        rights_text = " ".join(str(r.get("rights") or r.get("rightsUri") or "") for r in rights if isinstance(r, dict)).lower()
        is_oa = "creative commons" in rights_text or "creativecommons.org" in rights_text or "cc by" in rights_text
        categories = [resource_type] if resource_type else []
        paper = _canonical_paper(
            title=title, authors=authors, abstract=abstract,
            published=attrs.get("publicationYear"), url=url, doi=doi,
            categories=categories, work_type=resource_type, source="DataCite",
            source_name=attrs.get("publisher"), is_open_access=is_oa,
        )
        if paper:
            papers.append(paper)
    return papers


def search_dblp(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search DBLP's dedicated automated-access API (new api.dblp.org host)."""
    params = {
        "q": query,
        "format": "json",
        "h": min(100, max(1, limit)),
        "app": "AIResearchScientist_1.0",
    }
    if CONTACT_EMAIL:
        params["email"] = CONTACT_EMAIL
    response = SESSION.get("https://api.dblp.org/v1/search/publ/api", params=params, timeout=(2, 6))
    response.raise_for_status()
    payload = response.json()
    hits = (((payload.get("result") or {}).get("hits") or {}).get("hit") or [])
    if isinstance(hits, dict):
        hits = [hits]
    papers = []
    for hit in hits:
        info = hit.get("info") or {}
        authors_obj = (info.get("authors") or {}).get("author") or []
        if isinstance(authors_obj, (str, dict)):
            authors_obj = [authors_obj]
        authors = [a.get("text") or a.get("name") or "" if isinstance(a, dict) else str(a) for a in authors_obj]
        doi = info.get("doi") or ""
        url = info.get("url") or (f"https://doi.org/{doi}" if doi else "")
        paper = _canonical_paper(
            title=info.get("title"), authors=authors, published=info.get("year"),
            url=url, doi=doi, categories=[info.get("venue", "")] if info.get("venue") else [],
            work_type=info.get("type") or "Computer-science publication", source="DBLP",
            source_name=info.get("venue"),
        )
        if paper:
            papers.append(paper)
    return papers


def search_pubmed(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search PubMed through NCBI E-utilities and retrieve abstracts in one batch."""
    term = query
    if field == "Title":
        term = f'"{query}"[Title]'
    elif field == "Author":
        term = f'"{query}"[Author]'
    elif field == "Abstract":
        term = f'"{query}"[Title/Abstract]'
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    common = {"db": "pubmed", "tool": "ai_research_scientist", "email": CONTACT_EMAIL}
    if NCBI_API_KEY:
        common["api_key"] = NCBI_API_KEY
    search_params = {**common, "term": term, "retmax": min(limit, 50), "retmode": "json"}
    search_response = SESSION.get(base + "esearch.fcgi", params=search_params, timeout=(2, 5))
    search_response.raise_for_status()
    ids = (search_response.json().get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return []
    fetch_params = {**common, "id": ",".join(ids), "retmode": "xml"}
    fetch_response = SESSION.get(base + "efetch.fcgi", params=fetch_params, timeout=(2, 6))
    fetch_response.raise_for_status()
    root = ET.fromstring(fetch_response.content)
    papers = []
    for article in root.findall(".//PubmedArticle"):
        medline = article.find(".//MedlineCitation")
        art = article.find(".//Article")
        if art is None:
            continue
        title_node = art.find("ArticleTitle")
        title = "".join(title_node.itertext()) if title_node is not None else ""
        abstracts = art.findall(".//AbstractText")
        abstract = " ".join("".join(n.itertext()) for n in abstracts)
        authors = []
        for a in art.findall(".//AuthorList/Author"):
            collective = a.findtext("CollectiveName")
            name = collective or " ".join(x for x in [a.findtext("ForeName"), a.findtext("LastName")] if x)
            if name:
                authors.append(name)
        journal = art.findtext(".//Journal/Title") or ""
        pubdate = art.find(".//JournalIssue/PubDate")
        year = ""
        if pubdate is not None:
            year = pubdate.findtext("Year") or pubdate.findtext("MedlineDate") or ""
        doi = ""
        for aid in article.findall(".//PubmedData/ArticleIdList/ArticleId"):
            if aid.attrib.get("IdType") == "doi":
                doi = (aid.text or "").strip()
                break
        pmid = medline.findtext("PMID") if medline is not None else ""
        mesh = [node.findtext("DescriptorName") or "" for node in article.findall(".//MeshHeading")]
        paper = _canonical_paper(
            title=title, authors=authors, abstract=abstract, published=year,
            url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else (f"https://doi.org/{doi}" if doi else ""),
            doi=doi, categories=mesh, work_type="Journal article", source="PubMed",
            source_name=journal,
        )
        if paper:
            papers.append(paper)
    return papers


def search_zenodo(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search Zenodo research records; usage metrics are Zenodo-record-specific."""
    params = {"q": query, "size": min(25, max(1, limit))}
    if sort == "Newest first":
        params["sort"] = "mostrecent"
    response = SESSION.get("https://zenodo.org/api/records", params=params, timeout=(2, 6))
    response.raise_for_status()
    hits = ((response.json().get("hits") or {}).get("hits") or [])
    papers = []
    for record in hits:
        metadata = record.get("metadata") or {}
        resource = metadata.get("resource_type") or {}
        resource_label = resource.get("title") or resource.get("type") or "Research output"
        creators = metadata.get("creators") or []
        authors = [c.get("name") or "" for c in creators if isinstance(c, dict)]
        files = record.get("files") or []
        pdf_url = ""
        for file_item in files:
            if not isinstance(file_item, dict):
                continue
            mimetype = str(file_item.get("mimetype") or file_item.get("type") or "").lower()
            file_key = str(file_item.get("key") or "").lower()
            if "pdf" in mimetype or file_key.endswith(".pdf"):
                links = file_item.get("links") or {}
                pdf_url = links.get("self") or links.get("download") or ""
                if pdf_url:
                    break
        links = record.get("links") or {}
        doi = metadata.get("doi") or record.get("doi") or ""
        url = links.get("html") or (f"https://doi.org/{doi}" if doi else "")
        stats = record.get("stats") or {}
        access_right = str(metadata.get("access_right") or "").lower()
        paper = _canonical_paper(
            title=metadata.get("title"), authors=authors,
            abstract=metadata.get("description"), published=metadata.get("publication_date"),
            url=url, pdf_url=pdf_url, doi=doi,
            categories=[resource_label], work_type=resource_label,
            source="Zenodo", source_name="Zenodo repository",
            download_count=stats.get("downloads"), view_count=stats.get("views"),
            is_open_access=(access_right == "open"), full_text_available=bool(pdf_url),
        )
        if paper:
            papers.append(paper)
    return papers


def search_eric(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search the US Department of Education ERIC public JSON API."""
    search_term = query
    if field == "Title":
        search_term = f'title:"{query}"'
    elif field == "Author":
        search_term = f'author:"{query}"'
    elif field == "Abstract":
        search_term = f'description:"{query}"'
    params = {"search": search_term, "rows": min(200, limit), "format": "json", "start": 0}
    response = SESSION.get("https://api.ies.ed.gov/eric/", params=params, timeout=(2, 6))
    response.raise_for_status()
    docs = ((response.json().get("response") or {}).get("docs") or [])
    papers = []
    for item in docs:
        authors_value = item.get("author") or []
        if isinstance(authors_value, str):
            authors_value = [authors_value]
        authors = [str(a) for a in authors_value]
        url = item.get("url") or (f"https://eric.ed.gov/?id={item.get('id')}" if item.get("id") else "")
        peer_reviewed = str(item.get("peerreviewed") or "").lower() in {"true", "yes", "1"}
        paper = _canonical_paper(
            title=item.get("title"), authors=authors, abstract=item.get("description"),
            published=item.get("publicationdateyear") or item.get("publicationdate"),
            url=url, categories=item.get("subject") or [],
            work_type="Peer-reviewed education research" if peer_reviewed else "Education research record",
            source="ERIC", source_name=item.get("source"),
        )
        if paper:
            papers.append(paper)
    return papers


def search_core(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    """Search CORE's public API; free API key is issued on registration."""
    if not CORE_API_KEY:
        return []
    params = {"q": query, "limit": min(100, max(1, limit))}
    headers = {"Authorization": f"Bearer {CORE_API_KEY}", "Accept": "application/json"}
    response = SESSION.get("https://api.core.ac.uk/v3/search/outputs", params=params, headers=headers, timeout=(2, 6))
    response.raise_for_status()
    items = response.json().get("results") or []
    papers = []
    for item in items:
        authors_data = item.get("authors") or []
        authors = [a.get("name") or "" for a in authors_data if isinstance(a, dict)]
        pdf = item.get("downloadUrl") or ""
        if not pdf:
            urls = item.get("sourceFulltextUrls") or []
            pdf = next((u for u in urls if str(u).lower().endswith(".pdf")), "")
        doi = item.get("doi") or ""
        paper = _canonical_paper(
            title=item.get("title"), authors=authors, abstract=item.get("abstract"),
            published=item.get("yearPublished"), url=item.get("downloadUrl") or (f"https://doi.org/{doi}" if doi else item.get("id")),
            pdf_url=pdf, doi=doi, work_type="Open-access research output", source="CORE",
            source_name=item.get("publisher"), is_open_access=bool(pdf), full_text_available=bool(pdf),
        )
        if paper:
            papers.append(paper)
    return papers

def _scopus_query(query: str, field: str) -> str:
    clean = query.replace('"', ' ').strip()
    field_code = {"Title": "TITLE", "Author": "AUTH", "Abstract": "ABS"}.get(field, "TITLE-ABS-KEY")
    return f'{field_code}("{clean}")'


def search_scopus(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    if not SCOPUS_API_KEY:
        return []
    headers = {"X-ELS-APIKey": SCOPUS_API_KEY, "Accept": "application/json"}
    if SCOPUS_INST_TOKEN:
        headers["X-ELS-Insttoken"] = SCOPUS_INST_TOKEN
    params = {"query": _scopus_query(query, field), "count": limit, "start": 0, "view": "STANDARD"}
    if sort == "Newest first":
        params["sort"] = "-coverDate"
    response = SESSION.get("https://api.elsevier.com/content/search/scopus", params=params, headers=headers, timeout=(3, 7))
    response.raise_for_status()
    entries = ((response.json().get("search-results") or {}).get("entry") or [])
    papers = []
    for item in entries:
        authors_value = item.get("author") or []
        if isinstance(authors_value, dict):
            authors_value = [authors_value]
        authors = [a.get("authname", "") for a in authors_value if isinstance(a, dict)]
        if not authors and item.get("dc:creator"):
            authors = [str(item.get("dc:creator"))]
        doi = item.get("prism:doi", "")
        identifier = str(item.get("dc:identifier") or "")
        eid = identifier.split(":", 1)[-1] if identifier.startswith("SCOPUS_ID:") else ""
        url = f"https://www.scopus.com/record/display.uri?eid={quote_plus(eid)}" if eid else ("https://doi.org/" + doi if doi else "")
        links = item.get("link") or []
        if isinstance(links, dict):
            links = [links]
        if not url:
            url = next((v.get("@href", "") for v in links if isinstance(v, dict) and v.get("@ref") == "scopus"), "")
        paper = _canonical_paper(
            title=item.get("dc:title"), authors=authors,
            abstract=item.get("dc:description"), published=item.get("prism:coverDate"),
            url=url, doi=doi,
            categories=[item.get("subtypeDescription", "")] if item.get("subtypeDescription") else [],
            work_type=item.get("subtypeDescription") or item.get("prism:aggregationType"),
            source="Scopus", source_name=item.get("prism:publicationName"),
            citation_count=item.get("citedby-count"),
        )
        if paper:
            papers.append(paper)
    return papers


def _first_nonempty(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return ""


def _wos_records(payload: Any) -> list[dict[str, Any]]:
    """Handle Web of Science Starter/Expanded response envelopes."""
    if not isinstance(payload, dict):
        return []
    candidates = [payload.get("hits"), payload.get("documents"), payload.get("records")]
    data = payload.get("data")
    if isinstance(data, dict):
        candidates.extend([data.get("hits"), data.get("documents"), data.get("records")])
        recs = data.get("records")
        if isinstance(recs, dict):
            candidates.append(recs.get("records"))
    for candidate in candidates:
        if isinstance(candidate, list):
            return [row for row in candidate if isinstance(row, dict)]
        if isinstance(candidate, dict):
            inner = candidate.get("records") or candidate.get("record")
            if isinstance(inner, list):
                return [row for row in inner if isinstance(row, dict)]
    return []


def _wos_title(record: dict[str, Any]) -> str:
    direct = _first_nonempty(record.get("title"), record.get("Title"), record.get("TI"))
    if isinstance(direct, dict):
        direct = _first_nonempty(direct.get("value"), direct.get("content"), direct.get("text"))
    if isinstance(direct, list):
        direct = _first_nonempty(*(direct if len(direct) < 6 else direct[:5]))
        if isinstance(direct, dict):
            direct = _first_nonempty(direct.get("value"), direct.get("content"), direct.get("text"))
    if direct:
        return str(direct)
    summary = ((record.get("static_data") or {}).get("summary") or {})
    titles = summary.get("titles") or {}
    values = titles.get("title") or [] if isinstance(titles, dict) else []
    if isinstance(values, dict):
        values = [values]
    for value in values:
        if isinstance(value, dict) and value.get("type") in ("item", "source"):
            return str(value.get("content") or "")
    return ""


def search_web_of_science(query: str, field: str, sort: str, limit: int) -> list[dict[str, Any]]:
    if not WOS_API_KEY:
        return []
    # Web of Science Starter API: documented /documents endpoint and X-ApiKey auth.
    clean = query.replace('"', ' ').strip()
    field_code = {"Title": "TI", "Author": "AU", "Abstract": "TS"}.get(field, "TS")
    q = f'{field_code}=("{clean}")'
    params = {"q": q, "db": WOS_DATABASE_ID, "limit": min(50, limit), "page": 1}
    if sort == "Newest first":
        params["sortField"] = "PY+D"
    else:
        params["sortField"] = "RS+D"
    response = SESSION.get(
        "https://api.clarivate.com/apis/wos-starter/v1/documents",
        params=params, headers={"X-ApiKey": WOS_API_KEY, "Accept": "application/json"}, timeout=(3, 7),
    )
    response.raise_for_status()
    payload = response.json()
    papers = []
    for item in _wos_records(payload):
        title = _wos_title(item)
        static = item.get("static_data") or {}
        summary = static.get("summary") or {}
        names = (summary.get("names") or {}).get("name") or []
        if isinstance(names, dict):
            names = [names]
        authors = []
        for author in names:
            if isinstance(author, dict):
                name = author.get("display_name") or " ".join(x for x in [author.get("first_name"), author.get("last_name")] if x)
                if name:
                    authors.append(name)
        authors = authors or item.get("authors") or []
        pub_info = summary.get("pub_info") or {}
        year = _first_nonempty(item.get("publicationDate"), item.get("publication_date"), item.get("year"), pub_info.get("pubyear"))
        identifiers = item.get("identifiers") or {}
        doi = _first_nonempty(item.get("doi"), item.get("DOI"), identifiers.get("doi"))
        uid = _first_nonempty(item.get("uid"), item.get("UID"), item.get("accession_number"))
        links = item.get("links") or {}
        wos_url = _first_nonempty(item.get("wos_url"), item.get("url"), links.get("record"), links.get("web_of_science")) if isinstance(links, dict) else _first_nonempty(item.get("wos_url"), item.get("url"))
        if not wos_url and uid:
            wos_url = "https://www.webofscience.com/wos/woscc/full-record/" + quote_plus(str(uid))
        source_obj = summary.get("titles") or {}
        source_values = source_obj.get("title") or [] if isinstance(source_obj, dict) else []
        source_name = ""
        if isinstance(source_values, dict):
            source_values = [source_values]
        for source_item in source_values:
            if isinstance(source_item, dict) and source_item.get("type") == "source":
                source_name = source_item.get("content", "")
                break
        abstract = item.get("abstract") or ""
        if not abstract:
            full = static.get("fullrecord_metadata") or {}
            abstracts = full.get("abstracts") or {}
            abstract_obj = abstracts.get("abstract") or {}
            abstract_text = abstract_obj.get("abstract_text") or {}
            paragraphs = abstract_text.get("p") or []
            if isinstance(paragraphs, str):
                paragraphs = [paragraphs]
            abstract = " ".join(str(x) for x in paragraphs)
        paper = _canonical_paper(
            title=title, authors=authors, abstract=abstract, published=year,
            url=wos_url or ("https://doi.org/" + str(doi) if doi else ""), doi=doi,
            categories=item.get("keywords") or [], work_type=item.get("documentType") or "Article",
            source="Web of Science", source_name=source_name,
            citation_count=item.get("timesCited") or item.get("times_cited"),
        )
        if paper:
            papers.append(paper)
    return papers


PROVIDER_SEARCHERS = {
    "openalex": lambda q, f, s, n: parse_openalex(request_openalex(openalex_search_params(q, f, s, n))),
    "semantic_scholar": search_semantic_scholar,
    "crossref": search_crossref,
    "arxiv": search_arxiv,
    "europe_pmc": search_europe_pmc,
    "openaire": search_openaire,
    "datacite": search_datacite,
    "dblp": search_dblp,
    "pubmed": search_pubmed,
    "zenodo": search_zenodo,
    "eric": search_eric,
    "core": search_core,
    "scopus": search_scopus,
    "web_of_science": search_web_of_science,
}


def _paper_dedupe_key(paper: dict[str, Any]) -> str:
    doi = re.sub(r"[^a-z0-9]", "", str(paper.get("doi") or "").lower())
    if doi:
        return "doi:" + doi
    title = re.sub(r"[^a-z0-9]+", " ", str(paper.get("title") or "").lower()).strip()
    year = str(paper.get("published") or "")[:4]
    return "title:" + title + "|" + year


def merge_papers(papers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge duplicate records across databases without discarding provenance."""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for paper in papers:
        key = _paper_dedupe_key(paper)
        if key == "title:|":
            key = "title:" + str(len(order))
        if key not in merged:
            item = dict(paper)
            item["sources"] = list(dict.fromkeys(paper.get("sources") or [paper.get("source", "Unknown")]))
            merged[key] = item
            order.append(key)
            continue
        target = merged[key]
        target["sources"] = list(dict.fromkeys((target.get("sources") or []) + (paper.get("sources") or [paper.get("source", "Unknown")])))
        for field in ("abstract", "pdf_url", "landing_url", "url", "source_name", "doi", "doi_url", "published", "work_type"):
            if not target.get(field) and paper.get(field):
                target[field] = paper[field]
        target["authors"] = list(dict.fromkeys((target.get("authors") or []) + (paper.get("authors") or [])))[:100]
        target["categories"] = list(dict.fromkeys((target.get("categories") or []) + (paper.get("categories") or [])))[:12]
        citation_candidates = [(p.get("citation_count"), p.get("source")) for p in (target, paper) if isinstance(p.get("citation_count"), int)]
        if citation_candidates:
            best_citations, best_citation_source = max(citation_candidates, key=lambda item: item[0])
            target["citation_count"] = best_citations
            target["citation_count_source"] = best_citation_source
        else:
            target["citation_count"] = None
            target["citation_count_source"] = None
        for metric in ("download_count", "view_count"):
            metric_candidates = [
                (p.get(metric), p.get("source"))
                for p in (target, paper)
                if isinstance(p.get(metric), int) and not isinstance(p.get(metric), bool)
            ]
            if metric_candidates:
                best_value, best_source = max(metric_candidates, key=lambda item: item[0])
                target[metric] = best_value
                target[f"{metric}_source"] = best_source
            else:
                target[metric] = None
                target[f"{metric}_source"] = None
        oa_values = [p.get("is_open_access") for p in (target, paper) if p.get("is_open_access") is not None]
        target["is_open_access"] = (any(bool(value) for value in oa_values) if oa_values else None)
        target["full_text_available"] = bool(target.get("pdf_url") or paper.get("pdf_url"))
    return [merged[key] for key in order]


def external_search_links(query: str) -> dict[str, str]:
    encoded = quote_plus(query)
    return {
        "google_scholar": f"https://scholar.google.com/scholar?q={encoded}",
        "scopus": f"https://www.scopus.com/results/results.uri?sort=plf-f&src=s&st1={encoded}",
        "web_of_science": "https://www.webofscience.com/wos/woscc/basic-search",
    }


def default_search_sources() -> list[str]:
    """Use all public API sources automatically; add licensed sources only when configured."""
    sources = [
        "openalex", "semantic_scholar", "crossref", "arxiv", "europe_pmc",
        "openaire", "datacite", "dblp", "pubmed", "zenodo", "eric",
    ]
    if CORE_API_KEY:
        sources.append("core")
    if SCOPUS_API_KEY:
        sources.append("scopus")
    if WOS_API_KEY:
        sources.append("web_of_science")
    return sources


def _balanced_result_order(per_source: dict[str, list[dict[str, Any]]],
                           merged: list[dict[str, Any]],
                           source_order: list[str],
                           limit: int) -> list[dict[str, Any]]:
    """Interleave source-ranked lists so one large provider cannot crowd out all others."""
    merged_by_key = {_paper_dedupe_key(paper): paper for paper in merged}
    weights = {
        "openalex": 4,
        "semantic_scholar": 3,
        "arxiv": 2,
        "scopus": 2,
        "web_of_science": 2,
        "crossref": 1,
        "europe_pmc": 1,
        "openaire": 2,
        "datacite": 1,
        "dblp": 2,
        "pubmed": 1,
        "zenodo": 1,
        "eric": 1,
        "core": 1,
    }
    schedule: list[str] = []
    for source in source_order:
        schedule.extend([source] * weights.get(source, 1))
    if not schedule:
        return merged[:limit]

    buckets: dict[str, list[str]] = {}
    for source in source_order:
        keys: list[str] = []
        seen: set[str] = set()
        for paper in per_source.get(source, []):
            key = _paper_dedupe_key(paper)
            if key in merged_by_key and key not in seen:
                seen.add(key)
                keys.append(key)
        buckets[source] = keys

    positions = {source: 0 for source in source_order}
    selected: list[dict[str, Any]] = []
    selected_keys: set[str] = set()
    while len(selected) < limit:
        progressed = False
        for source in schedule:
            bucket = buckets.get(source, [])
            pos = positions.get(source, 0)
            while pos < len(bucket) and bucket[pos] in selected_keys:
                pos += 1
            positions[source] = pos
            if pos < len(bucket):
                key = bucket[pos]
                positions[source] = pos + 1
                if key not in selected_keys:
                    selected_keys.add(key)
                    selected.append(merged_by_key[key])
                    progressed = True
                    if len(selected) >= limit:
                        break
        if not progressed:
            break
    if len(selected) < limit:
        for paper in merged:
            key = _paper_dedupe_key(paper)
            if key not in selected_keys:
                selected_keys.add(key)
                selected.append(paper)
                if len(selected) >= limit:
                    break
    return selected[:limit]



def _work_type_matches(paper: dict[str, Any], requested_type: str) -> bool:
    if requested_type == "All types":
        return True
    raw = (str(paper.get("work_type") or "") + " " + str(paper.get("source") or "")).lower()
    if requested_type == "Journal article":
        return ("journal" in raw or "article" in raw) and not any(x in raw for x in ("preprint", "review", "book"))
    if requested_type == "Conference paper":
        return "conference" in raw or "proceedings" in raw
    if requested_type == "Preprint":
        return "preprint" in raw or str(paper.get("source")) in {"arXiv", "bioRxiv", "medRxiv"}
    if requested_type == "Review":
        return "review" in raw
    if requested_type == "Book":
        return "book" in raw or "chapter" in raw
    if requested_type == "Dataset":
        return "dataset" in raw or "data set" in raw
    return True


def apply_search_filters(papers: list[dict[str, Any]], filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    filters = filters or {}
    year_from, year_to = filters.get("year_from"), filters.get("year_to")
    access = filters.get("access", "Any access")
    work_type = filters.get("work_type", "All types")
    result = []
    for paper in papers:
        year = paper_year(paper)
        if year_from is not None and (year is None or year < year_from):
            continue
        if year_to is not None and (year is None or year > year_to):
            continue
        if not _work_type_matches(paper, work_type):
            continue
        if access == "Open access only" and not bool(paper.get("is_open_access")):
            continue
        if access == "PDF available" and not bool(paper.get("pdf_url")):
            continue
        result.append(paper)
    return result


def _sort_research_results(papers: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    if sort == "Newest first":
        return sorted(papers, key=lambda p: str(p.get("published") or "0000"), reverse=True)
    if sort == "Most downloaded":
        return sorted(papers, key=lambda p: (p.get("download_count") is not None, int(p.get("download_count") or 0), str(p.get("published") or "0000")), reverse=True)
    if sort == "Most viewed":
        return sorted(papers, key=lambda p: (p.get("view_count") is not None, int(p.get("view_count") or 0), str(p.get("published") or "0000")), reverse=True)
    if sort == "Open access first":
        return sorted(papers, key=lambda p: (bool(p.get("is_open_access")), bool(p.get("pdf_url")), str(p.get("published") or "0000")), reverse=True)
    return papers

def federated_search(query: str, field: str, sort: str, limit: int, sources: list[str] | None = None, filters: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], dict[str, int], list[str], int]:
    requested = sources if sources is not None else default_search_sources()
    selected = [source for source in API_SOURCE_IDS if source in set(requested)]
    not_configured: list[str] = []
    runnable: list[str] = []
    for source in selected:
        if source == "scopus" and not SCOPUS_API_KEY:
            not_configured.append("Scopus")
        elif source == "web_of_science" and not WOS_API_KEY:
            not_configured.append("Web of Science")
        elif source == "core" and not CORE_API_KEY:
            not_configured.append("CORE")
        else:
            runnable.append(source)
    if not runnable:
        return [], {}, not_configured, 0

    # Keep the requested limit as the final total, not a per-provider multiplier.
    # A modest per-provider fetch gives the merge enough candidates without flooding the UI.
    per_source_limit = min(max(limit, 15), 50)
    filters = filters or {}
    filter_key = tuple(sorted((k, v) for k, v in filters.items() if v not in (None, "")))
    cache_key = (query.casefold(), field, sort, limit, tuple(runnable), filter_key)
    now = time.monotonic()
    with SEARCH_CACHE_LOCK:
        cached = SEARCH_CACHE.get(cache_key)
        if cached and (now - cached[0]) <= SEARCH_CACHE_TTL_SECONDS:
            SEARCH_CACHE.move_to_end(cache_key)
            return deepcopy(cached[1])
        if cached:
            SEARCH_CACHE.pop(cache_key, None)

    per_source: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []
    executor = ThreadPoolExecutor(max_workers=min(13, len(runnable)))
    futures = {
        executor.submit(PROVIDER_SEARCHERS[source], query, field, sort, per_source_limit): source
        for source in runnable
    }
    try:
        done, pending = wait(futures, timeout=10.0)
        for future in done:
            source = futures[future]
            try:
                rows = future.result()
                per_source[source] = rows[:per_source_limit]
            except Exception as exc:
                log.warning("Scholarly source %s failed: %s", source, type(exc).__name__)
                errors.append(SOURCE_LABELS[source])
        for future in pending:
            source = futures[future]
            future.cancel()
            errors.append(SOURCE_LABELS[source])
    finally:
        # Do not let a slow or unavailable upstream hold the user-facing response open.
        executor.shutdown(wait=False, cancel_futures=True)

    ordered: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for source in runnable:
        rows = per_source.get(source, [])
        counts[SOURCE_LABELS[source]] = len(rows)
        ordered.extend(rows)
    unique = merge_papers(ordered)
    unique = apply_search_filters(unique, filters)
    if sort == "Most relevant":
        allowed = {_paper_dedupe_key(p) for p in unique}
        filtered_per_source = {
            source: [p for p in rows if _paper_dedupe_key(p) in allowed]
            for source, rows in per_source.items()
        }
        final_rows = _balanced_result_order(filtered_per_source, unique, runnable, limit)
    else:
        final_rows = _sort_research_results(unique, sort)[:limit]

    result = (final_rows, counts, not_configured + errors, len(ordered) - len(unique))
    with SEARCH_CACHE_LOCK:
        SEARCH_CACHE[cache_key] = (time.monotonic(), deepcopy(result))
        SEARCH_CACHE.move_to_end(cache_key)
        while len(SEARCH_CACHE) > SEARCH_CACHE_MAX_ENTRIES:
            SEARCH_CACHE.popitem(last=False)
    return result


def paper_year(paper: dict[str, Any]) -> int | None:
    try:
        return int(str(paper.get("published", ""))[:4])
    except (TypeError, ValueError):
        return None


def analytics_for(papers: list[dict[str, Any]]) -> dict[str, Any]:
    years = [year for paper in papers if (year := paper_year(paper)) is not None]
    authors = {str(author) for paper in papers for author in paper.get("authors", []) if author}
    categories = Counter(
        str(category)
        for paper in papers
        for category in paper.get("categories", [])
        if category
    )
    tokens: list[str] = []
    for paper in papers:
        text = f"{paper.get('title', '')} {paper.get('abstract', '')}".lower()
        tokens.extend(re.findall(r"[a-zA-Z][a-zA-Z-]{2,}", text))
    term_counts = Counter(token for token in tokens if token not in STOPWORDS and not token.isdigit())
    total_categories = sum(categories.values())
    entropy = (
        -sum((count / total_categories) * math.log2(count / total_categories) for count in categories.values())
        if total_categories else 0.0
    )
    return {
        "papers_in_result_set": len(papers),
        "year_range": f"{min(years)}–{max(years)}" if years else "Not available",
        "distinct_authors": len(authors),
        "category_entropy_bits": round(entropy, 2),
        "frequent_terms": [{"term": word, "count": count} for word, count in term_counts.most_common(12)],
        "frequent_topics": [{"topic": topic, "count": count} for topic, count in categories.most_common(8)],
        "interpretation": "Descriptive statistics only. These metrics do not measure scientific quality, novelty, causation, or consensus.",
    }


def connect_database():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured.")
    if psycopg is None:
        raise RuntimeError("The PostgreSQL driver is not installed.")
    return psycopg.connect(DATABASE_URL, connect_timeout=8)


def ensure_database_tables(cursor) -> None:
    # Additive-only schema, kept compatible with the original Render app.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS research_searches (
            id BIGSERIAL PRIMARY KEY,
            query TEXT NOT NULL,
            field TEXT NOT NULL DEFAULT 'All fields',
            result_count INTEGER NOT NULL DEFAULT 0,
            elapsed_ms INTEGER NOT NULL DEFAULT 0,
            searched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS research_bookmarks (
            id BIGSERIAL PRIMARY KEY,
            arxiv_url TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            authors TEXT NOT NULL DEFAULT '',
            published TEXT NOT NULL DEFAULT '',
            saved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)


def save_search(query: str, field: str, count: int, elapsed_ms: int) -> None:
    if not DATABASE_URL or psycopg is None:
        return
    try:
        with connect_database() as connection:
            with connection.cursor() as cursor:
                ensure_database_tables(cursor)
                cursor.execute(
                    "INSERT INTO research_searches(query, field, result_count, elapsed_ms) VALUES (%s, %s, %s, %s)",
                    (query[:MAX_QUERY_CHARS], field[:40], count, max(0, elapsed_ms)),
                )
    except Exception:
        # Search results should remain available when optional persistence is down.
        log.exception("Search succeeded but search history could not be saved")


@app.get("/", include_in_schema=False)
def homepage():
    return FileResponse(BASE_DIR / "index.html", media_type="text/html")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "application": APP_NAME,
        "version": APP_VERSION,
        "database_configured": bool(DATABASE_URL),
        "ai_synthesis_enabled": bool(ENABLE_PUBLIC_AI_SYNTHESIS and OPENAI_API_KEY),
    }


@app.post("/api/search")
def search(body: SearchRequest):
    started = time.perf_counter()
    query = normalize_query(body.query)
    if not query:
        raise HTTPException(status_code=422, detail="Enter a topic to start your research.")

    selected = body.sources if body.sources is not None else default_search_sources()

    try:
        papers, source_counts, not_ready, duplicates_removed = federated_search(
            query, body.field, body.sort, body.limit, selected,
            filters={
                "year_from": body.year_from,
                "year_to": body.year_to,
                "work_type": body.work_type,
                "access": body.access,
            },
        )
    except Exception as exc:
        log.exception("Federated scholarly search failed")
        raise HTTPException(status_code=502, detail="The research search could not be completed. Please retry.") from exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    save_search(query, body.field, len(papers), elapsed_ms)
    return {
        "ok": True,
        "query": query,
        "field": body.field,
        "sort": body.sort,
        "filters": {
            "year_from": body.year_from, "year_to": body.year_to,
            "work_type": body.work_type, "access": body.access,
        },
        "status": f"Found {len(papers)} research paper(s).",
        "elapsed_ms": elapsed_ms,
        "papers": papers,
        "analytics": analytics_for(papers),
        # Provider provenance remains in each record for citation/export integrity,
        # but is deliberately not exposed as source-status UI labels.
        "duplicates_merged": duplicates_removed,
    }


@app.post("/api/compare")
def compare(body: CompareRequest):
    selected = body.papers
    return {
        "ok": True,
        "papers": [
            {
                "title": p.title,
                "authors": p.author_text,
                "published": p.published or "—",
                "categories": p.categories,
                "doi": p.doi,
                "url": safe_external_url(p.url),
                "sources": p.sources or ([p.source] if p.source else []),
                "citation_count": p.citation_count,
                "download_count": p.download_count,
                "view_count": p.view_count,
            }
            for p in selected
        ],
    }


@app.post("/api/bookmarks/add")
def add_bookmarks(body: MultiPaperRequest):
    if not DATABASE_URL or psycopg is None:
        raise HTTPException(
            status_code=503,
            detail="Saved library requires a PostgreSQL database. Add DATABASE_URL in Vercel Environment Variables first.",
        )
    try:
        inserted = 0
        with connect_database() as connection:
            with connection.cursor() as cursor:
                ensure_database_tables(cursor)
                for paper in body.papers:
                    cursor.execute(
                        """INSERT INTO research_bookmarks(arxiv_url, title, authors, published)
                           VALUES (%s, %s, %s, %s) ON CONFLICT (arxiv_url) DO NOTHING""",
                        (safe_external_url(paper.url), paper.title, paper.author_text, paper.published[:40]),
                    )
                    inserted += cursor.rowcount
        return {"ok": True, "saved": inserted, "message": f"Saved {inserted} new paper(s) to your library."}
    except Exception as exc:
        log.exception("Bookmark save failed")
        raise HTTPException(status_code=503, detail="Could not save papers. Check your Vercel database configuration.") from exc


@app.get("/api/bookmarks")
def get_bookmarks(limit: int = 100):
    limit = max(1, min(limit, 100))
    if not DATABASE_URL or psycopg is None:
        raise HTTPException(status_code=503, detail="Saved library requires DATABASE_URL to be configured.")
    try:
        with connect_database() as connection:
            with connection.cursor() as cursor:
                ensure_database_tables(cursor)
                cursor.execute(
                    "SELECT title, authors, published, arxiv_url, saved_at FROM research_bookmarks ORDER BY saved_at DESC LIMIT %s",
                    (limit,),
                )
                rows = cursor.fetchall()
        return {
            "ok": True,
            "papers": [
                {"title": row[0], "authors": row[1], "published": row[2], "url": safe_external_url(row[3]), "saved_at": row[4].isoformat() if row[4] else None}
                for row in rows
            ],
        }
    except Exception as exc:
        log.exception("Bookmark load failed")
        raise HTTPException(status_code=503, detail="Could not load the saved library. Verify DATABASE_URL.") from exc


@app.get("/api/history")
def get_history(limit: int = 25):
    limit = max(1, min(limit, 100))
    if not DATABASE_URL or psycopg is None:
        raise HTTPException(status_code=503, detail="Search history requires DATABASE_URL to be configured.")
    try:
        with connect_database() as connection:
            with connection.cursor() as cursor:
                ensure_database_tables(cursor)
                cursor.execute(
                    """SELECT query, field, result_count, elapsed_ms,
                       to_char(searched_at AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI') || ' UTC'
                       FROM research_searches ORDER BY searched_at DESC LIMIT %s""",
                    (limit,),
                )
                rows = cursor.fetchall()
        return {
            "ok": True,
            "searches": [
                {"query": row[0], "field": row[1], "result_count": row[2], "elapsed_ms": row[3], "searched_at": row[4]}
                for row in rows
            ],
        }
    except Exception as exc:
        log.exception("Search history load failed")
        raise HTTPException(status_code=503, detail="Could not load search history. Verify DATABASE_URL.") from exc


@app.get("/api/database-health")
def database_health():
    if not DATABASE_URL or psycopg is None:
        return {"ok": False, "configured": False, "message": "DATABASE_URL is not configured. Search and exports still work; library and history need PostgreSQL."}
    try:
        with connect_database() as connection:
            with connection.cursor() as cursor:
                ensure_database_tables(cursor)
                cursor.execute("SELECT current_timestamp")
                server_time = cursor.fetchone()[0]
                cursor.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")
                table_count = cursor.fetchone()[0]
        return {"ok": True, "configured": True, "public_table_count": table_count, "server_time_utc": server_time.isoformat()}
    except Exception:
        log.exception("Database health check failed")
        return {"ok": False, "configured": True, "message": "Database connection failed. Check DATABASE_URL in Vercel settings; do not expose its value."}


@app.get("/api/source-health")
def source_health():
    started = time.perf_counter()
    try:
        payload = request_openalex({"search": "machine learning", "per-page": 1, "select": "id,display_name"})
        count = len(payload.get("results", []))
        elapsed = int((time.perf_counter() - started) * 1000)
        return {"ok": True, "provider": "OpenAlex", "reachable": True, "test_records": count, "response_ms": elapsed}
    except Exception as exc:
        log.exception("OpenAlex health check failed")
        return {"ok": False, "provider": "OpenAlex", "reachable": False, "message": f"Connection test failed ({type(exc).__name__})."}


@app.post("/api/ai-synthesis")
def ai_synthesis(body: SynthesisRequest):
    if not ENABLE_PUBLIC_AI_SYNTHESIS or not OPENAI_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="AI synthesis is currently disabled. It can be enabled by setting OPENAI_API_KEY and ENABLE_PUBLIC_AI_SYNTHESIS=true in Vercel. This feature may incur API charges.",
        )
    bounded_sources = []
    for paper in body.papers[:MAX_SYNTHESIS_PAPERS]:
        bounded_sources.append(
            f"TITLE: {paper.title[:1000]}\n"
            f"ABSTRACT: {paper.abstract[:MAX_SYNTHESIS_ABSTRACT_CHARS]}\n"
            f"SOURCE: {safe_external_url(paper.url)}"
        )
    input_text = (
        "You are a careful research assistant. Summarize only evidence in the supplied paper titles and abstracts. "
        "Do not invent methods, results, citations, or consensus. Clearly label uncertainty and missing details. "
        "Use sections: Common themes, Differences, Evidence limitations, Follow-up questions. "
        "Cite claims inline using the supplied source URLs. If abstracts do not support a claim, say so.\n\n"
        f"User research topic: {normalize_query(body.query)}\n\nPapers:\n" + "\n\n".join(bounded_sources)
    )
    try:
        response = SESSION.post(
            "https://api.openai.com/v1/responses",
            headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
            json={"model": OPENAI_MODEL, "input": input_text, "max_output_tokens": 900},
            timeout=(8, 45),
        )
        response.raise_for_status()
        data = response.json()
        text = str(data.get("output_text") or "").strip()
        if not text:
            pieces = []
            for item in data.get("output", []):
                for content in item.get("content", []) if isinstance(item, dict) else []:
                    if isinstance(content, dict) and content.get("type") == "output_text":
                        pieces.append(str(content.get("text", "")))
            text = "\n".join(pieces).strip()
        if not text:
            raise RuntimeError("The AI provider returned an empty response.")
        return {"ok": True, "text": text, "model": OPENAI_MODEL}
    except requests.Timeout as exc:
        log.exception("AI synthesis timed out")
        raise HTTPException(status_code=504, detail="AI synthesis timed out. The research search results are still available.") from exc
    except requests.RequestException as exc:
        log.exception("AI synthesis request failed")
        raise HTTPException(status_code=502, detail="AI synthesis provider request failed. Check provider settings and usage limits.") from exc
    except Exception as exc:
        log.exception("AI synthesis response could not be processed")
        raise HTTPException(status_code=502, detail="AI synthesis could not be completed.") from exc


def _export_content(format_name: str, papers: list[PaperInput]) -> tuple[str, str, str]:
    fmt = format_name.lower()
    if fmt == "csv":
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=["title", "authors", "published", "updated", "categories", "abstract", "doi", "url", "sources", "pdf_url", "citation_count", "citation_count_source", "download_count", "download_count_source", "view_count", "view_count_source", "is_open_access"])
        writer.writeheader()
        for paper in papers:
            writer.writerow({
                "title": paper.title,
                "authors": paper.author_text,
                "published": paper.published,
                "updated": paper.updated,
                "categories": "; ".join(paper.categories),
                "abstract": paper.abstract,
                "doi": paper.doi,
                "url": safe_external_url(paper.url),
                "sources": "; ".join(paper.sources or ([paper.source] if paper.source else [])),
                "pdf_url": safe_external_url(paper.pdf_url),
                "citation_count": paper.citation_count,
                "citation_count_source": paper.citation_count_source,
                "download_count": paper.download_count,
                "download_count_source": paper.download_count_source,
                "view_count": paper.view_count,
                "view_count_source": paper.view_count_source,
                "is_open_access": paper.is_open_access,
            })
        return stream.getvalue(), "text/csv; charset=utf-8", "research-papers.csv"
    if fmt == "json":
        data = [{
            "title": p.title, "authors": p.authors, "abstract": p.abstract,
            "published": p.published, "updated": p.updated, "categories": p.categories,
            "doi": p.doi, "url": safe_external_url(p.url), "pdf_url": safe_external_url(p.pdf_url),
            "source": p.source, "sources": p.sources, "citation_count": p.citation_count,
            "citation_count_source": p.citation_count_source,
            "download_count": p.download_count, "download_count_source": p.download_count_source,
            "view_count": p.view_count, "view_count_source": p.view_count_source,
            "is_open_access": p.is_open_access,
        } for p in papers]
        return json.dumps(data, ensure_ascii=False, indent=2), "application/json; charset=utf-8", "research-papers.json"
    if fmt == "bibtex":
        entries = []
        for index, paper in enumerate(papers, 1):
            raw_id = safe_external_url(paper.url).rstrip("/").split("/")[-1] or str(index)
            key = "research" + re.sub(r"[^A-Za-z0-9:_-]", "", raw_id)
            def escaped(value: str) -> str:
                return str(value or "").replace("\\", r"\textbackslash{}").replace("{", r"\{").replace("}", r"\}").replace("&", r"\&").replace("%", r"\%").replace("_", r"\_")
            year = paper.published[:4] if paper.published else ""
            entries.append(
                f"@misc{{{key},\n  title = {{{escaped(paper.title)}}},\n"
                f"  author = {{{escaped(' and '.join(paper.authors))}}},\n"
                f"  year = {{{year}}},\n"
                f"  note = {{Indexed in: {escaped(', '.join(paper.sources or ([paper.source] if paper.source else [])))}}},\n"
                f"  url = {{{safe_external_url(paper.url)}}}\n}}"
            )
        return "\n\n".join(entries) + "\n", "application/x-bibtex; charset=utf-8", "research-references.bib"
    if fmt == "ris":
        records = []
        for paper in papers:
            lines = ["TY  - JOUR", f"TI  - {paper.title}"]
            lines.extend(f"AU  - {author}" for author in paper.authors)
            if paper.published:
                lines.append(f"PY  - {paper.published[:4]}")
            if paper.doi:
                lines.append(f"DO  - {paper.doi}")
            if paper.abstract:
                lines.append(f"AB  - {paper.abstract.replace(chr(10), ' ')}")
            lines.extend([f"UR  - {safe_external_url(paper.url)}"])
            lines.extend(f"N1  - Indexed in: {source}" for source in (paper.sources or ([paper.source] if paper.source else [])))
            lines.extend(["ER  - ", ""])
            records.append("\n".join(lines))
        return "\n".join(records), "application/x-research-info-systems; charset=utf-8", "research-references.ris"
    raise HTTPException(status_code=404, detail="Unsupported export format. Choose csv, bibtex, ris, or json.")


@app.post("/api/export/{format_name}")
def export_papers(format_name: str, body: MultiPaperRequest):
    if not body.papers:
        raise HTTPException(status_code=422, detail="Search for papers before exporting.")
    content, media_type, filename = _export_content(format_name, body.papers)
    encoded = content.encode("utf-8-sig" if format_name.lower() == "csv" else "utf-8")
    return StreamingResponse(
        iter([encoded]),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    log.exception("Unhandled application error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "An unexpected server error occurred. Please retry."})
