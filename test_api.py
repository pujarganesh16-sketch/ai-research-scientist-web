import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app


SAMPLE_OPENALEX = {
    "results": [
        {
            "title": "Neural Networks for Scientific Discovery",
            "authorships": [
                {"author": {"display_name": "Ada Researcher"}},
                {"author": {"display_name": "Alan Scientist"}},
            ],
            "publication_date": "2024-04-01",
            "updated_date": "2024-05-01",
            "primary_location": {"landing_page_url": "https://openalex.org/W123"},
            "doi": "https://doi.org/10.1234/example.1",
            "topics": [{"display_name": "Artificial Intelligence"}],
            "abstract_inverted_index": {"Neural": [0], "networks": [1], "learn": [2], "patterns.": [3]},
        },
        {
            "title": "Reliable Machine Learning in Research",
            "authorships": [{"author": {"display_name": "Ada Researcher"}}],
            "publication_date": "2022-02-01",
            "updated_date": "2022-02-02",
            "primary_location": {"landing_page_url": "https://openalex.org/W456"},
            "doi": "",
            "topics": [{"display_name": "Machine Learning"}],
            "abstract_inverted_index": {"Reliable": [0], "learning": [1], "methods.": [2]},
        },
    ]
}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app.app)

    def test_homepage_serves_workspace(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("AI Research Scientist", response.text)
        self.assertIn("/api/search", response.text)

    def test_health(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    @patch("app.request_openalex", return_value=SAMPLE_OPENALEX)
    @patch("app.save_search")
    def test_search_returns_papers_and_analytics(self, save_search, request_openalex):
        response = self.client.post("/api/search", json={"query": "neural networks", "field": "All fields", "limit": 5})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(len(data["papers"]), 2)
        self.assertEqual(data["analytics"]["distinct_authors"], 2)
        self.assertEqual(data["papers"][0]["abstract"], "Neural networks learn patterns.")
        save_search.assert_called_once()

    @patch("app.request_openalex", return_value=SAMPLE_OPENALEX)
    @patch("app.save_search")
    def test_search_rejects_empty_query(self, save_search, request_openalex):
        response = self.client.post("/api/search", json={"query": "   "})
        self.assertEqual(response.status_code, 422)

    def test_compare_requires_two_papers(self):
        response = self.client.post("/api/compare", json={"papers": [{"title": "Only one"}]})
        self.assertEqual(response.status_code, 422)

    def test_export_csv(self):
        response = self.client.post("/api/export/csv", json={"papers": [{"title": "Paper A", "authors": ["Author A"], "url": "https://openalex.org/W1"}]})
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response.headers["content-type"])
        self.assertIn("Paper A", response.text)

    def test_ai_synthesis_is_disabled_by_default(self):
        if not app.ENABLE_PUBLIC_AI_SYNTHESIS or not app.OPENAI_API_KEY:
            response = self.client.post("/api/ai-synthesis", json={"query": "test", "papers": [{"title": "Paper A"}]})
            self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
