"""
Idempotent RAG ingestion: a CLI with --dry-run and a pre-change
snapshot.

Sources, all read over HTTP from what is published (the live site is the
source of truth, so work taken off the site leaves the index too):
  1. Pages: crawl the published sitemap (https://aghoghomena.com/
     sitemap.xml, whose entries are on www.aghoghomena.com) and extract
     visible text.
  2. Résumé: the public PDF, text extracted with pypdf.
  3. Reading room: the cards at https://room.aghoghomena.com/cards.json,
     {"version": 1, "cards": [{"url", "title", "text"}]}, one source per
     card. Cards that point off room.aghoghomena.com are skipped.

The database's own Experience / Honour / Project rows are not read: they
still hold work that was taken off the site.

Everything is fetched before anything is written. If any source cannot
be read (network error, non-200, bad JSON, a wrong cards version, a PDF
with no text) or yields nothing at all (an empty sitemap, no usable
cards), the command changes nothing and exits non-zero, so an outage
never wipes part of the index.

Idempotency: each chunk's content_hash = sha256(source_url + chunk).
Unchanged chunks are skipped (no re-embed, no API spend). Chunks whose
source no longer produces them, including sources that are gone
altogether, are deleted; --dry-run lists them instead. The curation flag
(is_embedded) set in the admin is preserved across re-ingests while the
chunk's text is unchanged. Editing a page changes its chunks' hashes, so
the new chunks start included and need curating again.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from html.parser import HTMLParser
from io import BytesIO, StringIO
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from pypdf import PdfReader

from assistant.llm import LLMUnavailable, get_llm_client
from assistant.models import Document
from assistant.retrieval import clean_title

SITE = "https://aghoghomena.com"
SITEMAP = f"{SITE}/sitemap.xml"
SITE_HOSTS = {"aghoghomena.com", "www.aghoghomena.com"}
RESUME_URL = "https://www.aghoghomena.com/AkasukpeAghoghomena-Resume.pdf"
RESUME_TITLE = "Résumé"
ROOM_HOST = "room.aghoghomena.com"
CARDS_URL = f"https://{ROOM_HOST}/cards.json"
CARDS_VERSION = 1
CHUNK_CHARS = 1500
OVERLAP = 200
SKIP_PATH = re.compile(r"\.(xml|json|png|jpg|svg|ico|pdf)$", re.I)

# Contact details the assistant may give out. Mena chose: the site's email
# yes, a phone number never. Scrubbing the text before it is stored means
# the model never sees the number, so no question can talk it into one.
PUBLIC_EMAIL = "me@aghoghomena.com"
PHONE = re.compile(
    r"(?<![\w+])(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub_contact(text: str) -> str:
    """Phone numbers removed, any email address replaced by the public one."""
    text = PHONE.sub("", text)
    return EMAIL.sub(PUBLIC_EMAIL, text)


# The employer's internal product name appears in the public résumé. The
# site itself never names it, and the assistant should not either.
PRODUCT_NAME = re.compile(r"\bLumen\b")


def scrub(text: str) -> str:
    """Everything every source goes through before it is chunked."""
    return PRODUCT_NAME.sub("the agentic desktop app", scrub_contact(text))


# Elements whose text is never content: controls and code. Their whole
# subtree is dropped, along with anything marked aria-hidden.
_NOT_TEXT = {
    "nav", "button", "form", "dialog", "select", "script", "style",
    "noscript", "svg", "template",
}
# Site chrome when it sits outside <main>. Inside <main> a <header> is the
# article's own title block and an <aside> is a callout, so both stay.
_CHROME = {"header", "footer", "aside"}
# Elements with no end tag. They never open a subtree, so they never go
# on the stack.
_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}


class _Text(HTMLParser):
    """Visible text of a page, kept twice: from <main> and from <body>.

    Every page on the site wraps its content in <main>, and everything
    around it (the header, the menu, the footer with its suggested
    questions) repeats on every page. Indexing only <main> keeps that
    repeated text out of every chunk. A page with no <main> falls back to
    the body.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.main = StringIO()
        self.body = StringIO()
        self.saw_main = False
        # Open elements as (tag, drops_its_subtree, is_main).
        self._stack: list[tuple[str, bool, bool]] = []

    def _skipping(self) -> bool:
        return any(skip for _, skip, _ in self._stack)

    def _in_main(self) -> bool:
        return any(is_main for _, _, is_main in self._stack)

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            return
        a = dict(attrs)
        skip = (
            tag in _NOT_TEXT
            or (tag in _CHROME and not self._in_main())
            or (a.get("aria-hidden") or "").lower() == "true"
            or "hidden" in a
        )
        is_main = tag == "main"
        if is_main:
            self.saw_main = True
        self._stack.append((tag, skip, is_main))

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        # Close back to the matching element. Browsers forgive a missing
        # </p> or </li>, so the parser has to as well.
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                return

    def handle_data(self, data):
        if not data.strip() or self._skipping():
            return
        self.body.write(data.strip() + " ")
        if self._in_main():
            self.main.write(data.strip() + " ")


