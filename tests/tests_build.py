"""Tests for Scrawlwall's build.py — no network, no fixtures.

Run from the repo root:

    python3 -m unittest discover -s tests -v
"""

import contextlib
import io
import json
import yaml
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build


def parse(markup):
    parser = build.PageMeta()
    parser.feed(markup)
    parser.close()
    return parser


class HelperTests(unittest.TestCase):
    def test_clean_strips_tags_and_whitespace(self):
        self.assertEqual(
            build.clean("  <b>Hello</b>\n\n   world  ", 100), "Hello world"
        )

    def test_clean_unescapes_entities(self):
        self.assertEqual(build.clean("Tom &amp; Jerry", 50), "Tom & Jerry")

    def test_clean_truncates_to_limit(self):
        result = build.clean("x" * 50, 20)
        self.assertEqual(len(result), 20)
        self.assertTrue(result.endswith("…"))

    def test_slugify(self):
        self.assertEqual(build.slugify("Hello, World!"), "hello-world")
        self.assertEqual(build.slugify("  Foo -- Bar "), "foo-bar")

    def test_normalize_url(self):
        self.assertEqual(build.normalize_url("example.com"), "https://example.com/")
        self.assertEqual(
            build.normalize_url("https://example.com"), "https://example.com/"
        )
        self.assertEqual(
            build.normalize_url("https://example.com/page#top"),
            "https://example.com/page",
        )
        self.assertEqual(build.normalize_url(""), "")
        self.assertEqual(build.normalize_url("javascript:alert(1)"), "")

    def test_first(self):
        self.assertEqual(build.first({"a": "", "b": "x"}, "a", "b"), "x")
        self.assertEqual(build.first({}, "a"), "")

    def test_short_title_splits_on_separator(self):
        self.assertEqual(
            build.short_title(
                "The Hacker News | #1 Trusted Source for Cybersecurity News"
            ),
            "The Hacker News",
        )
        self.assertEqual(build.short_title("Hank Scrawl — Words"), "Hank Scrawl")
        self.assertEqual(build.short_title("Plain Title"), "Plain Title")

    def test_short_title_truncates_long_plain_title(self):
        result = build.short_title("y" * 200)
        self.assertLessEqual(len(result), build.TITLE_LIMIT)
        self.assertTrue(result.endswith("…"))


class UsableImgTests(unittest.TestCase):
    def test_accepts_normal_image(self):
        self.assertEqual(build.usable_img({"src": "/x.jpg"}), "/x.jpg")
        self.assertEqual(
            build.usable_img({"src": "/x.jpg", "width": "800"}), "/x.jpg"
        )

    def test_rejects_tiny_documents(self):
        self.assertEqual(
            build.usable_img({"src": "/x.jpg", "width": "120"}), ""
        )

    def test_rejects_svg_and_data_uris(self):
        self.assertEqual(build.usable_img({"src": "/x.svg"}), "")
        self.assertEqual(
            build.usable_img({"src": "data:image/png;base64,AAAA"}), ""
        )

    def test_rejects_logos_icons(self):
        self.assertEqual(build.usable_img({"src": "/img/logo.png"}), "")
        self.assertEqual(build.usable_img({"src": "/favicon.ico"}), "")

    def test_uses_srcset_when_src_missing(self):
        self.assertEqual(
            build.usable_img({"srcset": "/a.jpg 1x, /b.jpg 2x"}), "/a.jpg"
        )


