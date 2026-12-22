# AI Research Scientist — Vercel migration

This project replaces the active Gradio presentation layer with a FastAPI backend and a responsive HTML research workspace, deployable as one Vercel Python application.

## Features ported from the current Gradio app

- OpenAlex paper discovery (all fields, title, author, abstract search mode)
- Relevance / newest ordering and result limits up to 30
- Paper metadata and abstracts
- Descriptive metrics: publication-year span, distinct authors, topic counts, term frequency, and category entropy
- Side-by-side paper comparison
- CSV, BibTeX, RIS, and JSON exports
- Optional OpenAI Responses API synthesis (disabled by default)
- Optional Neon/PostgreSQL saved-paper library and search history
- OpenAlex, database, and API diagnostics

## Deploy on Vercel

1. Upload the contents of this folder into the root of `pujarganesh16-sketch/ai-research-scientist-web` (keep `app.py`, `requirements.txt`, `vercel.json`, and `README.md` at repository root; keep `index.html` at the repository root).
2. The root `vercel.json` selects the **FastAPI** framework preset. If the dashboard still displays Other after the commit, open Vercel Project Settings → Build and Deployment → Framework Preset and select **FastAPI**. Keep the project connected to the `main` branch of the new repository.
3. Redeploy the project. Vercel detects the root `app.py` FastAPI entry point and installs `requirements.txt`.
4. After the first successful deployment, test `/api/health`, `/api/source-health`, and `/docs`.

## Environment variables

Set these in Vercel → Project → Settings → Environment Variables. Never place values in source code or share them in screenshots.

| Variable | Required? | Purpose |
|---|---|---|
| `DATABASE_URL` | Optional | Neon/PostgreSQL connection string. Enables bookmarks and persistent search history. |
| `OPENALEX_API_KEY` | Optional | OpenAlex API key, if you have one. |
| `CONTACT_EMAIL` | Recommended | Contact email passed as OpenAlex `mailto` parameter. |
| `OPENAI_API_KEY` | Optional | Enables provider access for AI synthesis when explicitly switched on. |
| `OPENAI_MODEL` | Optional | Model name; defaults to `gpt-4.1-mini`. |
| `ENABLE_PUBLIC_AI_SYNTHESIS` | Optional; default `false` | Must be set to `true` together with `OPENAI_API_KEY` to expose the public synthesis endpoint. Public use can incur API charges. |

You can copy the existing `DATABASE_URL`, `OPENALEX_API_KEY`, and `CONTACT_EMAIL` from the old Render service's Environment page directly into Vercel's Environment Variables. Do not send the values to anyone. If your old app used SQLite-only features, SQLite files on Render are not automatically transferred and cannot be treated as durable Vercel storage.

## Important architecture notes

- This is a focused migration of the active production Gradio workspace, not a mechanical conversion of every helper and experimental cell in the 5,290-line legacy file. It ports the workflows that are wired into the currently deployed Gradio interface.
- FastAPI serves the new root `index.html` at `/` and its API under `/api/*`.
- The browser calls same-origin `/api/*` endpoints; no Render URL or CORS exception is required.
- No local SQLite database or local uploaded-file persistence is used. Durable saved library and search history require PostgreSQL.
- AI synthesis is disabled by default to prevent anonymous public visitors from consuming a paid API key. Enable only after adding sensible usage controls.
- Keep the original Render service running until the Vercel deployment passes functional testing. It remains the rollback copy.
- Vercel Hobby Functions have a maximum duration of 300 seconds and a 2 GB memory ceiling; this deployment sets a 60-second route duration for predictable request handling. Very long-running analyses, large model inference, or background jobs should be redesigned for a suitable worker platform/workflow rather than forced into request functions.

## Local development

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install uvicorn  # local development server only
uvicorn app:app --reload
```

Open `http://127.0.0.1:8000` and `http://127.0.0.1:8000/docs`.

## Smoke tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```
