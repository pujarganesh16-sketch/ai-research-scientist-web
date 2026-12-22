"""AI Research Scientist — Vercel-compatible FastAPI application.

This is a focused migration of the active production Gradio workspace:
OpenAlex discovery, descriptive analytics, comparison, optional AI synthesis,
Neon/PostgreSQL bookmarks and search history, source diagnostics, and exports.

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
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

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
APP_VERSION = "4.0.0-vercel-migration"
OPENALEX_API = "https://api.openalex.org/works"
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip() or "gpt-4.1-mini"
ENABLE_PUBLIC_AI_SYNTHESIS = os.getenv("ENABLE_PUBLIC_AI_SYNTHESIS", "false").lower() in {"1", "true", "yes"}
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "").strip()
MAX_QUERY_CHARS = 180
MAX_RESULTS = 30
MAX_ABSTRACT_CHARS = 12_000
MAX_SYNTHESIS_PAPERS = 8
MAX_SYNTHESIS_ABSTRACT_CHARS = 1_800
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
    "User-Agent": f"{APP_NAME}/{APP_VERSION} (academic discovery; contact site administrator)",
    "Accept": "application/json",
})
_RETRY = Retry(
    total=2,
    connect=2,
    read=1,
    status=2,
    backoff_factor=0.35,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=True,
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
    sort: Literal["Most relevant", "Newest first"] = "Most relevant"
    limit: int = Field(default=10, ge=1, le=MAX_RESULTS)


class PaperInput(BaseModel):
    title: str = Field(min_length=1, max_length=2_000)
    authors: list[str] = Field(default_factory=list, max_length=100)
    abstract: str = Field(default="", max_length=MAX_ABSTRACT_CHARS)
    url: str = Field(default="", max_length=2_000)
    published: str = Field(default="", max_length=40)
    updated: str = Field(default="", max_length=40)
    categories: list[str] = Field(default_factory=list, max_length=30)
    doi: str = Field(default="", max_length=300)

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
    return {key: value for key, value in params.items() if value not in (None, "")}


def request_openalex(params: dict[str, Any]) -> dict[str, Any]:
    response = SESSION.get(OPENALEX_API, params=params, timeout=(6, 22))
    response.raise_for_status()
    if len(response.content) > 15_000_000:
        raise RuntimeError("OpenAlex returned an unexpectedly large response.")
    payload = response.json()
    if not isinstance(payload, dict):
        raise RuntimeError("OpenAlex returned an unexpected response format.")
    return payload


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
        "provider": "OpenAlex",
        "database_configured": bool(DATABASE_URL),
        "ai_synthesis_enabled": bool(ENABLE_PUBLIC_AI_SYNTHESIS and OPENAI_API_KEY),
    }


@app.post("/api/search")
def search(body: SearchRequest):
    started = time.perf_counter()
    query = normalize_query(body.query)
    if not query:
        raise HTTPException(status_code=422, detail="Enter a topic to start your research.")
    params = openalex_search_params(query, body.field, body.sort, body.limit)
    try:
        payload = request_openalex(params)
        papers = parse_openalex(payload)
    except requests.Timeout as exc:
        log.warning("OpenAlex search timed out")
        raise HTTPException(status_code=504, detail="OpenAlex timed out. Please wait briefly and retry.") from exc
    except requests.HTTPError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        if status_code == 429:
            message = "OpenAlex is rate-limiting requests. Wait briefly before trying again."
        elif status_code in (401, 403):
            message = "OpenAlex rejected the configured API key. Check OPENALEX_API_KEY in Vercel Environment Variables."
        else:
            message = f"OpenAlex returned HTTP {status_code}. Please retry later."
        raise HTTPException(status_code=502, detail=message) from exc
    except requests.RequestException as exc:
        log.exception("Network error contacting OpenAlex")
        raise HTTPException(status_code=502, detail="Could not reach OpenAlex. Please retry later.") from exc
    except (ValueError, json.JSONDecodeError) as exc:
        log.exception("Could not parse OpenAlex response")
        raise HTTPException(status_code=502, detail="OpenAlex returned data that could not be read.") from exc
    except Exception as exc:
        log.exception("Unexpected search error")
        raise HTTPException(status_code=500, detail="An unexpected research search error occurred.") from exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    save_search(query, body.field, len(papers), elapsed_ms)
    status = (
        f"{len(papers)} papers found · {elapsed_ms / 1000:.1f}s · OpenAlex · {body.field}"
        if papers else "No papers found. Try shorter or broader keywords."
    )
    return {
        "ok": True,
        "query": query,
        "field": body.field,
        "sort": body.sort,
        "status": status,
        "elapsed_ms": elapsed_ms,
        "papers": papers,
        "analytics": analytics_for(papers),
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
        writer = csv.DictWriter(stream, fieldnames=["title", "authors", "published", "updated", "categories", "abstract", "doi", "url"])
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
            })
        return stream.getvalue(), "text/csv; charset=utf-8", "research-papers.csv"
    if fmt == "json":
        data = [{
            "title": p.title, "authors": p.authors, "abstract": p.abstract,
            "published": p.published, "updated": p.updated, "categories": p.categories,
            "doi": p.doi, "url": safe_external_url(p.url), "source": "OpenAlex",
        } for p in papers]
        return json.dumps(data, ensure_ascii=False, indent=2), "application/json; charset=utf-8", "research-papers.json"
    if fmt == "bibtex":
        entries = []
        for index, paper in enumerate(papers, 1):
            raw_id = safe_external_url(paper.url).rstrip("/").split("/")[-1] or str(index)
            key = "openalex" + re.sub(r"[^A-Za-z0-9:_-]", "", raw_id)
            def escaped(value: str) -> str:
                return str(value or "").replace("\\", r"\textbackslash{}").replace("{", r"\{").replace("}", r"\}").replace("&", r"\&").replace("%", r"\%").replace("_", r"\_")
            year = paper.published[:4] if paper.published else ""
            entries.append(
                f"@misc{{{key},\n  title = {{{escaped(paper.title)}}},\n"
                f"  author = {{{escaped(' and '.join(paper.authors))}}},\n"
                f"  year = {{{year}}},\n  howpublished = {{OpenAlex}},\n"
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
            lines.extend([f"UR  - {safe_external_url(paper.url)}", "DB  - OpenAlex", "ER  - ", ""])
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