# Cloudflare rewrites email addresses in the served HTML to this
# placeholder (a script puts them back in a browser). The only address on
# the site is the public one.
CF_EMAIL = "[email\xa0protected]"
CF_EMAIL_PLAIN = "[email protected]"


def html_to_text(html: str) -> str:
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:
        return ""
    raw = p.main.getvalue() if p.saw_main else p.body.getvalue()
    raw = raw.replace(CF_EMAIL, PUBLIC_EMAIL).replace(CF_EMAIL_PLAIN, PUBLIC_EMAIL)
    return re.sub(r"\s+", " ", raw).strip()


def chunk_text(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= CHUNK_CHARS:
        return [text]
    out, start = [], 0
    while start < len(text):
        end = start + CHUNK_CHARS
        out.append(text[start:end].strip())
        start = end - OVERLAP
    return [c for c in out if c]


def _hash(source_url: str, chunk: str) -> str:
    return hashlib.sha256(
        (source_url + "\x1f" + chunk).encode("utf-8")
    ).hexdigest()


class Command(BaseCommand):
    help = "Ingest site content into the assistant's pgvector store."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--limit", type=int, default=0, help="cap pages (debug)"
        )

    # ---- source collection ------------------------------------------------

    def _fail(self, msg: str):
        self.stderr.write(msg)
        self.failures.append(msg)

    def _get(self, url: str) -> requests.Response:
        r = requests.get(url, timeout=20)
        if r.status_code != 200:
            raise OSError(f"HTTP {r.status_code}")
        return r

    def _sitemap_urls(self) -> list[str]:
        try:
            r = self._get(SITEMAP)
        except Exception as exc:
            self._fail(f"sitemap fetch failed: {exc}")
            return []
        urls = []
        try:
            root = ElementTree.fromstring(r.content)
            for loc in root.iter():
                if loc.tag.endswith("loc") and loc.text:
                    u = loc.text.strip()
                    parts = urlparse(u)
                    if parts.hostname not in SITE_HOSTS:
                        self.stderr.write(f"  skip off-site {u}")
                    elif parts.path.lower().endswith(".xml"):
                        # A nested sitemap is not read, so its pages are
                        # unseen rather than gone.
                        self._fail(f"nested sitemap not read: {u}")
                    elif not SKIP_PATH.search(parts.path):
                        urls.append(u)
        except ElementTree.ParseError as exc:
            self._fail(f"sitemap parse failed: {exc}")
            return []
        if not urls:
            self._fail("sitemap listed no pages")
        return sorted(set(urls))

    def _page_records(self, limit: int):
        urls = self._sitemap_urls()
        if limit:
            urls = urls[:limit]
        for u in urls:
            try:
                r = self._get(u)
            except Exception as exc:
                self._fail(f"page fetch failed: {u}: {exc}")
                continue
            text = scrub(html_to_text(r.text))
            title = ""
            m = re.search(r"<title>(.*?)</title>", r.text, re.I | re.S)
            if m:
                title = clean_title(html.unescape(m.group(1)))
            for c in chunk_text(text):
                yield u, title, c
            time.sleep(0.2)  # be polite to the site

    def _resume_records(self):
        try:
            r = self._get(RESUME_URL)
            pages = PdfReader(BytesIO(r.content)).pages
            text = " ".join(page.extract_text() or "" for page in pages)
        except Exception as exc:
            self._fail(f"resume could not be read: {exc}")
            return
        text = re.sub(r"\s+", " ", scrub(text)).strip()
        if not text:
            self._fail("resume has no extractable text")
            return
        for c in chunk_text(text):
            yield RESUME_URL, RESUME_TITLE, c

    def _card_records(self):
        try:
            data = self._get(CARDS_URL).json()
        except Exception as exc:
            self._fail(f"cards fetch failed: {exc}")
            return
        if not isinstance(data, dict) or data.get("version") != CARDS_VERSION:
            got = data.get("version") if isinstance(data, dict) else None
            self._fail(
                f"cards.json version {got!r} is not {CARDS_VERSION}; "
                "update ingest_site before ingesting it"
            )
            return
        cards = data.get("cards")
        if not isinstance(cards, list):
            self._fail("cards.json has no cards list")
            return
        found = 0
        for card in cards:
            if not isinstance(card, dict):
                self.stderr.write("  skip card that is not an object")
                continue
            url = card.get("url")
            url = url.strip() if isinstance(url, str) else ""
            parts = urlparse(url)
            # Only cards that live in the reading room. The netloc must be
            # the host itself, with no port or user info.
            if parts.scheme != "https" or parts.netloc.lower() != ROOM_HOST:
                self.stderr.write(f"  skip card off {ROOM_HOST}: {url!r}")
                continue
            text = card.get("text")
            if not isinstance(text, str):
                text = ""
            text = re.sub(r"\s+", " ", scrub(text)).strip()
            if not text:
                self.stderr.write(f"  skip empty card {url}")
                continue
            title = card.get("title")
            title = title.strip() if isinstance(title, str) else ""
            found += 1
            for c in chunk_text(text):
                yield url, title, c
        if not found:
            self._fail("cards.json had no usable cards")

    # ---- main -------------------------------------------------------------

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        before = Document.objects.count()
        snapshot = {
            "at": timezone.now().isoformat(),
            "documents_before": before,
            "embedded_before": Document.objects.filter(
                is_embedded=True
            ).count(),
        }
        self.stdout.write(f"snapshot: {json.dumps(snapshot)}")

        # Fail before the crawl, not after it, when no model is set up. A
        # dry run embeds nothing and needs none.
        try:
            client = None if dry else get_llm_client()
        except LLMUnavailable as exc:
            raise CommandError(str(exc)) from exc

        self.failures: list[str] = []
        records = list(self._page_records(opts["limit"]))
        records += list(self._resume_records())
        records += list(self._card_records())
        if self.failures:
            raise CommandError(
                f"{len(self.failures)} source(s) could not be read, so "
                "nothing was changed: " + "; ".join(self.failures)
            )
        self.stdout.write(f"collected {len(records)} chunk(s)")

        seen: set[str] = set()
        created = skipped = embedded = 0

        for source_url, title, chunk in records:
            h = _hash(source_url, chunk)
            seen.add(h)
            existing = Document.objects.filter(content_hash=h).first()
            if existing:
                skipped += 1
                if existing.embedding is None and not dry:
                    existing.embedding = client.embed(chunk).vector
                    existing.save(update_fields=["embedding"])
                    embedded += 1
                continue
            created += 1
            if dry:
                continue
            vec = client.embed(chunk).vector
            Document.objects.create(
                source_url=source_url[:500],
                title=title[:300],
                chunk=chunk,
                content_hash=h,
                embedding=vec,
            )
            embedded += 1

        stale = Document.objects.exclude(content_hash__in=seen)
        stale_n = stale.count()
        # A capped run did not read every page, so what it did not see is
        # unseen, not gone.
        if opts["limit"]:
            self.stderr.write(
                f"kept {stale_n} unseen chunk(s): not every page was read"
            )
            stale_n = 0
        else:
            counts: dict[str, int] = {}
            for url in stale.values_list("source_url", flat=True):
                counts[url] = counts.get(url, 0) + 1
            for url, n in sorted(counts.items()):
                verb = "would delete" if dry else "delete"
                self.stdout.write(f"  {verb} {n} chunk(s) from {url}")
            if not dry:
                stale.delete()

        self.stdout.write(
            self.style.SUCCESS(
                f"{'DRY-RUN ' if dry else ''}created={created} "
                f"skipped={skipped} embedded={embedded} "
                f"deleted_stale={stale_n} total={Document.objects.count()}"
            )
        )
