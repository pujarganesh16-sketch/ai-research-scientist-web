# AI Research Scientist — Scholarly Editorial Design

This release replaces only the public frontend (`index.html`). It keeps the existing same-origin FastAPI routes for search, comparison, bookmarks, history, synthesis and citation exports.

## Design direction
- Editorial academic typography and restrained indigo palette
- Original vector illustration of a scholarly paper and connected research ideas
- Four-step research workflow
- Search-first literature workspace
- Refined paper cards, analytics, comparison, assistant, library and research standards
- Responsive desktop, tablet and mobile layouts
- No external image, font or UI dependencies

## Deploy
Replace `index.html` inside the configured Vercel root directory `ai-research-scientist-multisource`. Keep `app.py`, `requirements.txt`, `vercel.json` and environment variables unchanged. Commit to `main` and allow Vercel to deploy.
