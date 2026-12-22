AI Research Scientist — Paper link fix

Upload only these two files to the ROOT of:
https://github.com/pujarganesh16-sketch/ai-research-scientist-web

1. app.py      (replace the existing root app.py)
2. index.html  (replace the existing root index.html)

Do not upload this ZIP file itself as a replacement. Extract it first, then
upload app.py and index.html and choose Commit changes. Keep the existing
requirements.txt and vercel.json unchanged.

What this patch fixes:
- Publisher and repository HTTPS URLs from OpenAlex are no longer replaced
  with the generic OpenAlex homepage.
- The paper title itself becomes a clickable publication link.
- A direct "Read full text (PDF)" link appears only when OpenAlex provides a
  PDF URL in its indexed locations.
- A DOI link and individual OpenAlex work-record link are shown separately
  when available.
- If no direct PDF is indexed, the page says so instead of implying that a
  full text is available.

After the GitHub commit, Vercel should automatically deploy from main.
Test with a new search and try the title, publication page, and PDF links.

Important: OpenAlex primarily provides scholarly metadata and links. Not every
record has a freely accessible full-text PDF. Some publisher pages may require
an institutional subscription or purchase. This patch does not bypass access
controls or copyright restrictions.
