# AI Research Scientist — Expanded Discovery Release

This release expands the existing Vercel FastAPI research application with more public scholarly APIs, a 50-result maximum, and simple sorting by relevance, publication date, reported downloads, or reported views. The public interface remains provider-neutral: research visitors see one unified workspace, not provider selectors or infrastructure panels. Source provenance is retained in result records and exports for academic traceability.

## What is included

- Up to **50 final, deduplicated results per search** (50 is a maximum, not a guarantee; results depend on query relevance, provider coverage, rate limits, and availability).
- Automatic concurrent search across public scholarly APIs.
- DOI-first deduplication, then normalized title and year.
- Simple sorting: Most relevant, Newest first, Most downloaded, and Most viewed.
- Additional filters remain limited to year range, publication type, and access/PDF availability.
- Real download and view counts are retained with their reporting source in result records and exports where available.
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

## Popularity sorting: important interpretation

- **Most downloaded** and **Most viewed** use only genuine usage statistics supplied by a research repository. In this release, Zenodo exposes record-level download and view counts.
- Many journal and indexing services do not supply public download or view statistics. Those records remain in search results but cannot be ranked by an unavailable metric; they appear after records with reported counts.
- Counts from different repositories are not necessarily measured in the same way and should not be treated as directly comparable. Missing values are never estimated or invented.
- Dataset/software records can appear from DataCite and Zenodo. Use the publication-type filter to narrow to papers when appropriate.
- Open access is marked only where a source explicitly reports an open-access status. A PDF URL alone does not automatically prove that a work is legally open access.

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

The test suite uses mocked provider responses. Passing tests verify parsing, deduplication, simple popularity sorting, the 50-result limit, exported usage metrics, and hidden provider controls; it does **not** prove that live API keys, entitlements, quotas, or real-time availability are active. Verify live provider behaviour after deployment.


Simple popularity sorting
--------------------------
The public sort menu intentionally contains only Most relevant, Newest first, Most downloaded, and Most viewed. Numeric minimum-citation and minimum-download controls have been removed. Download/view counts appear only when an upstream research repository supplies genuine values; in this release, Zenodo is the source of record-level usage statistics. Missing values are never estimated.
