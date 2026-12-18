#!/usr/bin/python3
# SPDX-License-Identifier: 0BSD
"""Read public research feeds and expose a local RSS feed, CLI, and JSON API."""

import argparse
import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import email.utils
import fcntl
import hashlib
import html
from html.parser import HTMLParser
import http.server
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as xml

CONFIG = Path(os.environ.get("RESEARCH_FEEDS_CONFIG", Path.home() / ".config/research-feeds/sources.json"))
DATA = Path(os.environ.get("RESEARCH_FEEDS_DATA", Path.home() / ".local/share/research-feeds"))
PORT = 8396
MAX_BODY = 4 * 1024 * 1024
SOURCE_TYPES = {"rss", "zig", "crossref", "github_search", "github_work"}
HTTP_HEADERS = {"User-Agent": "research-feeds/1.0 (RSS reader; one private installation)"}
ITEM_FIELDS = ("uid", "title", "url", "summary", "published", "detail")


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def time_string(value):
    if not value:
        return ""
    try:
        date = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            date = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return ""
    if date.tzinfo is None:
        date = date.replace(tzinfo=dt.timezone.utc)
    return date.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat()


class FeedText(HTMLParser):
    hidden_tags = {"script", "style", "template", "svg", "noscript"}

    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.rsplit(":", 1)[-1] in self.hidden_tags:
            self.hidden += 1

    def handle_endtag(self, tag):
        if self.hidden and tag.rsplit(":", 1)[-1] in self.hidden_tags:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def clean(value, limit=480):
    text = html.unescape(value or "")
    if "<" in text:
        parser = FeedText()
        parser.feed(text)
        parser.close()
        text = " ".join(parser.parts)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", text)
    return " ".join(text.split())[:limit]


def url_ok(url):
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" and bool(p.hostname) and not p.username and not p.password


def sources():
    values = json.loads(CONFIG.read_text())
    if not isinstance(values, list):
        raise ValueError("The sources config must be an array")
    seen = set()
    for s in values:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,78}", s["id"]) or s["id"] in seen:
            raise ValueError("Source IDs must be unique lowercase identifiers")
        if s["kind"] not in SOURCE_TYPES or not 30 <= s.get("minutes", 180) <= 43200:
            raise ValueError("Invalid source type or polling interval")
        if s["kind"] not in ("github_search", "github_work") and not url_ok(s["url"]):
            raise ValueError("Feed URLs must use HTTPS without embedded credentials")
        seen.add(s["id"])
    return values


