#!/usr/bin/env python3
"""Local image-review tool for the main site pages.

Run:   python3 scripts/image-review.py
Open:  http://127.0.0.1:8766/
       (HOST=<address> to listen on another interface, e.g. a VPN address)

Scans the root-level *.html pages for <img> tags, shows every image next to
the page it is on, and saves your verdicts to _image-review.json in the repo
root. Loopback only; nothing here is published by GitHub Pages (Jekyll skips
underscore-prefixed files).
"""
import json
import os
import re
import sys
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("PORT", "8766"))
# HOST: interface address to listen on. Default is loopback only; set it to a
# private (e.g. VPN) address to review from another device. There is no login.
HOST = os.environ.get("HOST", "127.0.0.1")
ALLOWED_HOSTS = {f"{HOST}:{PORT}"} | ({f"localhost:{PORT}"} if HOST == "127.0.0.1" else set())
REVIEW_FILE = os.path.join(ROOT, "_image-review.json")
UI_FILE = os.path.join(ROOT, "_image-review.html")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg")
SKIP_IMAGES = {"images/logo.svg", "images/logo copy.svg"}
MAX_BODY = 2 * 1024 * 1024


class PageParser(HTMLParser):
    """Collects <img> tags plus enough context to recognise each slot."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.images = []
        self.links = []
        self._in_title = False
        self._in_h2 = False
        self._pending = None  # index tile image waiting for its link/heading

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "img":
            src = (a.get("src") or "").strip()
            if src:
                img = {"src": src, "alt": a.get("alt") or "", "line": self.getpos()[0],
                       "linkHref": "", "heading": ""}
                self.images.append(img)
                self._pending = img
        elif tag == "a":
            href = a.get("href") or ""
            self.links.append(href)
            if self._pending is not None and not self._pending["linkHref"]:
                self._pending["linkHref"] = href
        elif tag == "h2":
            self._in_h2 = True
        elif tag == "article":
            self._pending = None

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "h2":
            self._in_h2 = False
        elif tag == "article":
            self._pending = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._in_h2 and self._pending is not None:
            self._pending["heading"] += data.strip()


def normalise_src(src):
    """Site-relative path for a root page's image src, or None if external."""
    if re.match(r"^[a-z]+:", src, re.I) or src.startswith("//"):
        return None
    return unquote(src.split("?")[0].split("#")[0]).lstrip("/")


def scan():
    pages = {}
    for name in sorted(os.listdir(ROOT)):
        if not name.endswith(".html") or name.startswith("_"):
            continue
        parser = PageParser()
        with open(os.path.join(ROOT, name), encoding="utf-8", errors="replace") as fh:
            parser.feed(fh.read())
        slots = []
        for img in parser.images:
            path = normalise_src(img["src"])
            if path is None or path in SKIP_IMAGES:
                continue
            n = sum(1 for s in slots if s["path"] == path)
            slots.append({
                "id": f"{name}|{path}|{n}",
                "page": name,
                "path": path,
                "src": img["src"],
                "alt": img["alt"],
                "line": img["line"],
                "linkHref": img["linkHref"] if name == "index.html" else "",
                "heading": img["heading"] if name == "index.html" else "",
                "exists": os.path.isfile(os.path.join(ROOT, path)),
            })
        pages[name] = {"file": name, "title": parser.title.strip() or name,
                       "slots": slots, "links": parser.links}

    # Order: index first, then pages in the order index links to them, then the rest.
    order = ["index.html"] if "index.html" in pages else []
    for href in pages.get("index.html", {}).get("links", []):
        href = href.split("#")[0]
        if href in pages and href not in order:
            order.append(href)
    linked = set(order)
    order += [p for p in pages if p not in linked]

    used = {s["path"] for p in pages.values() for s in p["slots"]}
    unused = []
    img_dir = os.path.join(ROOT, "images")
    for name in sorted(os.listdir(img_dir), key=str.lower):
        if name.lower().endswith(IMAGE_EXT):
            path = f"images/{name}"
            if path not in used and path not in SKIP_IMAGES:
                unused.append(path)

    out = []
    for name in order:
        p = pages[name]
        out.append({"file": name, "title": p["title"], "slots": p["slots"],
                    "linkedFromIndex": name in linked})
    return {"pages": out, "unused": unused}


def load_review():
    try:
        with open(REVIEW_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"slots": {}, "unused": {}}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def _host_ok(self):
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            self.send_error(403, "Bad Host header")
            return False
        return True

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            return
        path = urlsplit(self.path).path
        if path == "/":
            self.path = "/_image-review.html"
        elif path == "/api/data":
            return self._json({"scan": scan(), "review": load_review()})
        elif any(part.startswith(".") for part in path.split("/") if part):
            return self.send_error(404)
        super().do_GET()

    def do_HEAD(self):
        if self._host_ok():
            super().do_HEAD()

    def do_POST(self):
        if not self._host_ok():
            return
        origin = self.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc not in ALLOWED_HOSTS:
            return self.send_error(403, "Bad Origin")
        if urlsplit(self.path).path != "/api/review":
            return self.send_error(404)
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return self.send_error(415)
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self.send_error(400)
        if length <= 0 or length > MAX_BODY:
            return self.send_error(413)
        try:
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or not isinstance(data.get("slots"), dict) \
                    or not isinstance(data.get("unused"), dict):
                raise ValueError
        except ValueError:
            return self.send_error(400, "Invalid review JSON")
        tmp = REVIEW_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"slots": data["slots"], "unused": data["unused"]}, fh,
                      indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, REVIEW_FILE)
        self._json({"ok": True})

    def end_headers(self):
        if self.path.startswith("/_image-review"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        if args and "/api/" in str(args[0]):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Image review: http://{HOST}:{PORT}/  (Ctrl+C to stop)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
