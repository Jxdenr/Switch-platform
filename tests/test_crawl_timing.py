"""Crawl timing reports must keep the hard failure threshold separate."""
from unittest import TestCase
from unittest.mock import Mock, patch

from tests.crawl import Crawler


class CrawlTimingTests(TestCase):
    def test_report_slow_pages_without_failing_the_crawl(self):
        response = Mock(status_code=200, content=b"")
        response.get.return_value = "text/plain"
        client = Mock()
        client.get.return_value = response
        crawl = Crawler(client)
        with patch("tests.crawl.time.monotonic", side_effect=[0, 0.5, 1, 3.1]):
            crawl._get("/medium/", "test")
            crawl._get("/slow/", "test")
        self.assertEqual([p.kind for p in crawl.problems], ["slow"])
        self.assertEqual([url for _, url in crawl.slow_for_people()], ["/slow/", "/medium/"])
        self.assertIn("500ms /medium/", crawl.timing_summary())

    def test_summary_limits_the_list_and_ignores_target_or_faster(self):
        crawl = Crawler(Mock())
        crawl.timings = [(0.4, "/target/"), (0.1, "/fast/"), (0.8, "/slow/"), (0.5, "/medium/")]
        self.assertEqual(crawl.slow_for_people(top=1), [(0.8, "/slow/")])
        self.assertNotIn("/target/", crawl.timing_summary())