@contextlib.contextmanager
def database(write=False):
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = DATA / "items.sqlite3"
    if write:
        db = sqlite3.connect(path, timeout=10)
    else:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        if write:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                  id TEXT PRIMARY KEY, attempted TEXT, last_ok TEXT, http INTEGER,
                  error TEXT, etag TEXT, modified TEXT, next_due TEXT
                );
                CREATE TABLE IF NOT EXISTS items (
                  source TEXT NOT NULL, uid TEXT NOT NULL, title TEXT NOT NULL,
                  url TEXT NOT NULL, summary TEXT NOT NULL, published TEXT NOT NULL,
                  detail TEXT NOT NULL, observed TEXT NOT NULL, PRIMARY KEY(source, uid)
                );
                CREATE INDEX IF NOT EXISTS items_recent ON items(published, observed);
            """)
        with db:
            yield db
    finally:
        db.close()


def item(title, url, summary="", published="", uid="", **detail):
    title = clean(title, 300)
    url = url.strip()
    if not title or not url_ok(url):
        return None
    p = urllib.parse.urlsplit(url)
    if p.hostname == "arxiv.org" and p.path.startswith("/abs/"):
        url = "https://arxiv.org" + re.sub(r"v[0-9]+$", "", p.path)
    else:
        url = urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, p.query, ""))
    return (uid or url, title, url, clean(summary), time_string(published), json.dumps(detail, sort_keys=True))


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def field(node, *names):
    for name in names:
        for child in node:
            if local_name(child.tag) == name:
                text = (xml.tostring(child, encoding="unicode", method="html") if len(child) else child.text or "").strip()
                if text:
                    return text
    return ""


def parse_feed(s, data):
    root = xml.fromstring(data)
    if local_name(root.tag) not in {"feed", "rss", "RDF"}:
        raise ValueError("The endpoint did not return RSS or Atom")
    for n in (v for v in root.iter() if local_name(v.tag) in {"entry", "item"}):
        link = next((k.attrib["href"] for k in n if local_name(k.tag) == "link"
                     and "href" in k.attrib and k.attrib.get("rel", "alternate") == "alternate"), "")
        link = urllib.parse.urljoin(s["url"], link or field(n, "link"))
        result = item(field(n, "title"), link, field(n, "summary", "description", "content"),
                      field(n, "published", "pubDate", "date", "updated"))
        if result:
            yield result


def parse_zig(data):
    for key, entry in json.loads(data).items():
        if not isinstance(entry, dict) or "date" not in entry:
            continue
        version = entry.get("version", key)
        notes = entry.get("notes") or entry.get("docs") or "https://ziglang.org/download/"
        result = item(f"Zig {version}" + (" development build" if key == "master" else ""),
                      notes, "", entry["date"], uid=f"zig:{version}", development=key == "master")
        if result:
            yield result


def parse_crossref(data):
    for entry in json.loads(data)["message"]["items"]:
        title = (entry.get("title") or [""])[0]
        parts = (entry.get("published", {}).get("date-parts") or [[]])[0]
        date = dt.date(*(parts + [1] * (3 - len(parts)))) if parts else None
        doi = entry.get("DOI")
        if doi:
            result = item(title, "https://doi.org/" + doi, entry.get("abstract", ""),
                          date.isoformat() if date else "", doi=doi)
            if result:
                yield result


def github(path, *fields):
    command = ["/usr/bin/gh", "api", "--hostname", "github.com", "--method", "GET", path, *fields]
    p = subprocess.run(command, capture_output=True, timeout=15, check=False)
    if p.returncode:
        match = re.search(rb"HTTP (\d{3})", p.stderr)
        raise urllib.error.HTTPError("https://api.github.com/" + path, int(match[1]) if match else 502,
                                     "GitHub request failed", {}, None)
    if len(p.stdout) > MAX_BODY:
        raise ValueError("GitHub response exceeded size limit")
    return json.loads(p.stdout)


def github_items(s):
    query = re.sub(r"\{(\d+)\}", lambda m: (now().date() - dt.timedelta(days=int(m[1]))).isoformat(), s["query"])
    if s["kind"] == "github_work":
        viewer = github("user")["login"]
        query = query.replace("{viewer}", viewer)
        rows = github("search/issues", "-f", f"q={query}", "-f", "sort=updated", "-F", "per_page=25")["items"]
        for rec in rows:
            result = item(rec["title"], rec["html_url"], "", rec["updated_at"], state=rec["state"])
            if result:
                yield result
        return
    rows = github("search/repositories", "-f", f"q={query}", "-f", "sort=stars", "-F", "per_page=25")["items"]
    for rec in rows:
        result = item(rec["full_name"], rec["html_url"], rec.get("description") or "",
                      rec["pushed_at"], language=rec.get("language"), stars=rec["stargazers_count"],
                      created=rec["created_at"], license=(rec.get("license") or {}).get("spdx_id"))
        if result:
            yield result


@dataclasses.dataclass
class Fetch:
    status: int | None
    items: list | None = None
    etag: str | None = None
    modified: str | None = None
    error: str | None = None
    retry_after: int = 0


def fetch(s, old):
    try:
        if s["kind"] in ("github_search", "github_work"):
            return Fetch(200, list(github_items(s)))
        headers = dict(HTTP_HEADERS)
        if old.get("etag"):
            headers["If-None-Match"] = old["etag"]
        if old.get("modified"):
            headers["If-Modified-Since"] = old["modified"]
        with urllib.request.urlopen(urllib.request.Request(s["url"], headers=headers), timeout=12) as response:
            if not url_ok(response.geturl()):
                raise ValueError("Feed redirect was not an HTTPS URL")
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ValueError("Feed exceeded size limit")
            if s["kind"] == "rss":
                rows = list(parse_feed(s, body))
            elif s["kind"] == "zig":
                rows = list(parse_zig(body))
            else:
                rows = list(parse_crossref(body))
            keywords = [word.casefold() for word in s.get("keywords", [])]
            if keywords:
                rows = [row for row in rows if any(word in (row[1] + " " + row[3]).casefold()
                                                   for word in keywords)]
            return Fetch(response.status, rows[: s.get("max_items", 45)], response.headers.get("ETag"),
                         response.headers.get("Last-Modified"))
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return Fetch(304, etag=old.get("etag"), modified=old.get("modified"))
        seconds = (exc.headers or {}).get("Retry-After", "")
        if seconds.isdecimal():
            delay = int(seconds)
        else:
            try:
                delay = max(0, int((email.utils.parsedate_to_datetime(seconds) - now()).total_seconds()))
            except (TypeError, ValueError):
                delay = 0
        return Fetch(exc.code, error=f"HTTP {exc.code}", retry_after=delay)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, xml.ParseError, subprocess.TimeoutExpired) as exc:
        return Fetch(None, error=type(exc).__name__)


def refresh(force, selected):
    active = sources()
    if selected:
        unknown = set(selected) - {s["id"] for s in active}
        if unknown:
            raise ValueError("Unknown source ID: " + ", ".join(sorted(unknown)))
        active = [s for s in active if s["id"] in selected]
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (DATA / "refresh.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "refresh already running"}))
            return
        with database(write=True) as db:
            existing = {row["id"]: dict(row) for row in db.execute("SELECT * FROM sources")}
        due = [s for s in active if force or (existing.get(s["id"], {}).get("next_due") or "") <= now().isoformat()]
        report = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            jobs = {pool.submit(fetch, s, {} if force else existing.get(s["id"], {})): s for s in due}
            for job in concurrent.futures.as_completed(jobs):
                s = jobs[job]
                value = job.result()
                tried = now()
                old = existing.get(s["id"], {})
                delay = max(60 * s.get("minutes", 180), value.retry_after)
                succeeded = not value.error
                with database(write=True) as db:
                    if value.items is not None:
                        db.executemany("""
                            INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(source,uid) DO UPDATE SET
                              title=excluded.title,url=excluded.url,summary=excluded.summary,
                              published=excluded.published,detail=excluded.detail
                        """, ((s["id"], *row, tried.isoformat()) for row in value.items))
                    db.execute("""
                        INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (s["id"], tried.isoformat(), tried.isoformat() if succeeded else old.get("last_ok"),
                          value.status, value.error, value.etag if succeeded else old.get("etag"),
                          value.modified if succeeded else old.get("modified"),
                          (tried + dt.timedelta(seconds=delay)).isoformat()))
                report.append({"id": s["id"], "http": value.status, "count": len(value.items or []), "error": value.error})
        print(json.dumps({"refreshed": len(due), "sources": sorted(report, key=lambda x: x["id"])}, indent=2))


