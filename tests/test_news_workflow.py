from copy import deepcopy
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_reviewed as review
import update_weekly as intake


START, END = date(2026, 11, 1), date(2026, 11, 30)


def rss(title, url, publisher="Publisher", day="Thu, 12 Nov 2026 02:00:00 GMT"):
    return (f"<rss><channel><item><title>{escape(title)}</title>"
            f"<link>{escape(url)}</link><source>{publisher}</source><pubDate>{day}</pubDate>"
            "</item></channel></rss>").encode()


EMPTY_FEED = b"<rss><channel/></rss>"
KURZ_SAMPLE = b'''
<div class="row" id="enfn1472"><a href="/en/newsroom/press/cold-transfer/"><img src="image"></a>
<h3>KURZ announces cold transfer foil for packaging</h3><h4 class="small">12/11/2026</h4></div>'''


class CollectionTests(unittest.TestCase):
    def test_bing_runs_with_one_google_candidate_and_deduplicates(self):
        calls = []

        def fetch(endpoint):
            calls.append(endpoint)
            if "/wp-json/" in endpoint:
                return b"[]"
            if "kurz-world.com" in endpoint:
                return b"<html>changed markup</html>"
            if "google.com" in endpoint:
                return rss("New cold foil retrofit for label printing", "https://news.google.com/rss/articles/abc")
            if "bing.com" in endpoint:
                return rss("New cold foil retrofit for label printing",
                           "https://www.bing.com/news/apiclick.aspx?url=https%3A%2F%2Fexample.org%2Ffoil%3Futm_source%3Dbing")
            return EMPTY_FEED

        items, stats, errors = intake.collect(START, END, fetch)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://example.org/foil?utm_source=bing")
        self.assertTrue(any("bing.com" in url for url in calls))
        self.assertEqual(sum(s["state"] == "error" for s in stats), 1)
        self.assertIn("新聞卡片", errors[0])

    def test_kurz_publisher_date_and_relevance(self):
        feed = intake.DIRECT[-1]
        rows = intake.feed_rows(feed, KURZ_SAMPLE)
        self.assertEqual(rows[0][2], "2026-11-12")
        self.assertEqual(intake.relevance(rows[0][0], "", feed.name), (intake.COLD, 4))
        self.assertEqual(intake.relevance("Bio-based flame retardancy on concrete", "", feed.name), ("", 0))
        market = "Flexographic Printing Units Market in Mexico: Size, Trends and Forecast to 2035"
        self.assertEqual(intake.relevance(market, "", "IndexBox"), ("", 0))
        self.assertEqual(intake.relevance("Stampin’ Up! hot foil release", "", "Crafts"), ("", 0))

    def test_atom_alternate_link_and_taipei_boundary(self):
        body = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Hot foil for cartons</title><published>2026-11-30T17:30:00Z</published>
          <link rel="self" href="https://example.com/feed"/><link href="https://example.com/news"/>
        </entry></feed>'''
        row = intake.feed_rows(intake.DIRECT[0], body)[0]
        self.assertEqual(row[1], "https://example.com/news")
        self.assertEqual(intake.published_day(row[2]), date(2026, 12, 1))

    def test_wordpress_archive_has_a_bounded_date_query_and_original_links(self):
        feed = next(intake.archive_feeds(START, END))
        self.assertIn("/wp-json/wp/v2/posts?after=", feed.url)
        body = b'''[{"date":"2026-11-16T10:00:00","date_gmt":"2026-11-16T16:00:00",
          "link":"https://example.org/article","title":{"rendered":"Digital &amp; cold foil"},
          "excerpt":{"rendered":"<p>Industrial print</p>"}}]'''
        row = intake.feed_rows(feed, body)[0]
        self.assertEqual(row[:3], ("Digital & cold foil", "https://example.org/article", "2026-11-16T16:00:00Z"))

    def test_already_reviewed_url_is_excluded(self):
        story = {"url": "https://example.org/post?utm_source=rss", "original_title": "New hot foil for cartons", "date": "2026-11-12"}
        self.assertEqual(intake.unique_records([story], [{"url": "https://www.example.org/post/#part"}]), [])

    def test_distinct_chinese_titles_and_important_query_are_preserved(self):
        records = [
            {"url": "https://example.org/post?id=1", "original_title": "箔轉印新技術", "date": "2026-11-12"},
            {"url": "https://example.org/post?id=2", "original_title": "冷燙製程新技術", "date": "2026-11-12"},
        ]
        self.assertEqual(len(intake.unique_records(records)), 2)

    def test_429_respects_retry_after_then_continues(self):
        attempts, waits = [], []

        def request(req, timeout):
            attempts.append(req.full_url)
            if len(attempts) == 1:
                raise HTTPError(req.full_url, 429, "rate limited", {"Retry-After": "4"}, None)
            return BytesIO(b"ok")

        self.assertEqual(intake.Fetcher(request, waits.append)("https://example.org/feed"), b"ok")
        self.assertEqual(waits, [4])
        self.assertEqual(intake.retry_after("Sun, 01 Nov 2026 00:00:12 GMT",
                                           datetime(2026, 11, 1, tzinfo=timezone.utc)), 12)

    def test_long_429_suppresses_only_that_host(self):
        calls, waits = [], []

        def request(req, timeout):
            calls.append(req.full_url)
            if "example.org" in req.full_url:
                raise HTTPError(req.full_url, 429, "rate limited", {"Retry-After": "120"}, None)
            return BytesIO(b"ok")

        fetch = intake.Fetcher(request, waits.append, lambda: 10)
        with self.assertRaises(HTTPError):
            fetch("https://example.org/one")
        with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            fetch("https://example.org/two")
        self.assertEqual(fetch("https://other.org/rss"), b"ok")
        self.assertEqual(len(calls), 2)
        self.assertEqual(waits, [])

    def test_archive_keeps_legacy_and_rerun_candidates(self):
        item = {"original_title": "Cold foil trial", "url": "https://example.org/cold",
                "title_zh": "冷燙試驗", "translation_status": "已初譯", "date": "2026-11-18"}
        newest = {"week_id": "2026-W49", "period": "2026-11-30–2026-12-06",
                  "items": [], "scheduled_period": True}
        old = {"week_id": "2026-W47", "period": "2026-11-16–2026-11-22",
               "items": [item], "scheduled_period": False}
        with TemporaryDirectory() as folder:
            data = Path(folder)
            intake.write(data / "pending_news.json", newest)
            intake.preserve_period(data, deepcopy(old))
            intake.preserve_period(data, {**old, "items": [{**item, "title_zh": ""}]})
            intake.preserve_period(data, {**old, "items": []})
            self.assertEqual(intake.read(data / "pending_news.json"), newest)
            previous = intake.read(data / "pending_archive/2026-W47.json")
            self.assertEqual(previous["items"], [item])
            self.assertEqual(len(intake.read(data / "pending_index.json")), 2)


def approved_doc():
    text = "以實際印刷結果確認冷燙轉印技術應用與品質一致性"
    return {"id": "2026-W49", "approved_by_editor": True, "headline": text, "summary": text, "news": [{
        "id": "item-one", "title": text, "original_title": "Cold foil demonstration", "source": "Publisher",
        "url": "https://example.org/article", "date": "2026-11-30", "takeaway": text, "description": text,
        "impact": text, "verification": text,
    }]}


class ApprovalTests(unittest.TestCase):
    def test_late_review_allows_earlier_article(self):
        self.assertEqual(review.check(approved_doc(), date(2026, 12, 14)), [])

    def test_approval_requires_true_and_direct_source(self):
        doc = approved_doc()
        doc["approved_by_editor"] = "true"
        doc["news"][0]["url"] = "https://www.bing.com/news/apiclick.aspx?url=https://example.org/article"
        doc["news"][0]["review_status"] = "待人工查核原文"
        errors = review.check(doc, date(2026, 12, 14))
        self.assertEqual(len(errors), 3)

    def test_malformed_records_invalid_week_and_future_date_fail(self):
        doc = approved_doc()
        doc["id"] = "2026-W99"
        doc["news"][0]["date"] = "2027-01-01"
        doc["news"].append(None)
        self.assertEqual(len(review.check(doc, date(2026, 12, 14))), 3)

    def test_duplicate_url_and_id_fail(self):
        doc = approved_doc()
        doc["news"].append({**doc["news"][0], "url": "https://example.org/article/?utm_source=rss"})
        self.assertEqual(len(review.check(doc, date(2026, 12, 14))), 2)

    def test_revision_keeps_original_publication_date(self):
        prior = {"id": "2026-W49", "published": "2026-12-02"}
        edition, previous = review.build_edition(approved_doc(), {"editions": [prior]}, date(2026, 12, 14))
        self.assertIs(previous, prior)
        self.assertEqual(edition["published"], "2026-12-02")
        self.assertEqual(edition["review_status"], "human_approved")


if __name__ == "__main__":
    unittest.main()
