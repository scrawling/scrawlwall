#!/usr/bin/env python3
"""Scrawlwall — a static link page built from links.yaml.

    python3 build.py --add https://example.com/   fetch one site, add it, rebuild
    python3 build.py --drop URL                   remove a site, snapshot and image
    python3 build.py --refresh [URL]              re-fetch metadata (all links if no URL)
    python3 build.py --check                      report dead links; writes nothing
    python3 build.py                              render from the saved snapshot

Only --add, --refresh and --check touch the network. Everything they learn is
stored in data/links.json and img/links/, so the build works offline and a
site going down can never break it.
"""

import argparse
import datetime
import hashlib
import html
import json
import re
import shutil
import ssl
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape as xml_escape, quoteattr

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

try:
    import certifi
except ImportError:
    certifi = None


# ============================================================
# SETTINGS
# ============================================================

SITE = "https://links.hankscrawl.com"   # your site, no trailing slash
NAME = "The Crawl"
TAGLINE = "Sites worth leaving this one for."
INTRO = "A hand-kept list of sites worth leaving this one for. No algorithm, no tracking, just links."
PAGE_PATH = "/"                         # "/" standalone, or "/links/" under your site
PER_PAGE = 24                           # links per page

# Footer
WHY_URL = "https://hankscrawl.com/words/link-to-each-other/"
WHY_TEXT = "Link to Each Other"
CREDIT_NAME = "Scrawlwall"
CREDIT_URL = "https://github.com/scrawling/scrawlwall"

# Nav link back to the main site (always shown)
HOME_URL = "https://hankscrawl.com/"
HOME_LABEL = "Hank Scrawl"

USER_AGENT = f"Scrawlwall/1.1 (+{SITE}/)"
TIMEOUT = 12
MAX_HTML = 512 * 1024
MAX_IMAGE = 3 * 1024 * 1024
TITLE_LIMIT = 90      # chars kept from a fetched title
DESC_LIMIT = 180      # chars kept from a fetched description

IMAGE_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}

FEED_PATHS = ("/feed", "/feed.xml", "/rss.xml", "/atom.xml", "/feed.json")
SSL_CONTEXT = (
    ssl.create_default_context(cafile=certifi.where())
    if certifi else ssl.create_default_context()
)


# ============================================================
# PATHS
# ============================================================

ROOT = Path(__file__).parent
TEMPLATES = ROOT / "templates"
LINKS_FILE = ROOT / "links.yaml"
SNAPSHOT = ROOT / "data" / "links.json"
IMAGE_DIR = ROOT / "img" / "links"
OUTPUT = ROOT / "output"


# ============================================================
# HELPERS
# ============================================================

def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def today():
    return datetime.date.today().isoformat()


def slugify(value):
    return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")


RESERVED_SCALARS = {"true", "false", "yes", "no", "on", "off", "null", "~", "y", "n"}
BAD_START = set("-?:,[]{}#&*!|>'\"%@`")


def yaml_scalar(value):
    """Plain YAML when it round-trips unambiguously, else a quoted string."""
    text = str(value)
    plain = (
        bool(text)
        and text == text.strip()
        and text[0] not in BAD_START
        and not any(ch in text for ch in ",[]{}")
        and not re.search(r":\s|\s#", text)
        and "\n" not in text
        and text.lower() not in RESERVED_SCALARS
        and not re.fullmatch(r"[-+]?[\d._]+", text)
    )
    return text if plain else json.dumps(text)


def clean(value, limit):
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip(" .,;:–—-") + "…"
    return text


TITLE_SPLIT = re.compile(r"\s+[|—–·•:]\s+|\s+-\s+")


def short_title(value):
    """Drop a ' | Site Name' style suffix when what's left is meaningful."""
    title = clean(value, 300)
    for part in TITLE_SPLIT.split(title):
        if len(part.strip()) >= 8:
            return clean(part, TITLE_LIMIT)
    return clean(title, TITLE_LIMIT)


def normalize_url(value):
    url = str(value or "").strip()
    if not url:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)", url, re.I):
        url = "https://" + url
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return parts._replace(path=parts.path or "/", fragment="").geturl()


def first(mapping, *keys):
    for key in keys:
        value = mapping.get(key)
        if value:
            return value
    return ""


def fetch(url, accept, limit):
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "en",
        },
    )
    with urlopen(request, timeout=TIMEOUT, context=SSL_CONTEXT) as response:
        return response.geturl(), response.headers, response.read(limit)


