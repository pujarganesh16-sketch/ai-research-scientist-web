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

    def test_external_links_are_created_without_scraping_google_scholar(self):
        links = research.external_search_links("machine learning")
        self.assertIn("scholar.google.com/scholar?q=", links["google_scholar"])
        self.assertIn("scopus.com", links["scopus"])
        self.assertIn("webofscience.com", links["web_of_science"])

    def test_search_endpoint_returns_federated_results_without_provider_ui_metadata(self):
        sample = research._canonical_paper(
            title="Federated result", source="OpenAlex", url="https://openalex.org/works/W9"
        )
        with patch.object(research, "federated_search", return_value=([sample], {"OpenAlex": 1}, [], 0)):
            with patch.object(research, "save_search"):
                response = research.search(research.SearchRequest(query="federated search", sources=["openalex"]))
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
        self.assertEqual(defaults, [
            "openalex", "semantic_scholar", "crossref", "arxiv", "europe_pmc",
            "openaire", "datacite", "dblp", "pubmed", "zenodo", "eric",
        ])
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
        self.assertNotIn("Search scholarly collections", html)
        self.assertNotIn("Google Scholar", html)
        self.assertNotIn("Web of Science", html)
        self.assertNotIn("OpenAlex", html)
        self.assertNotIn("Semantic Scholar", html)
        self.assertNotIn("Crossref", html)
        self.assertNotIn("arXiv", html)
        self.assertNotIn("Europe PMC", html)
        self.assertNotIn("Scopus", html)
        self.assertNotIn("renderExternalSearches", html)


    def test_search_limit_supports_50_and_rejects_more(self):
        request = research.SearchRequest(query="machine learning", limit=50)
        self.assertEqual(request.limit, 50)
        with self.assertRaises(Exception):
            research.SearchRequest(query="machine learning", limit=51)

    def test_simple_popularity_sorts_use_only_reported_metrics(self):
        papers = [
            research._canonical_paper(title="Downloaded paper", source="Zenodo", published="2023-01-01", download_count=450, is_open_access=True),
            research._canonical_paper(title="Viewed paper", source="Zenodo", published="2022-01-01", view_count=900),
            research._canonical_paper(title="Unreported paper", source="Crossref", published="2024-01-01"),
            research._canonical_paper(title="More downloaded paper", source="Zenodo", published="2021-01-01", download_count=800),
            research._canonical_paper(title="More viewed paper", source="Zenodo", published="2020-01-01", view_count=1400),
        ]
        most_downloaded = research._sort_research_results(papers, "Most downloaded")
        self.assertEqual(most_downloaded[0]["title"], "More downloaded paper")
        self.assertEqual(most_downloaded[1]["title"], "Downloaded paper")
        most_viewed = research._sort_research_results(papers, "Most viewed")
        self.assertEqual(most_viewed[0]["title"], "More viewed paper")
        self.assertEqual(most_viewed[1]["title"], "Viewed paper")
        self.assertEqual(
            {paper["title"] for paper in most_viewed[2:]},
            {"Unreported paper", "Downloaded paper", "More downloaded paper"},
        )
        filtered = research.apply_search_filters(papers, {"access": "Open access only"})
        self.assertEqual({p["title"] for p in filtered}, {"Downloaded paper"})

    def test_frontend_popularity_controls_are_simple(self):
        from pathlib import Path
        html = (Path(research.BASE_DIR) / "index.html").read_text(encoding="utf-8")
        self.assertIn('value="Most downloaded">Most downloaded', html)
        self.assertIn('value="Most viewed">Most viewed', html)
        self.assertNotIn("Most cited", html)
        self.assertNotIn("minCitations", html)
        self.assertNotIn("minDownloads", html)
        self.assertIn("Views:", html)

    def test_merge_preserves_reported_view_metrics(self):
        base = research._canonical_paper(
            title="A paper indexed in two collections", doi="10.2222/shared",
            source="Crossref", url="https://doi.org/10.2222/shared",
        )
        usage = research._canonical_paper(
            title="A paper indexed in two collections", doi="10.2222/shared",
            source="Zenodo", url="https://zenodo.org/records/2222",
            download_count=75, view_count=210,
        )
        merged = research.merge_papers([base, usage])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["download_count"], 75)
        self.assertEqual(merged[0]["view_count"], 210)
        self.assertEqual(merged[0]["view_count_source"], "Zenodo")

    def test_json_export_keeps_download_and_view_counts(self):
        import json
        paper = research.PaperInput(
            title="Usage metrics example", download_count=17, download_count_source="Zenodo",
            view_count=45, view_count_source="Zenodo",
        )
        content, _, _ = research._export_content("json", [paper])
        record = json.loads(content)[0]
        self.assertEqual(record["download_count"], 17)
        self.assertEqual(record["view_count"], 45)

    def test_default_sources_include_new_public_apis(self):
        with patch.object(research, "CORE_API_KEY", ""), patch.object(research, "SCOPUS_API_KEY", ""), patch.object(research, "WOS_API_KEY", ""):
            sources = research.default_search_sources()
        for expected in ("openaire", "datacite", "dblp", "pubmed", "zenodo", "eric"):
            self.assertIn(expected, sources)
        self.assertNotIn("core", sources)
        self.assertNotIn("scopus", sources)
        self.assertNotIn("web_of_science", sources)

    def test_zenodo_parser_preserves_download_statistics(self):
        payload = {"hits": {"hits": [{
            "metadata": {
                "title": "Open research dataset for machine learning",
                "creators": [{"name": "Ada Researcher"}],
                "publication_date": "2024-05-01",
                "resource_type": {"title": "Dataset"},
                "access_right": "open",
                "description": "A reusable research dataset.",
                "doi": "10.5281/zenodo.1234567",
            },
            "files": [{"key": "dataset.pdf", "mimetype": "application/pdf", "links": {"self": "https://zenodo.org/records/123/files/dataset.pdf"}}],
            "links": {"html": "https://zenodo.org/records/123"},
            "stats": {"downloads": 456, "views": 900},
        }]}}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_zenodo("machine learning", "All fields", "Most relevant", 10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["download_count"], 456)
        self.assertEqual(rows[0]["view_count"], 900)
        self.assertEqual(rows[0]["view_count_source"], "Zenodo")
        self.assertEqual(rows[0]["source"], "Zenodo")
        self.assertTrue(rows[0]["is_open_access"])

    def test_datacite_parser_reads_doi_metadata(self):
        payload = {"data": [{"attributes": {
            "doi": "10.1234/data.1", "titles": [{"title": "A research dataset"}],
            "creators": [{"name": "A Data Author"}], "publicationYear": 2023,
            "url": "https://example.org/dataset", "publisher": "Research Archive",
            "types": {"resourceTypeGeneral": "Dataset"},
            "descriptions": [{"descriptionType": "Abstract", "description": "Dataset details."}],
            "rightsList": [{"rights": "Creative Commons Attribution 4.0"}],
        }}]}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_datacite("research dataset", "All fields", "Most relevant", 10)
        self.assertEqual(rows[0]["doi"], "10.1234/data.1")
        self.assertEqual(rows[0]["work_type"], "Dataset")
        self.assertTrue(rows[0]["is_open_access"])


    def test_openaire_parser_reads_publication_and_access_metadata(self):
        payload = {"results": [{
            "mainTitle": "Open research in artificial intelligence",
            "authors": [{"fullName": "A Researcher"}],
            "publicationDate": "2022-08-10",
            "descriptions": ["An OpenAIRE abstract."],
            "pids": [{"scheme": "doi", "value": "10.4321/openaire.1"}],
            "instances": [{"type": "Article", "urls": ["https://repository.example.org/paper.pdf", "https://repository.example.org/paper"]}],
            "bestAccessRight": {"label": "Open Access"},
            "indicators": {"citationImpact": {"citationCount": 21}},
            "container": {"name": "Research Journal"},
        }]}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_openaire("artificial intelligence", "All fields", "Most relevant", 10)
        self.assertEqual(rows[0]["source"], "OpenAIRE")
        self.assertEqual(rows[0]["doi"], "10.4321/openaire.1")
        self.assertEqual(rows[0]["citation_count"], 21)
        self.assertTrue(rows[0]["is_open_access"])

    def test_dblp_parser_reads_computer_science_record(self):
        payload = {"result": {"hits": {"hit": [{"info": {
            "title": "Algorithms for reliable scientific computing",
            "authors": {"author": [{"text": "Ada Researcher"}]},
            "year": "2024", "doi": "10.5555/dblp.1",
            "url": "https://dblp.org/rec/journals/example/author24",
            "venue": "Journal of Algorithms", "type": "Journal Article",
        }}]}}}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_dblp("scientific computing", "All fields", "Most relevant", 10)
        self.assertEqual(rows[0]["source"], "DBLP")
        self.assertEqual(rows[0]["authors"], ["Ada Researcher"])
        self.assertEqual(rows[0]["doi"], "10.5555/dblp.1")

    def test_pubmed_efetch_parser_extracts_abstract_doi_and_pmid(self):
        search_response = FakeResponse({"esearchresult": {"idlist": ["12345678"]}})
        xml = b"""<?xml version='1.0'?><PubmedArticleSet><PubmedArticle>
        <MedlineCitation><PMID>12345678</PMID><Article>
          <Journal><Title>Journal of Medical Research</Title><JournalIssue><PubDate><Year>2023</Year></PubDate></JournalIssue></Journal>
          <ArticleTitle>A clinical research study</ArticleTitle>
          <Abstract><AbstractText>Study methods and findings.</AbstractText></Abstract>
          <AuthorList><Author><ForeName>Ada</ForeName><LastName>Researcher</LastName></Author></AuthorList>
        </Article></MedlineCitation><PubmedData><ArticleIdList><ArticleId IdType='doi'>10.1000/clinical.1</ArticleId></ArticleIdList></PubmedData>
        </PubmedArticle></PubmedArticleSet>"""
        fetch_response = FakeResponse(content=xml)
        with patch.object(research.SESSION, "get", side_effect=[search_response, fetch_response]):
            rows = research.search_pubmed("clinical research", "All fields", "Most relevant", 10)
        self.assertEqual(rows[0]["source"], "PubMed")
        self.assertEqual(rows[0]["doi"], "10.1000/clinical.1")
        self.assertIn("12345678", rows[0]["url"])
        self.assertIn("Study methods", rows[0]["abstract"])

    def test_eric_parser_reads_education_records(self):
        payload = {"response": {"docs": [{
            "title": "Teaching mathematics with digital tools",
            "author": ["A. Educator"], "description": "An education research abstract.",
            "publicationdateyear": "2022", "id": "EJ123456", "peerreviewed": "true",
            "subject": ["Mathematics Education"], "source": "Education Journal",
        }]}}
        with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
            rows = research.search_eric("teaching mathematics", "All fields", "Most relevant", 10)
        self.assertEqual(rows[0]["source"], "ERIC")
        self.assertEqual(rows[0]["published"], "2022")
        self.assertEqual(rows[0]["work_type"], "Peer-reviewed education research")

    def test_core_is_only_called_when_key_configured(self):
        with patch.object(research, "CORE_API_KEY", ""):
            self.assertEqual(research.search_core("open access", "All fields", "Most relevant", 5), [])
        payload = {"results": [{
            "title": "Open repository paper", "authors": [{"name": "A. Author"}],
            "abstract": "Repository abstract.", "yearPublished": 2021,
            "downloadUrl": "https://core.example.org/fulltext.pdf", "doi": "10.4444/core.1",
        }]}
        with patch.object(research, "CORE_API_KEY", "test-key"):
            with patch.object(research.SESSION, "get", return_value=FakeResponse(payload)):
                rows = research.search_core("open repository", "All fields", "Most relevant", 5)
        self.assertEqual(rows[0]["source"], "CORE")
        self.assertTrue(rows[0]["full_text_available"])

    def test_unknown_open_access_status_is_not_inferred_from_any_pdf(self):
        paper = research._canonical_paper(
            title="Paper with a PDF URL but unknown licence", source="Crossref",
            pdf_url="https://publisher.example.org/paper.pdf",
        )
        self.assertIsNone(paper["is_open_access"])
        self.assertTrue(paper["full_text_available"])



    def test_paper_payload_accepts_provenance_from_more_than_ten_sources(self):
        payload = research.PaperInput(
            title="A broadly indexed scholarly work",
            sources=[f"Index {i}" for i in range(14)],
        )
        self.assertEqual(len(payload.sources), 14)



    def test_combined_search_can_return_50_unique_records(self):
        source_order = list(research.default_search_sources())
        per_source = {
            source: [research._canonical_paper(
                title=f"{source} unique paper {i}", source=research.SOURCE_LABELS[source],
                published=f"2020-{(i % 12) + 1:02d}-01",
            ) for i in range(12)]
            for source in source_order
        }
        all_rows = [paper for rows in per_source.values() for paper in rows]
        merged = research.merge_papers(all_rows)
        selected = research._balanced_result_order(per_source, merged, source_order, 50)
        self.assertEqual(len(selected), 50)


if __name__ == "__main__":
    unittest.main()
