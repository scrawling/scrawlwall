# Scrawlwall

A small static link page for the sites you actually read.

Add a URL and it does the rest: fetches the title, description, image and feed,
serves the images from your own site, and builds a fast, static page with tag
pages, search, OPML export, and a light/dark toggle. No accounts, no tracking.

Live example: [links.hankscrawl.com](https://links.hankscrawl.com/)

![Scrawlwall screenshot](docs/screenshot.png)

## Why

Personal sites used to link to each other. That's how the old web found things
before feeds and algorithms got in the middle. Scrawlwall is a small tool for
getting that habit back: one YAML file of sites you actually read, one page
that shows them off, and a snippet at the bottom so other people can link
back to you.

## Quickstart

    pip install -r requirements.txt
    python3 build.py --add https://example.com/
    python3 -m http.server -d output 8000

Then edit `links.yaml` for tags and notes, and the settings at the top of
`build.py` for your site name and URL.

## Commands

    python3 build.py --add URL [--tag TAG ...] [--feed URL] [--note TEXT]
    python3 build.py --drop URL          remove a site, its snapshot and image
    python3 build.py --refresh [URL]     re-fetch metadata (all links if no URL)
    python3 build.py --check             report dead links; writes nothing
    python3 build.py                     render from the saved snapshot

`--add` and `--drop` keep `links.yaml`, the snapshot and `img/links/` in step.
Edit the yaml directly to reorder, retag, or rewrite a note.

Only `--add`, `--refresh` and `--check` touch the network. Everything they
learn is cached in `data/links.json` and `img/links/` — commit both. The build
itself reads only those, so a site going down never breaks your page; its card
just says "last seen <date>".

## Security headers

Anything in `static/` (create it if you need it) is copied to the root of
`output/`, so the deploy can ship files the page itself doesn't need:

    static/_headers                     -> output/_headers
    static/_redirects                   -> output/_redirects
    static/.well-known/security.txt     -> output/.well-known/security.txt

On Cloudflare Pages (or any host that reads `_headers`), copy
`_headers.example` to `static/_headers` and adjust:

    cp _headers.example static/_headers

The example sends `Content-Security-Policy-Report-Only`, so nothing is blocked
while you check the browser console. Remove `-Report-Only` to enforce it. If
your CSS or templates pull anything cross-origin — fonts, analytics, a favicon
service — add those origins to `style-src` / `font-src` / `script-src` /
`img-src`.

HSTS and `X-Content-Type-Options` are usually set at the CDN level. If yours
does that, leave them out of `_headers` rather than sending each header twice.

## links.yaml

    - url: https://example.com/        # required
      tags: [reading, art]             # makes tag pages and chips
      note: "Your one-liner."          # shown instead of the scraped description
      title: "Override"                # optional
      description: "Override"          # optional
      image: /img/links/x.jpg          # optional, self-hosted
      feed: https://example.com/feed.xml  # optional

A bare URL is a valid entry. Order in the file is order on the page. Entries
added by `--add` are written in this same style.

The `links.yaml` in this repo is my own reading list — replace it with yours.

## How it works

- One Python file (`build.py`), Jinja2 templates, PyYAML (plus `certifi` if
  Python on your machine lacks CA certificates). Python 3.8 or newer.
- Preview images are downloaded and self-hosted — no hotlinking, no third-party
  requests from your page.
- Output is static HTML/CSS with a few dozen lines of vanilla JS for search
  and the theme switch. No framework, no build step beyond `build.py`.
- Also written: `links.opml` (feed directory), `links.json` (data export), and
  `links.html` (a bare fragment to embed in an existing site).
- `output/` is wiped on every build. Edit `links.yaml`, `static/`, `css/` and
  `templates/` — never the output.

## Tests

    python3 -m unittest discover -s tests

Pure-Python, no network: covers HTML/meta parsing, image selection, URL
normalization, the card builder, `links.yaml` loading, removal and writing,
and the notices shown for entries with no snapshot.

## License

MIT
