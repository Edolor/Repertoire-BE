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
  4. Knowledge notes: assistant/knowledge/*.md in this repo, longer
     write-ups (research papers in plain words, say) that the site only
     links to. Each opens with frontmatter giving its title and the page
     it belongs to:
         ---
         title: IFRS Compliance Verification
         url: https://room.aghoghomena.com/publications/ifrs
         ---
     and is split at its "## " headings. The url must be https on
     aghoghomena.com, www.aghoghomena.com or room.aghoghomena.com, since
     it is what the sources frame links to; a note without one is skipped.

From the pages and cards it also writes two lists, every project and every
article by title. Search returns the passages closest to a question, never
one from each page, so "which articles has Mena written?" can only be
answered in full by a passage that names them all.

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
chunk's text is unchanged. Editing a page changes its chunks' hashes. If
every chunk of the source was excluded, the new ones start excluded too;
if only some were, the new ones start included and need curating again.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from html.parser import HTMLParser
from io import BytesIO, StringIO
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests
from django.conf import settings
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
KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "knowledge"
KNOWLEDGE_HOSTS = SITE_HOSTS | {ROOM_HOST}
# Chunks stay under CHUNK_CHARS, prefix included, so one passage is about
# one section. OVERLAP is how much of a long section's previous chunk the
# next one repeats. A section shorter than MIN_SECTION joins the next.
CHUNK_CHARS = 1200
OVERLAP = 150
MIN_SECTION = 200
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


# Names the public résumé mentions but the assistant must not repeat, such
# as an employer's internal product name. The words live in the server's
# settings (ASSISTANT_SCRUB_TERMS), never in this public code.
def _scrub_pattern(terms: list[str]) -> re.Pattern[str] | None:
    words = [re.escape(t) for t in terms if t]
    # Lookarounds rather than \b, which never matches next to a term that
    # starts or ends with punctuation ("Acme Corp.", "C++"). Case is ignored
    # so an all-caps heading in the résumé is caught too.
    pattern = r"(?<!\w)(?:" + "|".join(words) + r")(?!\w)"
    return re.compile(pattern, re.IGNORECASE) if words else None


def scrub(text: str) -> str:
    """Everything every source goes through before it is chunked."""
    text = scrub_contact(text)
    pattern = _scrub_pattern(settings.ASSISTANT_SCRUB_TERMS)
    return pattern.sub(settings.ASSISTANT_SCRUB_REPLACEMENT, text) if pattern else text


# The home page, the About page and the reference cards are about Mena and
# call Mena "he". Mena asked to be named instead, and the model copies what
# it reads, so in these sources (and only these: other posts tell other
# people's stories) the pronouns become the name before indexing. Visitors
# who open a source still see the original wording.
_ABOUT_MENA_PATHS = {"", "/", "/about", "/about/"}
_PRONOUN = re.compile(r"\b(he's|he|him|himself|his)\b", re.IGNORECASE)
_PRONOUN_NAME = {"he's": "Mena's", "he": "Mena", "him": "Mena", "himself": "Mena", "his": "Mena's"}


def is_about_mena(url: str) -> bool:
    parts = urlparse(url)
    host = parts.netloc.lower()
    if host == ROOM_HOST:
        return parts.path.startswith("/references/")
    return host in {"aghoghomena.com", "www.aghoghomena.com"} and parts.path in _ABOUT_MENA_PATHS


def name_for_pronouns(text: str) -> str:
    return _PRONOUN.sub(lambda m: _PRONOUN_NAME[m.group(0).lower().replace("\u2019", "'")], text)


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


_HEADINGS = {"h1": 1, "h2": 2, "h3": 3}


class _Text(HTMLParser):
    """Visible text of a page as a list of events, headings marked.

    Every page on the site wraps its content in <main>, and everything
    around it (the header, the menu, the footer with its suggested
    questions) repeats on every page. Each event records whether it came
    from inside <main>, so only that part is indexed. A page with no
    <main> falls back to the body.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.saw_main = False
        # [level, text, in_main]: level 0 is body text, 1 to 3 a heading.
        self.events: list[list] = []
        # Open elements as (tag, drops_its_subtree, is_main).
        self._stack: list[tuple[str, bool, bool]] = []

    def _skipping(self) -> bool:
        return any(skip for _, skip, _ in self._stack)

    def _in_main(self) -> bool:
        return any(is_main for _, _, is_main in self._stack)

    def _in_heading(self) -> bool:
        return any(tag in _HEADINGS for tag, _, _ in self._stack)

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
        if tag in _HEADINGS and not skip and not self._skipping():
            self.events.append([_HEADINGS[tag], "", is_main or self._in_main()])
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
        if self._in_heading() and self.events and self.events[-1][0]:
            self.events[-1][1] += data.strip() + " "
        else:
            self.events.append([0, data.strip() + " ", self._in_main()])


# Cloudflare rewrites email addresses in the served HTML to this
# placeholder (a script puts them back in a browser). The only address on
# the site is the public one.
CF_EMAIL = "[email\xa0protected]"
CF_EMAIL_PLAIN = "[email protected]"


def _clean(text: str) -> str:
    text = text.replace(CF_EMAIL, PUBLIC_EMAIL).replace(CF_EMAIL_PLAIN, PUBLIC_EMAIL)
    return re.sub(r"\s+", " ", text).strip()


def html_to_sections(html: str) -> list[tuple[list[str], str]]:
    """The page as (heading path, text) pairs, in reading order.

    The path holds the h2 and h3 above the text, outermost first. Text
    before the first h2 has an empty path.
    """
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:
        return []
    events = [e for e in p.events if e[2]] if p.saw_main else p.events
    sections: list[tuple[list[str], str]] = []
    path: list[str] = []
    buf: list[str] = []

    def flush():
        text = _clean("".join(buf))
        if text:
            sections.append((list(path), text))
        buf.clear()

    for level, text, _ in events:
        if not level:
            buf.append(text)
            continue
        flush()
        heading = _clean(text).rstrip("#").strip()
        if not heading:
            continue
        if level == 1:
            # The h1 is the page's title in other words. It starts the
            # page's text rather than the path, so the path holds the
            # section headings (h2, then h3) that give a passage context.
            path.clear()
            buf.append(heading + " ")
        else:
            path[level - 2:] = []
            path.extend([""] * (level - 2 - len(path)))
            path.append(heading)
    flush()
    return [([h for h in hp if h], t) for hp, t in sections]


def html_to_text(html: str) -> str:
    parts = []
    last: list[str] = []
    for path, text in html_to_sections(html):
        parts.extend(h for h in path if h not in last)
        parts.append(text)
        last = path
    return " ".join(parts)


# A line of the résumé that is all capitals ("EXPERIENCE", "SKILLS") is a
# section heading.
_CAPS_HEADING = re.compile(r"^[A-Z][A-Z &/,-]{3,40}$")


def text_to_sections(text: str) -> list[tuple[list[str], str]]:
    """Plain text with all-caps heading lines, as (path, text) pairs."""
    sections: list[tuple[list[str], str]] = []
    path: list[str] = []
    buf: list[str] = []
    for line in text.splitlines():
        if _CAPS_HEADING.match(line.strip()):
            if buf:
                sections.append((path, " ".join(buf)))
            path, buf = [line.strip().capitalize()], []
        else:
            buf.append(line)
    if buf:
        sections.append((path, " ".join(buf)))
    out = []
    for path, body in sections:
        body = re.sub(r"\s+", " ", body).strip()
        if body:
            out.append((path, body))
    return out


def _pieces(text: str, size: int) -> list[str]:
    """Sentences (or bullet points) of `text`, none longer than `size`.
    A sentence that is too long is cut at a space."""
    pieces: list[str] = []
    for s in re.split(r"(?<=[.!?])\s+|\s+(?=\u2022 )", text):
        while len(s) > size:
            cut = s.rfind(" ", 0, size)
            cut = cut if cut > size // 2 else size
            pieces.append(s[:cut].strip())
            s = s[cut:].strip()
        if s.strip():
            pieces.append(s.strip())
    return pieces


def _common(paths: list[list[str]]) -> list[str]:
    out: list[str] = []
    for level in zip(*paths):
        if len(set(level)) > 1:
            break
        out.append(level[0])
    return out


def _fold_short(sections):
    """Joins runs of short sections (a card title and its one-line
    summary, say) until each group is long enough to stand alone. Only
    sections under the same top-level heading are joined, and a group
    keeps only the headings its members share; the rest go into the text,
    so a passage never sits under a heading it does not belong to."""
    groups: list[list[tuple[list[str], str]]] = []
    current: list[tuple[list[str], str]] = []
    top = None

    def close():
        if not current:
            return
        if groups and (groups[-1][0][0][:1] or [""]) == [top] and sum(
            len(t) for _, t in current
        ) < MIN_SECTION:
            groups[-1].extend(current)
        else:
            groups.append(list(current))
        current.clear()

    for sec in sections:
        sec_top = sec[0][0] if sec[0] else ""
        if sec_top != top:
            close()
            top = sec_top
        current.append(sec)
        if sum(len(t) for _, t in current) >= MIN_SECTION:
            groups.append(list(current))
            current.clear()
    close()

    folded = []
    for group in groups:
        path = _common([p for p, _ in group])
        parts = []
        for p, t in group:
            extra = " > ".join(p[len(path):])
            if extra and extra[-1] not in ".!?:":
                extra += "."
            parts.append(f"{extra} {t}" if extra else t)
        folded.append((path, " ".join(parts)))
    return folded


def chunk_sections(
    title: str, sections: list[tuple[list[str], str]]
) -> list[str]:
    """Chunks under CHUNK_CHARS, each starting with "Title > Heading".

    Long sections are split between sentences, and each piece after the
    first repeats the last sentence of the one before it when that fits
    in OVERLAP.
    """
    chunks: list[str] = []
    for path, text in _fold_short(sections):
        prefix = " > ".join(([title] if title else []) + [h for h in path if h != title])
        room = CHUNK_CHARS - len(prefix) - 1
        body: list[str] = []
        for piece in _pieces(text, room - OVERLAP):
            if body and len(" ".join(body + [piece])) > room:
                chunks.append("\n".join(filter(None, [prefix, " ".join(body)])))
                tail = body[-1:] if len(body[-1]) <= OVERLAP else []
                body = tail
            body.append(piece)
        if body:
            chunks.append("\n".join(filter(None, [prefix, " ".join(body)])))
    return chunks


def _hash(source_url: str, chunk: str) -> str:
    return hashlib.sha256(
        (source_url + "\x1f" + chunk).encode("utf-8")
    ).hexdigest()


_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def parse_note(text: str) -> tuple[dict, list[tuple[list[str], str]]]:
    """Frontmatter fields and the body as (path, text) sections, split at
    "## " headings."""
    meta: dict[str, str] = {}
    m = _FRONTMATTER.match(text)
    if m:
        for line in m.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip().lower()] = value.strip().strip("\"'")
        text = text[m.end():]
    sections: list[tuple[list[str], str]] = []
    path: list[str] = []
    buf: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if "".join(buf).strip():
                sections.append((path, " ".join(buf)))
            path, buf = [line[3:].strip()], []
        elif not line.startswith("# "):
            buf.append(line)
    if "".join(buf).strip():
        sections.append((path, " ".join(buf)))
    return meta, [(p, re.sub(r"\s+", " ", t).strip()) for p, t in sections]


# What goes in each list: its title, the page it links to, how the passage
# opens, and the addresses whose titles it holds.
LISTS = (
    (
        "All projects",
        "https://www.aghoghomena.com/work",
        "Complete list of the projects Mena has built or worked on that have a page on the site",
        re.compile(
            r"https://(?:(?:www\.)?aghoghomena\.com/work|room\.aghoghomena\.com/projects)/[^/]+/?$"
        ),
    ),
    (
        "All articles",
        "https://www.aghoghomena.com/writing",
        "Complete list of the articles Mena has written and published on the site",
        re.compile(r"https://(?:www\.)?aghoghomena\.com/writing/[^/]+/?$"),
    ),
)


def list_records(records):
    """One passage naming every project and one naming every article.

    A project can have a page and a reading-room card. They count as one
    when their names match up to the first colon ("Reelkit: a video
    editor..." and "reelkit"), and the page's fuller title is kept."""
    for title, url, opening, belongs in LISTS:
        names: dict[str, str] = {}
        for source_url, name, _ in records:
            name = name.strip().rstrip(".")
            if not name or not belongs.match(source_url):
                continue
            key = name.split(":")[0].strip().casefold()
            if len(name) > len(names.get(key, "")):
                names[key] = name
        if not names:
            continue
        text = f"{opening}, {len(names)} in all. " + " ".join(
            f"{n}." for n in names.values()
        )
        for c in chunk_sections(title, [([], text)]):
            yield url, title, c


def _embed_document(client, title: str, chunk: str) -> list[float]:
    return client.embed(
        chunk, task_type="RETRIEVAL_DOCUMENT", title=title or None
    ).vector


def _starts_included(source_url: str) -> bool:
    """False when the owner has switched the whole source off, so an edit to
    the page does not bring it back. Read when the chunk is stored, since
    the console can switch a source while this runs."""
    flags = set(
        Document.objects.filter(source_url=source_url).values_list(
            "is_embedded", flat=True
        )
    )
    return not flags or True in flags


class Command(BaseCommand):
    help = "Ingest site content into the assistant's pgvector store."
    # A dict the console passes to call_command, filled in with what changed.
    stealth_options = ("changes",)

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument(
            "--reembed",
            action="store_true",
            help="embed unchanged chunks again (after changing the "
            "embedding model or provider); if it stops part way, run it again",
        )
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
            title = ""
            m = re.search(r"<title>(.*?)</title>", r.text, re.I | re.S)
            if m:
                title = clean_title(html.unescape(m.group(1)))
            sections = [
                (path, scrub(text)) for path, text in html_to_sections(r.text)
            ]
            if is_about_mena(u):
                sections = [(path, name_for_pronouns(text)) for path, text in sections]
            for c in chunk_sections(title, sections):
                yield u, title, c
            time.sleep(0.2)  # be polite to the site

    def _resume_records(self):
        try:
            r = self._get(RESUME_URL)
            pages = PdfReader(BytesIO(r.content)).pages
            text = "\n".join(page.extract_text() or "" for page in pages)
        except Exception as exc:
            self._fail(f"resume could not be read: {exc}")
            return
        sections = text_to_sections(scrub(text))
        if not sections:
            self._fail("resume has no extractable text")
            return
        for c in chunk_sections(RESUME_TITLE, sections):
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
            if is_about_mena(url):
                text = name_for_pronouns(text)
            if not text:
                self.stderr.write(f"  skip empty card {url}")
                continue
            title = card.get("title")
            title = title.strip() if isinstance(title, str) else ""
            found += 1
            # Most cards open with their own title; no need to say it twice.
            head = "" if text.startswith(title) else title
            for c in chunk_sections(head, [([], text)]):
                yield url, title, c
        if not found:
            self._fail("cards.json had no usable cards")

    def _knowledge_records(self):
        if not KNOWLEDGE_DIR.is_dir():
            return
        for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
            try:
                meta, sections = parse_note(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                self._fail(f"knowledge note {path.name} could not be read: {exc}")
                continue
            url = meta.get("url", "")
            parts = urlparse(url)
            # Same rule as the sources frame: the whole netloc must be one
            # of the site's hosts, no port and no user info.
            if parts.scheme != "https" or parts.netloc.lower() not in KNOWLEDGE_HOSTS:
                self.stderr.write(f"  skip knowledge note {path.name}: url {url!r}")
                continue
            title = meta.get("title", "")
            sections = [(p, scrub(t)) for p, t in sections]
            for c in chunk_sections(title, sections):
                yield url, title, c

    # ---- main -------------------------------------------------------------

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        if opts["reembed"] and opts["limit"]:
            raise CommandError(
                "--reembed needs every page: with --limit the rest would keep "
                "vectors from the old model"
            )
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
        records += list(self._knowledge_records())
        if self.failures:
            raise CommandError(
                f"{len(self.failures)} source(s) could not be read, so "
                "nothing was changed: " + "; ".join(self.failures)
            )
        # A capped run has not seen every page, so its lists would be short.
        if not opts["limit"]:
            records += list(list_records(records))
        self.stdout.write(f"collected {len(records)} chunk(s)")

        seen: set[str] = set()
        created = skipped = embedded = unchanged = 0
        # One entry per source that gains or loses chunks.
        sources: dict[str, dict] = {}
        gained_included: set[str] = set()

        def source(url: str, title: str) -> dict:
            return sources.setdefault(
                url,
                {"url": url, "title": title, "added": 0, "removed": 0, "excluded_lost": 0},
            )

        for source_url, title, chunk in records:
            h = _hash(source_url, chunk)
            if h in seen:
                # The same text twice on one page is stored once.
                skipped += 1
                continue
            seen.add(h)
            existing = Document.objects.filter(content_hash=h).first()
            if existing:
                skipped += 1
                unchanged += 1
                if (existing.embedding is None or opts["reembed"]) and not dry:
                    existing.embedding = _embed_document(client, title, chunk)
                    existing.save(update_fields=["embedding"])
                    embedded += 1
                continue
            created += 1
            url = source_url[:500]
            source(url, title[:300])["added"] += 1
            vec = None if dry else _embed_document(client, title, chunk)
            included = _starts_included(url)
            if included:
                gained_included.add(url)
            if dry:
                continue
            Document.objects.create(
                source_url=url,
                title=title[:300],
                chunk=chunk,
                content_hash=h,
                is_embedded=included,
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
            for url, title, included in stale.values_list(
                "source_url", "title", "is_embedded"
            ):
                row = source(url, title)
                row["removed"] += 1
                if not included and url in gained_included:
                    row["excluded_lost"] += 1
            for url, row in sorted(sources.items()):
                if row["removed"]:
                    verb = "would delete" if dry else "delete"
                    self.stdout.write(f"  {verb} {row['removed']} chunk(s) from {url}")
            if not dry:
                stale.delete()

        if opts.get("changes") is not None:
            opts["changes"].update(
                sources=[sources[url] for url in sorted(sources)],
                added=created,
                removed=stale_n,
                unchanged=unchanged,
            )
        self.stdout.write(
            self.style.SUCCESS(
                f"{'DRY-RUN ' if dry else ''}created={created} "
                f"skipped={skipped} embedded={embedded} "
                f"deleted_stale={stale_n} total={Document.objects.count()}"
            )
        )
