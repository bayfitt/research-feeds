# SPDX-License-Identifier: 0BSD
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as xml

spec = importlib.util.spec_from_file_location("research_feeds", Path(__file__).parent.parent / "research-feeds.py")
app = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = app
spec.loader.exec_module(app)


class FeedTests(unittest.TestCase):
    def test_atom_summary_skips_embedded_styles_and_scripts(self):
        atom = b"""<feed xmlns="http://www.w3.org/2005/Atom">
        <entry><title>Research project</title><link href="https://example.org/project"/>
        <updated>2026-12-17T15:00:00Z</updated><content type="html">
          &lt;style&gt;.x{display:none}&lt;/style&gt;&lt;p&gt;An actual result.&lt;/p&gt;
          &lt;script&gt;doNotDisplay()&lt;/script&gt;
        </content></entry></feed>"""
        [entry] = list(app.parse_feed({"url": "https://example.org/feed"}, atom))
        self.assertEqual(entry[3], "An actual result.")
        self.assertEqual(entry[4], "2026-12-17T15:00:00+00:00")

    def test_deduplication_and_rss_use_the_cached_items(self):
        original = app.DATA, app.CONFIG
        try:
            with tempfile.TemporaryDirectory() as sandbox:
                root = Path(sandbox)
                app.DATA = root / "state"
                app.CONFIG = root / "sources.json"
                sources = [
                    {"id": s, "title": s, "kind": "rss", "url": f"https://example.org/{s}",
                     "topic": "Research", "evidence": "preprint"}
                    for s in ("feed-a", "feed-b")
                ]
                app.CONFIG.write_text(json.dumps(sources))
                first = app.item("A paper", "https://arxiv.org/abs/2512.24601v1", "Long contexts")
                second = app.item("A paper", "https://arxiv.org/abs/2512.24601v2", "Long contexts")
                self.assertEqual(first[0], second[0])
                with app.database(write=True) as db:
                    db.executemany("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
                        ("feed-a", *first, "2026-12-17T15:00:00+00:00"),
                        ("feed-b", *second, "2026-12-17T15:01:00+00:00"),
                    ])
                [item] = app.get_items(query="contexts")
                self.assertEqual(item["source"], "feed-b")
                feed = xml.fromstring(app.rss([item]))
                self.assertEqual(feed.findtext("channel/item/link"), "https://arxiv.org/abs/2512.24601")
        finally:
            app.DATA, app.CONFIG = original


if __name__ == "__main__":
    unittest.main()
