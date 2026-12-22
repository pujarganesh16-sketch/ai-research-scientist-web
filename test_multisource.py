import unittest
from unittest.mock import patch

import app as research


class FakeResponse:
    def __init__(self, payload=None, content=b"", status_code=200):
        self._payload = payload or {}
        self.content = content
        self.status_code = status_code
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            error = requests.HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error

    def json(self):
        return self._payload


class MultiSourceTests(unittest.TestCase):
    def test_crossref_parser_normalizes_metadata(self):
        payload = {"message": {"items": [{
            "DOI": "10.1234/example.1",
            "title": ["A careful study of machine learning"],
            "author": [{"given": "Ada", "family": "Lovelace"}],
            "published": {"date-parts": [[2024, 3, 5]]},
            "abstract": "<jats:p>Evidence and methods.</jats:p>",
            "URL": "https://doi.org/10.1234/example.1",
            "publisher": "Example Press",
            "is-referenced-by-count": 12,
        }]}}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_crossref("machine learning", "All fields", "Most relevant", 5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "Crossref")
        self.assertEqual(rows[0]["doi"], "10.1234/example.1")
        self.assertEqual(rows[0]["published"], "2024-03-05")
        self.assertEqual(rows[0]["abstract"], "Evidence and methods.")

    def test_semantic_scholar_parser(self):
        payload = {"data": [{
            "paperId": "abc123", "title": "Neural networks in science", "year": 2023,
            "authors": [{"name": "A. Researcher"}], "abstract": "A study.",
            "externalIds": {"DOI": "10.5555/ss.1"},
            "openAccessPdf": {"url": "https://example.org/paper.pdf"},
            "fieldsOfStudy": ["Computer Science"], "citationCount": 18,
            "venue": "Journal of Examples",
        }]}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_semantic_scholar("neural networks", "All fields", "Most relevant", 5)
        self.assertEqual(rows[0]["source"], "Semantic Scholar")
        self.assertEqual(rows[0]["authors"], ["A. Researcher"])
        self.assertEqual(rows[0]["citation_count"], 18)
        self.assertTrue(rows[0]["pdf_url"].endswith("paper.pdf"))

    def test_arxiv_atom_parser(self):
        xml = b'''<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>https://arxiv.org/abs/2401.00001</id>
            <title>Efficient models for scientific discovery</title>
            <summary>We introduce a useful method.</summary>
            <published>2024-01-02T00:00:00Z</published>
            <author><name>Lin Researcher</name></author>
            <category term="cs.LG" />
            <link title="pdf" type="application/pdf" href="https://arxiv.org/pdf/2401.00001" />
          </entry>
        </feed>'''
        with patch.object(research.SESSION, "get", return_value=FakeResponse(content=xml)):
            rows = research.search_arxiv("scientific discovery", "All fields", "Most relevant", 5)
        self.assertEqual(rows[0]["source"], "arXiv")
        self.assertEqual(rows[0]["authors"], ["Lin Researcher"])
        self.assertEqual(rows[0]["pdf_url"], "https://arxiv.org/pdf/2401.00001")

    def test_europe_pmc_parser(self):
        payload = {"resultList": {"result": [{
            "title": "A biomedical study", "authorString": "A Author, B Author",
            "abstractText": "A clinical abstract.", "firstPublicationDate": "2022-02-03",
            "doi": "10.8888/biomed.2", "pmcid": "PMC12345", "citedByCount": 4,
            "journalTitle": "Open Biology",
            "fullTextUrlList": {"fullTextUrl": [{"documentStyle": "pdf", "url": "https://europepmc.org/articles/PMC12345?pdf=render"}]},
        }]}}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_europe_pmc("biomedical study", "All fields", "Most relevant", 5)
        self.assertEqual(rows[0]["source"], "Europe PMC")
        self.assertEqual(rows[0]["doi"], "10.8888/biomed.2")
        self.assertIn("PMC12345", rows[0]["url"])

    def test_scopus_requires_key_and_parses_records(self):
        with patch.object(research, "SCOPUS_API_KEY", "test-key"):
            payload = {"search-results": {"entry": [{
                "dc:title": "A Scopus-indexed article", "dc:creator": "N. Scientist",
                "prism:coverDate": "2021-06-01", "prism:doi": "10.7777/scopus.1",
                "prism:publicationName": "Research Journal", "citedby-count": "26",
                "dc:identifier": "SCOPUS_ID:8512345",
            }]}}
            with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
                rows = research.search_scopus("research", "All fields", "Most relevant", 5)
        self.assertEqual(rows[0]["source"], "Scopus")
        self.assertIn("8512345", rows[0]["url"])

    def test_wos_starter_parser_handles_standard_envelope(self):
        payload = {"hits": [{
            "uid": "WOS:0000123456", "title": "A Web of Science article",
            "authors": [{"display_name": "K. Author"}], "publicationDate": "2020-01-01",
            "doi": "10.9999/wos.1", "timesCited": 33,
        }]}
        with patch.object(research, "WOS_API_KEY", "test-key"):
            with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
                rows = research.search_web_of_science("research", "All fields", "Most relevant", 5)
        self.assertEqual(rows[0]["source"], "Web of Science")
        self.assertEqual(rows[0]["citation_count"], 33)
        self.assertIn("WOS%3A0000123456", rows[0]["url"])

    def test_cross_source_dedup_preserves_provenance_and_best_metadata(self):
        a = research._canonical_paper(
            title="A shared research paper", doi="10.1/shared", source="OpenAlex",
            authors=["A Author"], abstract="", published="2024-01-01", url="https://openalex.org/works/W1",
        )
        b = research._canonical_paper(
            title="A shared research paper", doi="https://doi.org/10.1/shared", source="Crossref",
            authors=["B Author"], abstract="The abstract.", published="2024-01-01", url="https://doi.org/10.1/shared",
        )
        merged = research.merge_papers([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["sources"], ["OpenAlex", "Crossref"])
        self.assertEqual(merged[0]["abstract"], "The abstract.")
        self.assertEqual(merged[0]["authors"], ["A Author", "B Author"])

    def test_search_endpoint_returns_federated_results_without_provider_ui_metadata(self):
        sample = research._canonical_paper(
            title="Federated result", source="OpenAlex", url="https://openalex.org/works/W9"
        )
        with patch.object(research, "federated_search", return_value=([sample], {"OpenAlex": 1}, [], 0)):
            with patch.object(research, "save_search"):
                response = research.search(research.SearchRequest(query="federated search"))
        self.assertEqual(response["papers"][0]["title"], "Federated result")
        self.assertEqual(response["status"], "Found 1 research paper(s).")
        self.assertNotIn("external_searches", response)
        self.assertNotIn("source_counts", response)


    def test_federated_search_skips_unlicensed_paid_connectors(self):
        fake_rows = research._canonical_paper(
            title="Test paper", source="OpenAlex", url="https://openalex.org/works/W1"
        )
        with patch.object(research, "SCOPUS_API_KEY", ""), patch.object(research, "WOS_API_KEY", ""):
            with patch.dict(research.PROVIDER_SEARCHERS, {"openalex": lambda *args: [fake_rows]}):
                rows, counts, not_ready, duplicates = research.federated_search(
                    "test", "All fields", "Most relevant", 5,
                    ["openalex", "scopus", "web_of_science"],
                )
        self.assertEqual(len(rows), 1)
        self.assertEqual(counts["OpenAlex"], 1)
        self.assertIn("Scopus", not_ready)
        self.assertIn("Web of Science", not_ready)

    def test_default_sources_are_automatic_and_add_licensed_sources_only_when_configured(self):
        with patch.object(research, "SCOPUS_API_KEY", ""), patch.object(research, "WOS_API_KEY", ""):
            defaults = research.default_search_sources()
        self.assertEqual(defaults, ["openalex", "semantic_scholar", "crossref", "arxiv", "europe_pmc"])
        with patch.object(research, "SCOPUS_API_KEY", "scopus-key"), patch.object(research, "WOS_API_KEY", "wos-key"):
            defaults = research.default_search_sources()
        self.assertIn("scopus", defaults)
        self.assertIn("web_of_science", defaults)

    def test_balanced_results_respect_requested_total_limit(self):
        per_source = {
            "openalex": [research._canonical_paper(title=f"OpenAlex paper {i}", source="OpenAlex") for i in range(8)],
            "semantic_scholar": [research._canonical_paper(title=f"Semantic paper {i}", source="Semantic Scholar") for i in range(8)],
            "crossref": [research._canonical_paper(title=f"Crossref paper {i}", source="Crossref") for i in range(8)],
        }
        all_rows = [paper for rows in per_source.values() for paper in rows]
        merged = research.merge_papers(all_rows)
        selected = research._balanced_result_order(per_source, merged, list(per_source), 10)
        self.assertEqual(len(selected), 10)
        self.assertLessEqual(len(selected), 10)

    def test_frontend_hides_source_picker_and_provider_labels(self):
        from pathlib import Path
        html = (Path(research.BASE_DIR) / "index.html").read_text(encoding="utf-8")
        for provider in ("OpenAlex", "Semantic Scholar", "Crossref", "arXiv", "Europe PMC", "Scopus", "Web of Science", "Google Scholar"):
            self.assertNotIn(provider, html)
        self.assertNotIn("Search scholarly collections", html)
        self.assertNotIn("renderExternalSearches", html)

    def test_public_api_docs_and_infrastructure_diagnostics_are_disabled(self):
        self.assertIsNone(research.app.docs_url)
        self.assertIsNone(research.app.redoc_url)
        self.assertIsNone(research.app.openapi_url)
        routes = {getattr(route, "path", "") for route in research.app.routes}
        self.assertNotIn("/api/source-health", routes)
        self.assertNotIn("/api/database-health", routes)



if __name__ == "__main__":
    unittest.main()
