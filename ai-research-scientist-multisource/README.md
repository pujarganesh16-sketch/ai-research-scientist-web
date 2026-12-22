# AI Research Scientist — Multi-source Vercel release

This release upgrades the existing Vercel FastAPI application from OpenAlex-only search to a federated scholarly search workspace.

## What this release connects

| Source | Integration in this release | Credentials/access |
|---|---|---|
| OpenAlex | Live search API | No key required for basic access; existing `OPENALEX_API_KEY` remains optional |
| Semantic Scholar | Academic Graph paper search | Public access is available; `SEMANTIC_SCHOLAR_API_KEY` is optional and recommended for managed use |
| Crossref | Works metadata REST API | No API key; set `CONTACT_EMAIL` to use the polite pool |
| arXiv | Atom API search | No API key |
| Europe PMC | REST article search with abstract/full-text links | No API key |
| Scopus | Official Scopus Search API connector | Requires `SCOPUS_API_KEY` and applicable Elsevier access entitlement; `SCOPUS_INST_TOKEN` may be required by the institution |
| Web of Science | Official Web of Science Starter API connector | Requires `WOS_API_KEY` and an active Clarivate API plan/subscription |
| Google Scholar | Query-specific external search link | No automated harvesting or scraping; Google Scholar does not provide public bulk-search access |

**Terminology:** This release assumes “Rxiv” meant **arXiv**, based on the earlier discussion. bioRxiv and medRxiv are separate services and are not connected in this release.

## Search behavior

- The user interface searches the selected API-backed collections in parallel.
- The result limit is applied per selected collection, so the combined result count can exceed the chosen per-source limit.
- Records are merged using DOI first, then normalized title and year. Source provenance is retained in each paper's `sources` field and displayed on the result card.
- Analytics are calculated from the combined, deduplicated result set.
- Google Scholar is offered as a query-specific external link. It is not included in the federated result aggregation because Google explicitly says it cannot provide bulk access and asks automated users to respect `robots.txt`.
- Scopus and Web of Science are searched inside the app only when their server-side credentials and entitlements are configured. Without them, the app provides direct search links and keeps the rest of federated search working.
- Provider failures are isolated: a single unavailable source does not discard results from the other sources.

## Vercel deployment

This release is intended for the existing Vercel project connected to `pujarganesh16-sketch/ai-research-scientist-web`.

1. Extract this ZIP locally.
2. Upload the root-level `app.py` and `index.html` to the root of the existing GitHub repository, replacing those two files.
3. Keep the existing `requirements.txt` and `vercel.json` unchanged.
4. Commit to `main`. Vercel should deploy automatically.
5. Add any required credentials in Vercel → Project → Settings → Environment Variables, then redeploy so the functions receive the new values.

No credentials belong in GitHub or in the HTML. All secret keys are read only by the Python backend from environment variables.

## Environment variables

| Variable | Needed for | Notes |
|---|---|---|
| `SEMANTIC_SCHOLAR_API_KEY` | Higher/manageable Semantic Scholar API access | Optional; server-side only |
| `CONTACT_EMAIL` | Crossref polite-pool identification and OpenAlex mailto | Recommended |
| `SCOPUS_API_KEY` | Scopus Search API | A key alone does not itself grant Scopus data entitlement; Elsevier must enable the relevant access |
| `SCOPUS_INST_TOKEN` | Some institutional Scopus access arrangements | Optional; only add if Elsevier/institution has issued one |
| `WOS_API_KEY` | Web of Science Starter API | Requires an API plan/subscription in Clarivate Developer Portal |
| `WOS_DATABASE_ID` | Web of Science database choice | Defaults to `WOS` |
| `OPENALEX_API_KEY` | Existing OpenAlex integration | Optional |
| `DATABASE_URL` | Neon/PostgreSQL bookmarks and search history | Keep the existing secure database value in Vercel |
| `OPENAI_API_KEY` | Optional research synthesis | Keep synthesis disabled until usage controls are in place |
| `OPENAI_MODEL` | Optional research synthesis | Defaults to `gpt-4.1-mini` |
| `ENABLE_PUBLIC_AI_SYNTHESIS` | Optional research synthesis | Defaults to `false` |

### Where to request official credentials

- Semantic Scholar API: https://api.semanticscholar.org/api-docs/
- Scopus API and API key: https://dev.elsevier.com/sc_apis.html
- Web of Science Developer Portal: https://developer.clarivate.com/

Scopus and Web of Science are licensed research products. Their API keys are subject to product-specific entitlements, institutional subscriptions, usage rules and quotas. Do not assume an API key alone authorizes access to full Scopus/Web of Science records.

## Google Scholar limitation

Google Scholar's official help page states that it cannot provide bulk access to records and tells automated users to respect its `robots.txt`. This implementation therefore opens a search query in Google Scholar in the user's browser; it does not scrape Google Scholar or merge its results into the combined result set.

Official help: https://scholar.google.com/intl/en-US/scholar/help.html

## Tests

Run the local smoke tests:

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

The included tests mock provider responses and verify normalization, source provenance, deduplication, external Google Scholar links, and behavior when licensed connectors are not configured. They do not verify that a user's Scopus or Web of Science entitlements are active; that must be checked with the credentials issued to the account.

## Important production notes

- Search requests fan out to selected providers concurrently, with bounded timeouts.
- Public visitors should not be able to supply API credentials; secrets are read only from server environment variables.
- Source provenance is retained so researchers can see where a metadata record was found.
- A publisher link or repository URL does not by itself guarantee free full-text access. PDF links are shown only when a source supplies a PDF URL; access restrictions may still apply.
- Metadata quality and coverage differ among providers. Duplicate merging is conservative and cannot guarantee that every version of a work is merged correctly.
- This release does not replace peer review, expert review or source verification.
