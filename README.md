# AI Research Scientist — Editorial Light Release

This update applies the approved editorial light design to the existing multi-source FastAPI research workspace. It is a frontend redesign; the existing Python API, integrations, database configuration, and research features are preserved.

## Design
- Warm-neutral canvas: `#F8FAFC`
- White cards: `#FFFFFF`
- Soft-mist surfaces: `#F1F5F9`
- Hairline borders: `#E2E8F0`
- Accessible academic indigo: `#4338CA` (selected instead of `#4F46E5` because it provides stronger contrast on white)
- Deep-slate text: `#0F172A`
- Compact, search-first workspace header
- Responsive desktop, tablet, and mobile layouts
- No external font, icon, or UI library requests

## Features preserved
- Existing federated scholarly search backend
- Up to 50 results per query
- Most relevant, newest first, most downloaded, and most viewed sort options
- Year, publication type, and access filters
- Paper abstracts, publication links, and available PDF links
- Research analytics
- Compare, save, synthesis, CSV, BibTeX, RIS, and JSON actions
- Research library and recent searches
- Hidden provider/infrastructure branding in the public interface

## Deployment
The current Vercel project uses this Root Directory:

`ai-research-scientist-multisource`

Upload/replace **only `index.html`** inside that folder in the GitHub repository:
`pujarganesh16-sketch/ai-research-scientist-web`

Keep `app.py`, `requirements.txt`, `vercel.json`, and Vercel environment variables unchanged. Commit the replacement to `main`; Vercel should deploy automatically.

## Validation
The embedded JavaScript is syntax-checked as part of the release. The FastAPI source and its existing mocked provider tests are included unchanged. The test suite validates API behavior but does not prove live external provider availability.
