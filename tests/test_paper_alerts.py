import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import paper_alerts as pa  # noqa: E402

NOW = datetime(2026, 12, 28, 3, 37, tzinfo=timezone.utc)


def feed(items, total=None):
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/{i}v2</id><title>{escape(t)}</title>"
        f"<summary>{escape(s)}</summary><published>2026-12-24T10:00:00Z</published>"
        f"<author><name>A. Author</name></author></entry>" for i, t, s in items)
    return (f'<feed xmlns="http://www.w3.org/2005/Atom" '
            f'xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
            f"<opensearch:totalResults>{len(items) if total is None else total}"
            f"</opensearch:totalResults>{entries}</feed>").encode()


def paper(title, abstract="", id="1"):
    return {"id": id, "title": title, "abstract": abstract, "authors": ["A"], "published": "2026-12-24"}


class Fetch(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(pa.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_pages_until_total(self):
        items = [(f"2612.{n:05}", f"T{n}", "s") for n in range(7)]

        def get(url):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            start, size = int(q["start"][0]), int(q["max_results"][0])
            return feed(items[start:start + size], 7)

        with mock.patch.object(pa, "PAGE_SIZE", 3), mock.patch.object(pa, "http_get", get):
            found = pa.fetch_papers(["cs.AI"], NOW - timedelta(days=5), NOW)
        self.assertEqual([p["id"] for p in found], [i[0] for i in items])
        self.assertEqual(self.sleep.call_count, 2)

    def test_retries_outage_and_empty_page(self):
        busy = urllib.error.HTTPError("u", 503, "busy", {}, io.BytesIO())
        get = mock.Mock(side_effect=[busy, feed([], 1), feed([("2612.1", "T", "s")])])
        with mock.patch.object(pa, "http_get", get):
            self.assertEqual(len(pa.fetch_papers(["cs.AI"], NOW, NOW)), 1)

    def test_gives_up_loudly(self):
        with mock.patch.object(pa, "http_get", side_effect=TimeoutError("slow")):
            with self.assertRaises(pa.FetchError):
                pa.fetch_papers(["cs.AI"], NOW, NOW)

    def test_arxiv_error_entry(self):
        bad = feed([("x", "Error", "bad query")]).replace(b"/abs/", b"/api/errors#")
        with self.assertRaisesRegex(pa.FetchError, "bad query"):
            pa.parse_feed(bad)


class Filter(unittest.TestCase):
    def test_keyword_matching(self):
        cases = [("LLM", "Two LLMs compared", True), ("LLM", "xLLMy", False),
                 ("multi-agent", "Multi agent play", True), ("AI agent", "ai-agents", True),
                 ("tool use", "stool used", False), ("C++", "Modern C++ code", True)]
        for keyword, text, expected in cases:
            with self.subTest(keyword=keyword, text=text):
                self.assertEqual(bool(pa.keyword_pattern(keyword).search(text)), expected)

    def test_rank_and_exclude(self):
        config = {"topics": {"LLMs": ["LLM"], "Code": ["code generation"]}, "exclude": ["survey"]}
        found = pa.rank([paper("Other", "uses an LLM", "a"), paper("LLM code generation", id="b"),
                         paper("Cats", "dogs", "c"), paper("LLM survey", id="d")], config)
        self.assertEqual([p["id"] for p in found], ["b", "a"])
        self.assertEqual(found[0]["topics"], ["LLMs", "Code"])

    def test_topics_take_turns(self):
        config = {"topics": {"AI": ["LLM"], "Code": ["debugging"]}}
        found = pa.rank([paper("LLM", id="a1"), paper("LLM", id="a2"), paper("x", "debugging", "c")], config)
        self.assertEqual([p["id"] for p in found], ["a2", "c", "a1"])


class State(unittest.TestCase):
    def test_window(self):
        def days(last):
            state = {"last_run": last and last.isoformat(), "seen": {}}
            return (NOW - pa.window_start(state, NOW)).days
        self.assertEqual(days(None), 3)
        self.assertEqual(days(NOW - timedelta(days=1)), 5)
        self.assertEqual(days(NOW - timedelta(days=6)), 10)
        self.assertEqual(days(NOW - timedelta(days=90)), 14)


    def test_is_due(self):
        def due(now, last=None):
            return pa.is_due({"last_run": last and last.isoformat()}, now)
        monday_907 = NOW  # 03:37 UTC
        self.assertTrue(due(monday_907))
        self.assertTrue(due(monday_907, NOW - timedelta(days=1)))
        self.assertTrue(due(NOW + timedelta(hours=12), NOW - timedelta(days=1)))
        self.assertFalse(due(NOW + timedelta(hours=2), monday_907))
        self.assertFalse(due(NOW - timedelta(hours=2)))
        self.assertFalse(due(NOW - timedelta(days=1)))  # Sunday


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name) / "seen.json"
        self.args = ["--config", str(ROOT / "config.toml"), "--state", str(self.state)]
        env = {"GMAIL_ADDRESS": "me@example.com", "GMAIL_APP_PASSWORD": "abcd efgh ijkl mnop", "EMAIL_TO": ""}
        for patcher in (mock.patch.dict(os.environ, env), mock.patch("builtins.print")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.data = feed([("2612.1", "An LLM <b>agent</b> & more", "x"), ("2612.2", "Cats", "y")])

    def run_main(self, *extra):
        with mock.patch.object(pa, "http_get", return_value=self.data), \
                mock.patch.object(pa.smtplib, "SMTP_SSL") as smtp:
            server = smtp.return_value.__enter__.return_value
            server.send_message.side_effect = self.smtp_error
            pa.main(self.args + list(extra))
            return server

    smtp_error = None

    def test_sends_once_and_never_repeats(self):
        server = self.run_main()
        server.login.assert_called_once_with("me@example.com", "abcdefghijklmnop")
        message = server.send_message.call_args.args[0]
        self.assertEqual(message["To"], "me@example.com")
        body = message.get_body(("html",)).get_content()
        self.assertIn("&lt;b&gt;agent&lt;/b&gt; &amp; more", body)
        self.assertNotIn("Cats", body)
        self.run_main().send_message.assert_not_called()

    def test_failed_email_is_retried_next_time(self):
        self.smtp_error = OSError("down")
        with self.assertRaises(OSError):
            self.run_main()
        self.assertFalse(self.state.exists())

    def test_preview_sends_and_remembers_nothing(self):
        out = Path(self.dir.name) / "p.html"
        self.run_main("--preview", str(out)).send_message.assert_not_called()
        self.assertTrue(out.exists())
        self.assertFalse(self.state.exists())

    def test_old_entries_are_dropped(self):
        pa.save_state(self.state, {"seen": {"old": "2020-01-01"}}, [paper("t", id="n")], NOW)
        self.assertEqual(list(json.loads(self.state.read_text())["seen"]), ["n"])


if __name__ == "__main__":
    unittest.main()