def catalog():
    watches = sources()
    with database() as db:
        ran = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sources")}
        counts = {r["source"]: r["n"] for r in db.execute("SELECT source, count(*) n FROM items GROUP BY source")}
    return [{**s, **{k: v for k, v in ran.get(s["id"], {}).items() if k not in {"etag", "modified"}},
             "items": counts.get(s["id"], 0)} for s in watches]


def get_items(limit=30, query="", topic="", evidence="", source=""):
    active = {s["id"]: s for s in sources()
              if (not topic or s["topic"].lower() == topic.lower())
              and (not evidence or s["evidence"] == evidence)
              and (not source or s["id"] == source)}
    if not active:
        return []
    ids = ",".join("?" for _ in active)
    with database() as db:
        records = db.execute(f"""
          WITH filtered AS (
            SELECT *, row_number() OVER (
              PARTITION BY uid ORDER BY coalesce(nullif(published,''),observed) DESC, source ASC
            ) AS occurrence
            FROM items WHERE source IN ({ids})
              AND instr(lower(title || ' ' || summary), lower(?)) > 0
          )
          SELECT * FROM filtered WHERE occurrence=1
          ORDER BY coalesce(nullif(published,''),observed) DESC, title ASC LIMIT ?
        """, (*active, query, limit)).fetchall()
    return [{**{k: r[k] for k in ITEM_FIELDS if k != "detail"}, **json.loads(r["detail"]),
             "source": r["source"], "source_name": active[r["source"]]["title"],
             "topic": active[r["source"]]["topic"], "evidence": active[r["source"]]["evidence"],
             "observed": r["observed"]} for r in records]