class PageMetaTests(unittest.TestCase):
    PAGE = """
    <!doctype html>
    <html>
    <head>
      <title>Fallback Title</title>
      <meta property="og:title" content="OG Title">
      <meta name="description" content="A description.">
      <meta property="og:image" content="/img/hero.jpg">
      <link rel="alternate" type="application/rss+xml" href="/feed.xml">
    </head>
    <body>
      <img src="/logo.png">
      <img src="/photos/big.jpg" width="800">
    </body>
    </html>
    """

    def test_reads_meta_title_description_image(self):
        parser = parse(self.PAGE)
        self.assertEqual(parser.attrs["og:title"], "OG Title")
        self.assertEqual(parser.attrs["description"], "A description.")
        self.assertEqual(parser.title, "Fallback Title")

    def test_reads_feed_link(self):
        self.assertEqual(parse(self.PAGE).feeds, ["/feed.xml"])

    def test_first_usable_content_image(self):
        self.assertEqual(parse(self.PAGE).content_image, "/photos/big.jpg")

    def test_pick_image_prefers_meta(self):
        parser = parse(self.PAGE)
        self.assertEqual(build.pick_image(parser, parser.attrs), "/img/hero.jpg")

    def test_pick_image_falls_back_to_content_image(self):
        markup = self.PAGE.replace(
            '<meta property="og:image" content="/img/hero.jpg">', ""
        )
        parser = parse(markup)
        self.assertEqual(
            build.pick_image(parser, parser.attrs), "/photos/big.jpg"
        )

    def test_reads_jsonld_image(self):
        markup = """
        <html><head><script type="application/ld+json">
        {"@type": "WebSite", "image": {"@type": "ImageObject",
         "url": "https://cdn.example/x.jpg"}}
        </script></head><body></body></html>
        """
        parser = parse(markup)
        self.assertEqual(parser.images, ["https://cdn.example/x.jpg"])
        self.assertEqual(
            build.pick_image(parser, parser.attrs), "https://cdn.example/x.jpg"
        )


class CardTests(unittest.TestCase):
    def test_note_beats_scraped_description(self):
        link = {
            "url": "https://www.example.com/", "tags": ["Essays"],
            "note": "Mine.", "title": "", "description": "",
            "image": "", "feed": "",
        }
        snapshot = {"https://www.example.com/": {
            "title": "Example", "description": "Scraped.",
            "image": "/img/links/abc.jpg", "feed": "https://example.com/feed",
            "ok": True, "fetched": "2026-12-17"}}
        card = build.card(link, snapshot)
        self.assertEqual(card["host"], "example.com")
        self.assertEqual(card["title"], "Example")
        self.assertEqual(card["description"], "Mine.")
        self.assertEqual(card["image"], "/img/links/abc.jpg")
        self.assertEqual(card["feed"], "https://example.com/feed")
        self.assertEqual(card["tag_slugs"], ["essays"])

    def test_missing_snapshot_is_not_a_crash(self):
        link = {
            "url": "https://example.com/", "tags": [], "note": "",
            "title": "", "description": "", "image": "", "feed": "",
        }
        card = build.card(link, {})
        self.assertEqual(card["title"], "example.com")
        self.assertTrue(card["ok"])
        self.assertEqual(card["description"], "")


class CollectTagsTests(unittest.TestCase):
    def test_slugs_sort_and_count(self):
        tags = build.collect_tags(
            [{"tags": ["Essays", "Art"]}, {"tags": ["essays"]}]
        )
        self.assertEqual([t["slug"] for t in tags], ["art", "essays"])
        self.assertEqual(tags[1]["count"], 2)
        self.assertEqual(tags[1]["name"], "Essays")


class LoadLinksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "links.yaml"
        self._original = build.LINKS_FILE
        build.LINKS_FILE = self.path

    def tearDown(self):
        build.LINKS_FILE = self._original
        self.tmp.cleanup()

    def test_missing_file_is_empty(self):
        self.assertEqual(build.load_links(), [])

    def test_bare_urls_and_fields(self):
        self.path.write_text(
            "- https://a.example/\n"
            "- url: https://b.example/\n"
            "  tags: essays, art\n"
            "  note: Nice.\n",
            encoding="utf-8",
        )
        links = build.load_links()
        self.assertEqual(
            [link["url"] for link in links],
            ["https://a.example/", "https://b.example/"],
        )
        self.assertEqual(links[1]["tags"], ["essays", "art"])
        self.assertEqual(links[1]["note"], "Nice.")

    def test_unknown_key_warns(self):
        self.path.write_text(
            "- url: https://a.example/\n  tag: essays\n", encoding="utf-8"
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            build.load_links()
        self.assertIn("unknown key 'tag'", out.getvalue())

    def test_duplicates_abort(self):
        self.path.write_text(
            "- https://a.example/\n- https://a.example/\n", encoding="utf-8"
        )
        with self.assertRaises(SystemExit):
            build.load_links()


class PruneImagesTests(unittest.TestCase):
    def test_removes_unreferenced_images(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            image_dir = Path(tmpdir)
            original = build.IMAGE_DIR
            build.IMAGE_DIR = image_dir
            try:
                (image_dir / "keep.jpg").write_bytes(b"x")
                (image_dir / "drop.jpg").write_bytes(b"x")
                snapshot = {"https://a.example/": {"image": "/img/links/keep.jpg"}}
                build.prune_images(snapshot, [])
                self.assertTrue((image_dir / "keep.jpg").exists())
                self.assertFalse((image_dir / "drop.jpg").exists())
            finally:
                build.IMAGE_DIR = original

class SaveImageTests(unittest.TestCase):
    def test_rejects_non_http_urls(self):
        with self.assertRaises(ValueError):
            build.save_image("file:///etc/passwd", "https://example.com/")

class DropLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "links.yaml"
        self._original = build.LINKS_FILE
        build.LINKS_FILE = self.path

    def tearDown(self):
        build.LINKS_FILE = self._original
        self.tmp.cleanup()

    def test_drops_one_block_and_keeps_the_rest(self):
        self.path.write_text(
            "- url: https://a.example/\n  note: keep me\n\n"
            "- url: https://b.example/\n  tags: [music]\n\n"
            "- url: https://c.example/\n  note: keep me too\n",
            encoding="utf-8",
        )
        self.assertTrue(build.drop_link("https://b.example/"))
        links = build.load_links()
        self.assertEqual(
            [link["url"] for link in links],
            ["https://a.example/", "https://c.example/"],
        )
        self.assertEqual(links[0]["note"], "keep me")
        self.assertEqual(links[1]["note"], "keep me too")

    def test_unknown_url_returns_false(self):
        self.path.write_text("- https://a.example/\n", encoding="utf-8")
        self.assertFalse(build.drop_link("https://b.example/"))
        self.assertEqual(len(build.load_links()), 1)

class YamlScalarTests(unittest.TestCase):
    def test_plain_values(self):
        self.assertEqual(build.yaml_scalar("reading"), "reading")
        self.assertEqual(build.yaml_scalar("open-source"), "open-source")
        self.assertEqual(
            build.yaml_scalar("https://example.com/"), "https://example.com/"
        )

    def test_quoted_values(self):
        for value in ("art, outsider", "yes", "123", "-dash", "a: b", "x #y", ""):
            self.assertEqual(build.yaml_scalar(value), json.dumps(value))


class AppendLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "links.yaml"
        self._original = build.LINKS_FILE
        build.LINKS_FILE = self.path

    def tearDown(self):
        build.LINKS_FILE = self._original
        self.tmp.cleanup()

    def test_tags_written_plain(self):
        build.append_link("https://example.com/", tags=["reading", "music"])
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("  tags: [reading, music]", text)
        self.assertNotIn('["reading"', text)

    def test_url_and_feed_not_quoted(self):
        build.append_link(
            "https://example.com/", feed="https://example.com/feed.xml"
        )
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("- url: https://example.com/", text)
        self.assertIn("  feed: https://example.com/feed.xml", text)

    def test_comma_tag_is_quoted_and_round_trips(self):
        build.append_link(
            "https://example.com/", tags=["art, outsider", "reading"]
        )
        data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data[0]["tags"], ["art, outsider", "reading"])

    def test_plain_round_trip(self):
        build.append_link(
            "https://example.com/", tags=["reading"], note="A, B: C # D"
        )
        data = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data[0]["tags"], ["reading"])
        self.assertEqual(data[0]["note"], "A, B: C # D")

    def test_unicode_note_written_literally(self):
        build.append_link("https://example.com/", note="a — b")
        self.assertIn("—", self.path.read_text(encoding="utf-8"))

    def test_blank_line_between_entries(self):
        build.append_link("https://a.example/", tags=["reading"])
        build.append_link("https://b.example/", tags=["music"])
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("tags: [reading]\n\n- url: https://b.example/", text)

class SnapshotNoticeTests(unittest.TestCase):
    def test_hand_added_with_overrides_is_a_note(self):
        links = [{"url": "https://x/", "title": "X", "note": "", "image": ""}]
        out = build.snapshot_notices(links, {})
        self.assertEqual(len(out), 1)
        self.assertIn("note:", out[0])

    def test_bare_link_still_warns_with_refresh(self):
        links = [{"url": "https://x/", "title": "", "note": "", "image": ""}]
        out = build.snapshot_notices(links, {})
        self.assertIn("warning:", out[0])
        self.assertIn("--refresh", out[0])

    def test_snapshotted_link_is_silent(self):
        links = [{"url": "https://x/", "title": "", "note": "", "image": ""}]
        self.assertEqual(build.snapshot_notices(links, {"https://x/": {}}), [])


if __name__ == "__main__":
    unittest.main()