# ============================================================
# READING A PAGE
# ============================================================

class PageMeta(HTMLParser):
    """Pull <title>, meta tags, structured data, feeds, icons and images."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.attrs = {}
        self.title = ""
        self.feeds = []
        self.icons = []
        self.image_src = ""
        self.content_image = ""
        self.images = []
        self._in_title = False
        self._jsonld = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "").strip() for k, v in attrs}

        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content"):
                self.attrs.setdefault(key, a["content"])

        elif tag == "link" and a.get("href"):
            rels = a.get("rel", "").lower().split()
            kind = a.get("type", "").lower()
            if "alternate" in rels and any(
                t in kind for t in ("rss", "atom", "feed+json")
            ):
                self.feeds.append(a["href"])
            elif "image_src" in rels:
                self.image_src = a["href"]
            elif "apple-touch-icon" in rels:
                self.icons.insert(0, a["href"])
            elif "icon" in rels:
                self.icons.append(a["href"])

        elif tag == "script":
            if a.get("type", "").lower() == "application/ld+json":
                self._jsonld = []

        elif tag == "img" and not self.content_image:
            self.content_image = usable_img(a)

        elif tag == "title" and not self.title:
            self._in_title = True

        if not self.content_image and "background" in a.get("style", "").lower():
            match = re.search(r'url\(["\']?([^"\')]+)', a["style"])
            if match:
                self.content_image = usable_img({"src": match.group(1)})

    def handle_data(self, data):
        if self._jsonld is not None:
            self._jsonld.append(data)
        elif self._in_title:
            self.title += data

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._jsonld is not None:
            raw = "".join(self._jsonld)
            self._jsonld = None
            try:
                found = []
                collect_images(json.loads(raw), found)
                self.images.extend(found)
            except (json.JSONDecodeError, TypeError, ValueError):
                pass


def usable_img(attrs):
    """Reject icons, logos, sprites, SVG and data URIs; take the real picture."""
    src = (
        attrs.get("src") or attrs.get("data-src")
        or attrs.get("data-lazy-src") or ""
    )
    if not src and attrs.get("srcset"):
        src = attrs["srcset"].split(",")[0].strip().split(" ")[0]
    if not src or src.startswith("data:"):
        return ""

    low = src.lower()
    if low.endswith(".svg") or ".svg?" in low:
        return ""
    if any(word in low for word in ("sprite", "logo", "icon", "avatar", "pixel")):
        return ""

    for dim in ("width", "height"):
        try:
            if 0 < int(attrs.get(dim) or 0) < 160:
                return ""
        except ValueError:
            pass

    return src


def add_image(value, found):
    if isinstance(value, str):
        if value and not value.startswith("data:"):
            found.append(value)
    elif isinstance(value, dict):
        for key in ("url", "contentUrl"):
            if isinstance(value.get(key), str):
                found.append(value[key])
                break
    elif isinstance(value, list):
        for item in value:
            add_image(item, found)


def collect_images(data, found):
    """Walk JSON-LD and gather image URLs."""
    if isinstance(data, dict):
        for key in ("image", "primaryImageOfPage", "thumbnailUrl"):
            add_image(data.get(key), found)
        for value in data.values():
            if isinstance(value, (dict, list)):
                collect_images(value, found)
    elif isinstance(data, list):
        for item in data:
            collect_images(item, found)


def pick_image(parser, meta):
    """First image found wins: meta, then structured, then page, then icon."""
    for src in (
        first(meta, "og:image", "og:image:secure_url", "og:image:url",
              "twitter:image", "twitter:image:src"),
        parser.image_src,
        *parser.images[:3],
        parser.content_image,
        *parser.icons[:2],
    ):
        if src:
            return src
    return ""


def guess_feed(page_url):
    """No rel="alternate" feed advertised? Try the usual spots."""
    parts = urlparse(page_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    candidates = [origin + path for path in FEED_PATHS]

    if parts.path not in ("", "/"):
        page = page_url.rstrip("/")
        candidates += [page + "/feed", page + "/feed.xml"]

    for candidate in candidates:
        try:
            final, _, raw = fetch(
                candidate,
                "application/rss+xml, application/atom+xml, "
                "application/feed+json, application/xml, text/xml, "
                "*/*;q=0.1",
                8192,
            )
        except Exception:
            continue

        head = raw[:2048].lstrip().lower()
        if b"<rss" in head or b"<feed" in head or b"jsonfeed.org" in head:
            return final

    return ""


def save_image(src, page_url):
    absolute = urljoin(page_url, src)
    if not absolute.startswith(("http://", "https://")):
        raise ValueError(f"not an http(s) URL ({absolute})")

    final, headers, raw = fetch(
        absolute, "image/avif,image/webp,image/*,*/*;q=0.8", MAX_IMAGE + 1
    )

    kind = headers.get_content_type()
    ext = IMAGE_EXT.get(kind)
    if not ext:
        raise ValueError(f"not an image ({kind})")
    if len(raw) > MAX_IMAGE:
        raise ValueError("larger than the image size cap")
    if not raw or not raw.startswith((b"\xff\xd8", b"\x89PNG", b"GIF8", b"RIFF")):
        raise ValueError("not a recognised image")

    name = hashlib.sha1(absolute.encode("utf-8")).hexdigest()[:12] + ext
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    (IMAGE_DIR / name).write_bytes(raw)
    return f"/img/links/{name}"


def inspect(url):
    """Fetch one page and return the fields a card needs."""
    final, headers, raw = fetch(url, "text/html,application/xhtml+xml", MAX_HTML)

    kind = headers.get_content_type()
    if kind not in ("text/html", "application/xhtml+xml"):
        raise ValueError(f"not an HTML page ({kind})")

    parser = PageMeta()
    parser.feed(raw.decode(headers.get_content_charset() or "utf-8", "replace"))
    parser.close()

    meta = parser.attrs
    image_src = pick_image(parser, meta)

    if parser.feeds:
        feed = urljoin(final, parser.feeds[0])
    else:
        feed = guess_feed(final)
        if feed:
            print(f"    feed guessed: {feed}")

    entry = {
        "final_url": final,
        "title": short_title(
            first(meta, "og:title", "twitter:title") or parser.title
        ),
        "description": clean(
            first(meta, "og:description", "twitter:description", "description"),
            DESC_LIMIT,
        ),
        "feed": feed,
    }

    if image_src:
        try:
            entry["image"] = save_image(image_src, final)
        except Exception as exc:
            print(f"    image skipped: {exc}")

    return entry


def fetch_entry(url, previous=None):
    """Fetch metadata, keeping the last good values when a fetch fails."""
    entry = dict(previous or {})
    entry["url"] = url
    entry["checked"] = today()

    try:
        entry.update(inspect(url))
    except HTTPError as exc:
        entry.update(ok=False, error=f"HTTP {exc.code} {exc.reason}")
    except URLError as exc:
        entry.update(ok=False, error=str(exc.reason))
    except Exception as exc:
        entry.update(ok=False, error=str(exc) or type(exc).__name__)
    else:
        entry.update(ok=True, error="", fetched=entry["checked"])

    return entry


# ============================================================
# SOURCE (links.yaml) AND SNAPSHOT (data/links.json)
# ============================================================

KNOWN_KEYS = {
    "url", "tags", "note", "title", "description", "image", "feed",
}


def load_links():
    if not LINKS_FILE.exists():
        return []

    raw = yaml.safe_load(LINKS_FILE.read_text(encoding="utf-8")) or []
    if not isinstance(raw, list):
        raise SystemExit("links.yaml: expected a list of entries")

    links, problems, seen = [], [], {}

    for index, item in enumerate(raw, start=1):
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            problems.append(f"entry {index}: expected a mapping or a URL")
            continue

        for key in item:
            if key not in KNOWN_KEYS:
                print(
                    f"  warning: links.yaml entry {index}: "
                    f"unknown key '{key}' — ignored"
                )

        url = normalize_url(item.get("url"))
        if not url:
            problems.append(f"entry {index}: no usable url")
            continue
        if url in seen:
            problems.append(f"entry {index}: duplicate of entry {seen[url]} ({url})")
            continue
        seen[url] = index

        tags = item.get("tags") or []
        if isinstance(tags, str):
            tags = tags.split(",")

        links.append({
            "url": url,
            "tags": [str(t).strip() for t in tags if str(t).strip()],
            "note": clean(item.get("note"), 400),
            "title": clean(item.get("title"), TITLE_LIMIT),
            "description": clean(item.get("description"), DESC_LIMIT),
            "image": str(item.get("image") or "").strip(),
            "feed": str(item.get("feed") or "").strip(),
        })

    if problems:
        raise SystemExit("links.yaml:\n  " + "\n  ".join(problems))

    return links


def append_link(url, tags=None, feed="", note=""):
    text = LINKS_FILE.read_text(encoding="utf-8") if LINKS_FILE.exists() else ""
    body = text.rstrip("\n")

    if not body:
        body = "# Links, in display order. URL is all an entry needs."

    if body.endswith("[]"):
        body = body[: body.rfind("[]")].rstrip("\n")

    body += f"\n\n- url: {yaml_scalar(url)}\n"
    if tags:
        body += f"  tags: [{', '.join(yaml_scalar(tag) for tag in tags)}]\n"
    if feed:
        body += f"  feed: {yaml_scalar(feed)}\n"
    if note:
        body += f"  note: {json.dumps(note, ensure_ascii=False)}\n"

    LINKS_FILE.write_text(body, encoding="utf-8")


def drop_link(url):
    """Remove one entry from links.yaml. Returns True if it was found."""
    lines = LINKS_FILE.read_text(encoding="utf-8").splitlines()

    header, blocks, current = [], [], None
    for line in lines:
        if line.startswith("- url:"):
            if current:
                blocks.append(current)
            current = [line]
        elif current is None:
            header.append(line)
        else:
            current.append(line)
    if current:
        blocks.append(current)

    kept, removed = [], False
    for block in blocks:
        try:
            item = yaml.safe_load("\n".join(block))[0]
            block_url = normalize_url(item.get("url"))
        except Exception:
            block_url = ""
        if block_url == url and not removed:
            removed = True
            continue
        kept.append(block)

    if not removed:
        return False

    text = "\n".join(header).rstrip("\n")
    if kept:
        text += "\n\n" + "\n\n".join(
            "\n".join(block).strip("\n") for block in kept
        )
    LINKS_FILE.write_text(text + "\n", encoding="utf-8")
    return True


def load_snapshot():
    if not SNAPSHOT.exists():
        return {}
    try:
        return json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"data/links.json is not valid JSON: {exc}")


def save_snapshot(snapshot):
    write(SNAPSHOT, json.dumps(snapshot, indent=2, sort_keys=True) + "\n")


def prune_images(snapshot, links):
    if not IMAGE_DIR.exists():
        return

    keep = {
        Path(entry["image"]).name
        for entry in snapshot.values() if entry.get("image")
    }
    keep |= {Path(link["image"]).name for link in links if link["image"]}

    for path in sorted(IMAGE_DIR.iterdir()):
        if path.is_file() and path.name not in keep:
            path.unlink()
            print(f"  removed unused image: {path.name}")


# ============================================================
# BUILD
# ============================================================

def collect_tags(links):
    found = {}

    for link in links:
        for name in link["tags"]:
            slug = slugify(name)
            if not slug:
                continue
            entry = found.setdefault(slug, {"name": name, "slug": slug, "count": 0})
            entry["count"] += 1

    return sorted(found.values(), key=lambda tag: tag["name"].lower())


def card(link, snapshot):
    meta = snapshot.get(link["url"], {})
    host = urlparse(link["url"]).netloc
    if host.startswith("www."):
        host = host[4:]

    return {
        "url": link["url"],
        "host": host,
        "title": link["title"] or clean(meta.get("title"), TITLE_LIMIT) or host,
        "description": (
            link["note"] or link["description"]
            or clean(meta.get("description"), DESC_LIMIT)
        ),
        "image": link["image"] or meta.get("image") or "",
        "feed": link["feed"] or meta.get("feed") or "",
        "tags": link["tags"],
        "tag_slugs": [slugify(tag) for tag in link["tags"] if slugify(tag)],
        "ok": meta.get("ok", True),
        "fetched": meta.get("fetched") or "",
    }


def snapshot_notices(links, snapshot):
    """Lines to print for entries with no cached snapshot."""
    notices = []
    for link in links:
        if link["url"] in snapshot:
            continue
        if link["title"] or link["note"] or link["image"]:
            notices.append(
                f"  note: {link['url']}: no snapshot — card uses links.yaml"
            )
        else:
            notices.append(
                f"  warning: no snapshot for {link['url']} — run: "
                f"python3 build.py --refresh {link['url']}"
            )
    return notices


def write_opml(cards):
    rows = []

    for entry in cards:
        if not entry["feed"]:
            continue
        rows.append(
            f'    <outline type="rss" text={quoteattr(entry["title"])} '
            f'title={quoteattr(entry["title"])} '
            f'xmlUrl={quoteattr(entry["feed"])} '
            f'htmlUrl={quoteattr(entry["url"])}/>'
        )

    write(
        OUTPUT / "links.opml",
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<opml version="2.0">\n'
        f"  <head><title>{xml_escape(NAME)}</title></head>\n"
        "  <body>\n" + "\n".join(rows) + "\n  </body>\n</opml>\n",
    )

    return len(rows)


def public_url(value):
    if value.startswith("/"):
        return SITE + value
    return value


def write_links_json(cards):
    write(
        OUTPUT / "links.json",
        json.dumps(
            {
                "site": SITE + PAGE_PATH,
                "title": NAME,
                "generated": datetime.datetime.now(
                    datetime.timezone.utc
                ).isoformat(timespec="seconds"),
                "links": [
                    {
                        "url": c["url"],
                        "title": c["title"],
                        "description": c["description"],
                        "image": public_url(c["image"]),
                        "feed": c["feed"],
                        "tags": c["tags"],
                        "ok": c["ok"],
                        "fetched": c["fetched"],
                    }
                    for c in cards
                ],
            },
            indent=2,
            ensure_ascii=False,
        ) + "\n",
    )


def build(links, snapshot):
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        autoescape=select_autoescape(["html", "xml"]),
    )

    cards = [card(link, snapshot) for link in links]
    all_tags = collect_tags(links)
    has_feeds = any(c["feed"] for c in cards)

    if OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    OUTPUT.mkdir(parents=True)

    for folder in ("css", "img"):
        source = ROOT / folder
        if source.exists():
            shutil.copytree(source, OUTPUT / folder)

    # Anything in static/ ships to the output root: _headers, _redirects,
    # .well-known/security.txt, favicons — whatever the deploy needs.
    static = ROOT / "static"
    if static.exists():
        shutil.copytree(static, OUTPUT, dirs_exist_ok=True)

    base = env.get_template("base.html")
    page = env.get_template("links.html")

    def shell(content, *, title, canonical):
        return base.render(
            content=content,
            site=SITE,
            name=NAME,
            title=title,
            description=TAGLINE,
            canonical=canonical,
            has_feeds=has_feeds,
            home_url=HOME_URL,
            home_label=HOME_LABEL,
        )

    snippet = f'<a href="{SITE}{PAGE_PATH}">{NAME}</a>'

    chunks = [
        cards[index:index + PER_PAGE]
        for index in range(0, len(cards), PER_PAGE)
    ] or [[]]

    for number, chunk in enumerate(chunks, start=1):
        if number == 2:
            prev_url = PAGE_PATH
        elif number > 2:
            prev_url = f"{PAGE_PATH}page/{number - 1}/"
        else:
            prev_url = None

        next_url = (
            f"{PAGE_PATH}page/{number + 1}/"
            if number < len(chunks) else None
        )

        content = page.render(
            heading=NAME, intro=INTRO if number == 1 else "",
            links=chunk, total=len(cards),
            all_tags=all_tags, current_tag=None, base=PAGE_PATH,
            prev_url=prev_url, next_url=next_url,
            snippet=snippet,
            why_url=WHY_URL, why_text=WHY_TEXT,
            credit_name=CREDIT_NAME, credit_url=CREDIT_URL,
        )

        target = (
            OUTPUT / "index.html" if number == 1
            else OUTPUT / "page" / str(number) / "index.html"
        )
        path = PAGE_PATH if number == 1 else f"{PAGE_PATH}page/{number}/"
        title = NAME if number == 1 else f"{NAME} — page {number}"

        write(
            target,
            shell(content, title=title, canonical=SITE + path),
        )

        if number == 1:
            write(OUTPUT / "links.html", content)

    for tag in all_tags:
        listing = [c for c in cards if tag["slug"] in c["tag_slugs"]]
        content = page.render(
            heading=tag["name"], intro="", links=listing,
            all_tags=all_tags, current_tag=tag["slug"], base=PAGE_PATH,
            snippet=snippet,
            why_url=WHY_URL, why_text=WHY_TEXT,
            credit_name=CREDIT_NAME, credit_url=CREDIT_URL,
        )
        path = PAGE_PATH + f"tag/{tag['slug']}/"
        write(
            OUTPUT / "tag" / tag["slug"] / "index.html",
            shell(content, title=f"{tag['name']} — {NAME}", canonical=SITE + path),
        )

    feeds = write_opml(cards)
    write_links_json(cards)

    print(
        f"Built {len(cards)} link(s), {len(all_tags)} tag page(s), "
        f"{feeds} feed(s) in links.opml"
    )


def check(links, snapshot):
    print("Checking links…")

    for link in links:
        url = link["url"]
        last = snapshot.get(url, {}).get("fetched") or "never"
        try:
            final, _, _ = fetch(url, "text/html,*/*;q=0.5", 2048)
        except HTTPError as exc:
            print(f"  dead   {url}  HTTP {exc.code} {exc.reason}  (last fetched {last})")
        except (URLError, OSError) as exc:
            print(f"  dead   {url}  {getattr(exc, 'reason', exc)}  (last fetched {last})")
        else:
            print(f"  ok     {url}  (last fetched {last})")
            if final.rstrip("/") != url.rstrip("/"):
                print(f"         redirects to {final}")


# ============================================================
# MAIN
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Build a static link page from links.yaml."
    )
    parser.add_argument("--add", metavar="URL",
                        help="fetch a site and append it to links.yaml")
    parser.add_argument("--tag", action="append", default=[], metavar="TAG",
                        help="tag for --add (repeatable or comma-separated)")
    parser.add_argument("--feed", metavar="URL",
                        help="feed URL for --add")
    parser.add_argument("--note", metavar="TEXT",
                        help="one-line note for --add")
    parser.add_argument("--drop", metavar="URL",
                        help="remove a site from links.yaml and the snapshot")
    parser.add_argument("--refresh", nargs="?", const="*", metavar="URL",
                        help="re-fetch metadata (all links when no URL is given)")
    parser.add_argument("--check", action="store_true",
                        help="report dead links without writing anything")
    parser.add_argument("--no-build", action="store_true",
                        help="fetch only; skip rendering")
    args = parser.parse_args()

    snapshot = load_snapshot()
    links = load_links()

    if args.add:
        url = normalize_url(args.add)
        if not url:
            raise SystemExit(f"Not a usable URL: {args.add}")
        if any(link["url"] == url for link in links):
            raise SystemExit(f"{url} is already in links.yaml — use --refresh {url}")

        print(f"Fetching {url}…")
        entry = fetch_entry(url, snapshot.get(url))
        snapshot[url] = entry

        if not entry.get("ok"):
            save_snapshot(snapshot)
            raise SystemExit(
                f"Could not fetch {url}: {entry.get('error')}\n"
                "Nothing added to links.yaml."
            )

        tags = [
            tag.strip()
            for chunk in args.tag
            for tag in chunk.split(",")
            if tag.strip()
        ]
        append_link(
            url,
            tags=tags,
            feed=args.feed or entry.get("feed") or "",
            note=args.note or "",
        )
        print(f"  added: {entry.get('title') or url}")

    if args.drop:
        target = normalize_url(args.drop)
        if not target:
            raise SystemExit(f"Not a usable URL: {args.drop}")
        if drop_link(target):
            print(f"  removed from links.yaml: {target}")
        else:
            print(f"  not in links.yaml: {target}")
        snapshot.pop(target, None)

    if args.refresh is not None:
        if args.refresh == "*":
            targets = [link["url"] for link in links]
        else:
            target = normalize_url(args.refresh)
            if not target:
                raise SystemExit(f"Not a usable URL: {args.refresh}")
            targets = [target]

        for url in targets:
            print(f"Fetching {url}…")
            entry = fetch_entry(url, snapshot.get(url))
            snapshot[url] = entry
            if entry.get("ok"):
                print(f"  ok: {entry.get('title') or url}")
            else:
                print(f"  failed: {entry.get('error')} (kept the last good copy)")

    if args.add or args.refresh is not None or args.drop:
        links = load_links()
        prune_images(snapshot, links)
        save_snapshot(snapshot)

    links = load_links()

    if args.check:
        check(links, snapshot)
        return

    for line in snapshot_notices(links, snapshot):
        print(line)

    if args.no_build:
        return

    if not links:
        print(
            "links.yaml has no entries. Add one: "
            "python3 build.py --add https://example.com/"
        )
        return

    build(links, snapshot)
    print("Done. Serve with: python3 -m http.server -d output 8000")


if __name__ == "__main__":
    main()