def rss(rows):
    channel_doc = xml.Element("rss", version="2.0")
    channel = xml.SubElement(channel_doc, "channel")
    xml.SubElement(channel, "title").text = "Software research and upstream releases"
    xml.SubElement(channel, "link").text = f"http://127.0.0.1:{PORT}/"
    xml.SubElement(channel, "description").text = "Research papers, upstream releases, and project discovery"
    for rec in rows:
        node = xml.SubElement(channel, "item")
        xml.SubElement(node, "title").text = rec["title"]
        xml.SubElement(node, "link").text = rec["url"]
        guid = hashlib.sha256(rec["uid"].encode()).hexdigest()
        xml.SubElement(node, "guid", isPermaLink="false").text = "research-feeds:" + guid
        xml.SubElement(node, "description").text = f"{rec['source_name']} ({rec['evidence']})\n{rec['summary']}"
        xml.SubElement(node, "category").text = rec["topic"]
        xml.SubElement(node, "pubDate").text = email.utils.format_datetime(
            dt.datetime.fromisoformat(rec["published"] or rec["observed"]), usegmt=True)
    return xml.tostring(channel_doc, encoding="utf-8", xml_declaration=True)


def opml():
    root = xml.Element("opml", version="2.0")
    xml.SubElement(xml.SubElement(root, "head"), "title").text = "Direct RSS subscriptions"
    body = xml.SubElement(root, "body")
    for s in sources():
        if s["kind"] == "rss":
            xml.SubElement(body, "outline", text=s["title"], title=s["title"], type="rss", xmlUrl=s["url"])
    return xml.tostring(root, encoding="utf-8", xml_declaration=True)


class API(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def respond(self, payload, content_type="application/json; charset=utf-8", status=200):
        if isinstance(payload, (list, dict)):
            payload = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        request = urllib.parse.urlsplit(self.path)
        args = urllib.parse.parse_qs(request.query)
        def val(k, default=""):
            return args.get(k, [default])[0]
        try:
            if request.path in ("/v1/items", "/feed.xml"):
                limit = min(200, max(1, int(val("limit", "80" if request.path == "/feed.xml" else "30"))))
                items = get_items(limit, val("q"), val("topic"), val("evidence"), val("source"))
                if request.path == "/feed.xml":
                    self.respond(rss(items), "application/rss+xml; charset=utf-8")
                else:
                    self.respond({"items": items})
            elif request.path == "/v1/sources":
                self.respond({"sources": catalog()})
            elif request.path == "/subscriptions.opml":
                self.respond(opml(), "text/xml; charset=utf-8")
            elif request.path == "/health":
                subscriptions = catalog()
                healthy = sum(bool(x.get("last_ok")) and not x.get("error") for x in subscriptions)
                self.respond({"status": "ready", "healthy": healthy, "sources": len(subscriptions)})
            elif request.path == "/":
                self.respond({"rss": "/feed.xml", "json": "/v1/items", "sources": "/v1/sources", "opml": "/subscriptions.opml"})
            else:
                self.respond({"error": "unknown route"}, status=404)
        except ValueError:
            self.respond({"error": "invalid filters"}, status=400)
        except (OSError, sqlite3.Error):
            self.respond({"error": "cache unavailable"}, status=503)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    poll = commands.add_parser("refresh")
    poll.add_argument("--force", action="store_true")
    poll.add_argument("--source", action="append", default=[])
    for name in ("latest", "feed"):
        sub = commands.add_parser(name)
        sub.add_argument("--limit", type=int, default=30 if name == "latest" else 80)
        sub.add_argument("--query", "-q", default="")
        sub.add_argument("--topic", default="")
        sub.add_argument("--evidence", default="")
        sub.add_argument("--source", default="")
    commands.add_parser("sources")
    commands.add_parser("opml")
    commands.add_parser("serve")
    args = parser.parse_args()
    if args.command == "refresh":
        refresh(args.force, args.source)
    elif args.command in ("latest", "feed"):
        rows = get_items(min(200, max(1, args.limit)), args.query, args.topic, args.evidence, args.source)
        if args.command == "feed":
            sys.stdout.buffer.write(rss(rows))
        else:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif args.command == "sources":
        print(json.dumps(catalog(), ensure_ascii=False, indent=2))
    elif args.command == "opml":
        sys.stdout.buffer.write(opml())
    else:
        with http.server.ThreadingHTTPServer(("127.0.0.1", PORT), API) as server:
            server.serve_forever()


if __name__ == "__main__":
    main()
