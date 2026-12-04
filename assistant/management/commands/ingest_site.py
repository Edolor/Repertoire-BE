"""
Idempotent RAG ingestion: a CLI with --dry-run and a pre-change
snapshot.

Sources:
  1. Prose pages: crawl the published sitemap (https://aghoghomena.com/
     sitemap.xml) and extract visible text. Keeps this command ignorant
     of frontend internals; the live site is the source of truth.
  2. Structured data: about.Experience / about.Honour / project.Project
     read directly from this project's ORM (no self-HTTP).

Idempotency: each chunk's content_hash = sha256(source_url + chunk).
Unchanged chunks are skipped (no re-embed, no API spend). Chunks whose
source no longer produces them are deleted. The curation flag
(is_embedded) set in the admin is preserved across re-ingests while the
chunk's text is unchanged. Editing a page changes its chunks' hashes, so
the new chunks start included and need curating again.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from html.parser import HTMLParser
from io import StringIO
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from assistant.llm import LLMUnavailable, get_llm_client
from assistant.models import Document

SITE = "https://aghoghomena.com"
SITEMAP = f"{SITE}/sitemap.xml"
SITE_HOSTS = {"aghoghomena.com", "www.aghoghomena.com"}
CHUNK_CHARS = 1500
OVERLAP = 200
SKIP_PATH = re.compile(r"\.(xml|json|png|jpg|svg|ico|pdf)$", re.I)


class _Text(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg"}

    def __init__(self):
        super().__init__()
        self.out = StringIO()
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.out.write(data.strip() + " ")


def html_to_text(html: str) -> str:
    p = _Text()
    try:
        p.feed(html)
    except Exception:
        return ""
    return re.sub(r"\s+", " ", p.out.getvalue()).strip()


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

    def _sitemap_urls(self) -> list[str]:
        try:
            r = requests.get(SITEMAP, timeout=20)
            r.raise_for_status()
        except Exception as exc:
            self.stderr.write(f"sitemap fetch failed: {exc}")
            self.fetch_failed = True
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
                        self.stderr.write(f"  skip nested sitemap {u}")
                        self.fetch_failed = True
                    elif not SKIP_PATH.search(parts.path):
                        urls.append(u)
        except ElementTree.ParseError as exc:
            self.stderr.write(f"sitemap parse failed: {exc}")
            self.fetch_failed = True
        if not urls:
            self.fetch_failed = True
        return sorted(set(urls))

    def _page_records(self, limit: int):
        urls = self._sitemap_urls()
        if limit:
            urls = urls[:limit]
        for u in urls:
            try:
                r = requests.get(u, timeout=20)
                r.raise_for_status()
            except Exception as exc:
                self.stderr.write(f"  skip {u}: {exc}")
                self.fetch_failed = True
                continue
            text = html_to_text(r.text)
            title = ""
            m = re.search(r"<title>(.*?)</title>", r.text, re.I | re.S)
            if m:
                title = re.sub(r"\s+", " ", m.group(1)).strip()
            for c in chunk_text(text):
                yield u, title, c
            time.sleep(0.2)  # be polite to the site

    def _orm_records(self):
        from about.models import Experience, Honour
        from project.models import Project

        for e in Experience.objects.all():
            url = f"{SITE}/about#experience-{e.pk}"
            txt = (
                f"{e.get_type_display()}: {e.institution} ({e.location}). "
                f"{e.about}. {e.start_date} to {e.end_date or 'present'}."
            )
            yield url, f"{e.institution} - {e.about}", txt

        for h in Honour.objects.all():
            url = f"{SITE}/about#honour-{h.pk}"
            txt = (
                f"{h.get_type_display()}: {h.title}. {h.about}. "
                f"{h.sub_about}. Issued {h.issue_date}."
            )
            yield url, h.title, txt

        for p in Project.objects.all():
            url = p.live_url or f"{SITE}/work"
            txt = (
                f"Project: {p.title}. {p.description} "
                f"Domain: {p.get_domain_display()}. Role: {p.get_role_display()}."
            )
            for c in chunk_text(txt):
                yield url, p.title, c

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

        self.fetch_failed = False
        records = list(self._page_records(opts["limit"]))
        records += list(self._orm_records())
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
        # A page that could not be fetched is not a page that was removed.
        # Keep its chunks until a run that reads every page.
        if self.fetch_failed or opts["limit"]:
            self.stderr.write(
                f"kept {stale_n} unseen chunk(s): not every page was read"
            )
            stale_n = 0
        elif not dry:
            stale.delete()

        self.stdout.write(
            self.style.SUCCESS(
                f"{'DRY-RUN ' if dry else ''}created={created} "
                f"skipped={skipped} embedded={embedded} "
                f"deleted_stale={stale_n} total={Document.objects.count()}"
            )
        )
