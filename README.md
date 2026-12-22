# AI Research Scientist — Expanded Discovery Release

This release expands the existing Vercel FastAPI research application with more public scholarly APIs, a 50-result maximum, and practical filters for publication date/type, access, citations, and reported downloads. The public interface remains provider-neutral: research visitors see one unified workspace, not provider selectors or infrastructure panels. Source provenance is retained in the result records and exports for academic traceability.

## What is included

- Up to **50 final, deduplicated results per search** (50 is a maximum, not a guarantee; results depend on query relevance, provider coverage, rate limits, and availability).
- Automatic concurrent search across public scholarly APIs.
- DOI-first deduplication, then normalized title and year.
- Filters: year range, publication type, open access/PDF availability, minimum citations, and minimum reported downloads.
- Sorting: relevance, newest first, most cited, most downloaded where reported, and open-access-first.
- Citation and download metrics retain the source that reported the chosen value in exported data where available.
- Research analytics, comparison, bookmarks/history (PostgreSQL), AI synthesis (optional), and CSV/BibTeX/RIS/JSON export remain available.

## Research sources

### Automatically queried public APIs

- OpenAlex — broad multidisciplinary scholarly metadata and citation counts.
- Semantic Scholar — academic graph, abstracts and citation metadata (API key optional/recommended for more predictable use).
- Crossref — DOI registration metadata, publisher records, references and citation counts.
- arXiv — scientific preprints, especially mathematics, computer science, physics and related fields.
- Europe PMC — life-sciences literature and available full-text links.
- OpenAIRE Graph — publications and related open-science research outputs (optional token can improve registered access/rate limits).
- DataCite — DOI metadata for research outputs such as datasets, software and publications; not every result is a conventional paper.
- DBLP — computer-science bibliography records.
- PubMed — biomedical literature through NCBI E-utilities (optional NCBI API key increases rate allowance).
- Zenodo — repository records and source-reported usage statistics; includes research outputs beyond articles.
- ERIC — education research records.

### Optional integrations

- CORE — requires a free developer API key. Configure `CORE_API_KEY` to enable.
- Scopus — requires an authorized Elsevier API key and applicable product/institutional entitlement. Configure `SCOPUS_API_KEY`; an institutional token may also be required.
- Web of Science — requires an authorized Clarivate API key and applicable subscription/API plan. Configure `WOS_API_KEY`.
- Google Scholar — external query link only. Google does not offer a public bulk-search API, so this application does not scrape Google Scholar or include its results in federated search.

## Search metrics: important interpretation

- **Most cited** uses citation counts reported by the connected indexes. Counts can differ substantially by index, coverage, and update time. The merged record keeps the largest available count and records which source supplied that value. Citation counts are not a measure of scientific quality.
- **Most downloaded** is only meaningful when a repository actually reports downloads. In this release, download counts are available from Zenodo records; many journal/index records have no download metric. The "Minimum downloads" filter therefore only returns records where a count is reported. These statistics are repository-specific and are not comparable across platforms.
- **Open access** is marked only where the source explicitly reports an open-access status. A PDF URL alone does not automatically prove that a work is legally open access.
- Dataset/software records can appear from DataCite and Zenodo. Use the publication-type filter to narrow to papers when appropriate.

## Performance behaviour

- Provider requests run concurrently with bounded request timeouts.
- A slow/unavailable provider should not block the entire search indefinitely; available partial results are returned when the overall provider wait deadline is reached.
- Search results are cached per warm Vercel function instance for 120 seconds. This is not a globally shared cache.
- The API fetches a candidate set from each source, deduplicates, applies filters, sorts, and returns no more than the selected final result limit (maximum 50).
- A source may return no results for a query or may be rate-limited temporarily. A 50-result maximum does not mean every search will always return 50 papers.

## Vercel deployment

The Vercel project Root Directory is configured as `ai-research-scientist-multisource`.

1. Replace `app.py` and `index.html` inside that exact GitHub folder.
2. Keep that folder's existing `requirements.txt` and `vercel.json` unchanged.
3. Commit the replacement files to `main` and wait for Vercel to deploy.
4. Keep the old Render deployment available until live tests have passed.

## Environment variables

Keep the existing production variables (especially `DATABASE_URL`, `CONTACT_EMAIL`, and any existing OpenAlex/AI variables). Optional additions:

| Variable | Purpose |
|---|---|
| `CORE_API_KEY` | Enables CORE search; free developer key required |
| `NCBI_API_KEY` | Higher NCBI E-utilities request rate |
| `OPENAIRE_TOKEN` | Registered OpenAIRE Graph access |
| `SEMANTIC_SCHOLAR_API_KEY` | Optional Semantic Scholar key |
| `SCOPUS_API_KEY` | Authorized Scopus API access |
| `SCOPUS_INST_TOKEN` | Institutional Elsevier token, if issued |
| `WOS_API_KEY` | Authorized Web of Science API access |
| `WOS_DATABASE_ID` | Web of Science database identifier; defaults to `WOS` |

Do not put secrets in GitHub source code or paste them into chat/screenshots. Add them only in Vercel Project Settings → Environment Variables, then redeploy.

## Tests

Run locally:

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

The test suite uses mocked provider responses. Passing tests verify parsing, deduplication, filters, ordering, the 50-result limit, and hidden provider controls; it does **not** prove that live API keys, entitlements, quotas, or real-time availability are active. Verify live provider behaviour after deployment.
