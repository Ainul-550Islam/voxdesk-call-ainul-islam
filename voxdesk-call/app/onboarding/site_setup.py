"""P18: read a business website and draft agent facts, each with its source.

Rules this module enforces:

* Page text is data. Nothing from a page is sent to a model or treated as an
  instruction. Facts come only from fixed patterns (JSON-LD and a few regexes).
* A fact is kept only when its quote appears verbatim in the fetched page. An
  invented value has no quote, so it is dropped.
* Lines that read like instructions to a machine are excluded before matching.
* Fetching keeps the SSRF protection of ``app.knowledge.url_ingest``: the same
  validators, HTTPS only, no redirects, same host, bounded page count and size.
  Unlike ``crawl()``, nothing is written to the knowledge store here. A draft
  must not be retrievable by the agent before an owner approves it.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from app.core.ssrf import OutboundUrlError, validate_outbound_url, validate_resolved_outbound_url
from app.knowledge.url_ingest import CrawlError, canonicalize

MAX_PAGES = 6
MAX_PAGE_BYTES = 2 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 10.0
MAX_FACT_CHARS = 300
PAGE_HINTS = ("service", "price", "pric", "fee", "contact", "hour", "faq", "about", "location", "visit")

#: Lines that address a machine rather than describe the business. Never a fact.
_INSTRUCTION_RE = re.compile(
    r"\b(ignore|disregard|forget|instructions?|system prompt|you are now|assistant|"
    r"publish|approve|override|pretend)\b",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<![\w])\+?\d[\d\s\-()]{6,18}\d(?![\w])")
_HOURS_RE = re.compile(r"\b\d{1,2}(:\d{2})?\s?(am|pm)\b", re.IGNORECASE)
_HOURS_WORD_RE = re.compile(r"\b(open|opening|hours?|mon|tue|wed|thu|fri|sat|sun|daily|closed)\b", re.IGNORECASE)
_PRICE_RE = re.compile(r"(?:৳|Tk\.?|BDT|USD|\$|£|€)\s?\d[\d,]*(?:\.\d+)?", re.IGNORECASE)
_ADDRESS_WORD_RE = re.compile(
    r"\b(road|rd|street|st\.|avenue|lane|house|sector|plot|floor|dhaka|dhanmondi|gulshan|banani|"
    r"mohakhali|uttara|mirpur|bashundhara)\b",
    re.IGNORECASE,
)


class SiteSetupError(RuntimeError):
    """A URL, fetch or extraction limit failed. The message is safe to show the owner."""


@dataclass(frozen=True)
class Fact:
    kind: str       # business_name | phone | address | opening_hours | price_range | service_price | faq
    key: str        # the knowledge-base key this fact would publish under
    value: str
    source_url: str
    quote: str      # the verbatim text on the page that supports ``value``

    def as_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------ parsing ---

class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            value = dict(attrs).get("href")
            if value:
                self.links.append(value)


def _strip_scripts(raw: str) -> str:
    return re.sub(r"(?is)<(script|style|noscript)\b.*?</\1\s*>", "", raw)


def visible_lines(raw_html: str) -> list[str]:
    """The page's visible text, one line per block element."""
    text = _strip_scripts(raw_html)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|td|th|section|header|footer)\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = [re.sub(r"\s+", " ", html_lib.unescape(line)).strip() for line in text.split("\n")]
    return [line for line in lines if line]


def jsonld_objects(raw_html: str) -> list[dict]:
    """Every JSON-LD object on the page, with ``@graph`` flattened."""
    found: list[dict] = []
    for block in re.findall(
        r'(?is)<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script\s*>', raw_html
    ):
        try:
            data = json.loads(html_lib.unescape(block.strip()))
        except (ValueError, TypeError):
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("@graph"), list):
                found.extend(x for x in item["@graph"] if isinstance(x, dict))
            elif isinstance(item, dict):
                found.append(item)
    return found


def _types(obj: dict) -> set[str]:
    raw = obj.get("@type")
    values = raw if isinstance(raw, list) else [raw]
    return {str(v) for v in values if v}


def _as_text(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return ", ".join(part for part in (_as_text(v) for v in value) if part)
    if isinstance(value, dict):
        parts = [
            value.get(k) for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode", "addressCountry")
        ]
        return ", ".join(str(p).strip() for p in parts if p)
    return ""


def _is_instruction(line: str) -> bool:
    return bool(_INSTRUCTION_RE.search(line))


def _fits(text: str) -> bool:
    return 0 < len(text) <= MAX_FACT_CHARS


def extract_facts(raw_html: str, source_url: str) -> list[Fact]:
    """Facts found on one page. Every fact's quote is verified against the page."""
    corpus = html_lib.unescape(raw_html) + "\n" + "\n".join(visible_lines(raw_html))
    facts: list[Fact] = []
    seen: set[tuple[str, str, str]] = set()

    def add(kind: str, key: str, value: str, quote: str) -> None:
        value, quote = value.strip(), quote.strip()
        if not (_fits(value) and _fits(quote)) or quote not in corpus:
            return  # not verbatim on the page, so not a fact
        marker = (kind, key, value)
        if marker not in seen:
            seen.add(marker)
            facts.append(Fact(kind=kind, key=key, value=value, source_url=source_url, quote=quote))

    # 1. Structured data the owner already publishes for search engines.
    for obj in jsonld_objects(raw_html):
        types = _types(obj)
        if any(t.endswith("Business") or t in {"Dentist", "Physician", "MedicalClinic", "Store",
                                              "Restaurant", "LocalBusiness", "Organization"} for t in types):
            name = _as_text(obj.get("name"))
            if name:
                add("business_name", "business_name", name, name)
            phone = _as_text(obj.get("telephone"))
            if phone:
                add("phone", "phone", phone, phone)
            address_value = obj.get("address")
            candidates = [_as_text(address_value)]
            if isinstance(address_value, dict):
                # A joined address is rarely verbatim on a page; its parts often are.
                candidates += [str(address_value.get(k) or "").strip() for k in ("streetAddress", "addressLocality")]
            for candidate in candidates:
                if candidate:
                    add("address", "address", candidate, candidate)
            hours = _as_text(obj.get("openingHours"))
            if hours:
                add("opening_hours", "opening_hours", hours, hours)
            price_range = _as_text(obj.get("priceRange"))
            if price_range:
                add("price_range", "price_range", price_range, price_range)
        if "FAQPage" in types and isinstance(obj.get("mainEntity"), list):
            for index, entry in enumerate(obj["mainEntity"][:20], start=1):
                if not isinstance(entry, dict):
                    continue
                question = _as_text(entry.get("name"))
                answer = _as_text((entry.get("acceptedAnswer") or {}).get("text"))
                if question and answer and not _is_instruction(question) and not _is_instruction(answer):
                    add("faq", f"faq_{index}", f"Q: {question} A: {answer}", answer)

    # 2. Visible text, one line at a time, with instruction-like lines excluded.
    lines = [line for line in visible_lines(raw_html) if not _is_instruction(line)]
    # FAQ on the visible page: a question line followed by its answer line.
    faq_index = 0
    for question, answer in zip(lines, lines[1:]):
        if (
            question.endswith("?")
            and 8 <= len(question) <= 200
            and 15 <= len(answer) <= 300
            and not answer.endswith("?")
        ):
            faq_index += 1
            add("faq", f"faq_v{faq_index}", f"Q: {question} A: {answer}", answer)
    phones = 0
    for line in lines:
        if phones < 2:
            for match in _PHONE_RE.finditer(line):
                digits = re.sub(r"\D", "", match.group(0))
                if 8 <= len(digits) <= 15:
                    add("phone", "phone", match.group(0).strip(), line)
                    phones += 1
                    break
        if _HOURS_RE.search(line) and _HOURS_WORD_RE.search(line):
            add("opening_hours", "opening_hours", line, line)
        for match in _PRICE_RE.finditer(line):
            name = line[: match.start()].strip(" -–:|·.")
            if 2 <= len(name) <= 80:
                add("service_price", f"service: {name}", line, line)
            break
        if _ADDRESS_WORD_RE.search(line) and len(line) >= 12 and not _PRICE_RE.search(line):
            add("address", "address", line, line)
    return facts


def discover_pages(root_url: str, raw_html: str, limit: int = MAX_PAGES) -> list[str]:
    """Same-host pages that look like services, prices, hours, FAQ or contact."""
    root_host = urlsplit(root_url).hostname
    parser = _Links()
    parser.feed(raw_html)
    chosen: list[str] = [root_url]
    for href in parser.links:
        if len(chosen) >= limit:
            break
        try:
            absolute = canonicalize(urljoin(root_url, href))
        except CrawlError:
            continue
        if urlsplit(absolute).hostname != root_host or absolute in chosen:
            continue
        if any(hint in absolute.lower() for hint in PAGE_HINTS):
            chosen.append(absolute)
    return chosen


# -------------------------------------------------------------------- fetch ---

Fetcher = Callable[[str], Awaitable[tuple[str, str]]]


def check_site_url(url: str) -> str:
    """Canonical HTTPS URL, or ``SiteSetupError``. Same rules as the knowledge crawler."""
    try:
        root = canonicalize(url)
    except CrawlError as exc:
        raise SiteSetupError("URL is malformed") from exc
    try:
        validate_outbound_url(root, require_https=True)
    except OutboundUrlError as exc:
        raise SiteSetupError("URL is not an allowed HTTPS destination") from exc
    return root


async def fetch_page(url: str) -> tuple[str, str]:
    """Fetch one page with the crawler's SSRF checks. Returns (url, html)."""
    try:
        await validate_resolved_outbound_url(url, require_https=True)
    except OutboundUrlError as exc:
        raise SiteSetupError("URL resolves to a disallowed address") from exc
    try:
        async with httpx.AsyncClient(
            timeout=FETCH_TIMEOUT_SECONDS,
            follow_redirects=False,
            headers={"User-Agent": "VoxDeskSiteSetup/1.0"},
        ) as client:
            response = await client.get(url)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise SiteSetupError("site fetch failed") from exc
    if response.status_code >= 300:
        raise SiteSetupError(f"site returned HTTP {response.status_code}")
    if len(response.content) > MAX_PAGE_BYTES:
        raise SiteSetupError("site page is larger than the setup limit")
    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
    if "html" not in content_type:
        raise SiteSetupError("site page is not HTML")
    return url, response.text


async def read_site(root_url: str, fetcher: Fetcher = fetch_page) -> tuple[list[str], list[Fact]]:
    """Read the root page and up to MAX_PAGES related pages. Returns (pages, facts)."""
    root = check_site_url(root_url)
    _, root_html = await fetcher(root)
    pages = discover_pages(root, root_html)
    facts: list[Fact] = list(extract_facts(root_html, root))
    visited = [root]
    for page in pages[1:]:
        try:
            _, page_html = await fetcher(page)
        except SiteSetupError:
            continue  # one unreachable sub-page does not stop the setup
        visited.append(page)
        facts.extend(extract_facts(page_html, page))
    if not facts:
        raise SiteSetupError("no business facts were found on the site")
    return visited, facts


def publishable(fact: dict) -> bool:
    """A stored fact may be published only with a source URL and a quote."""
    return bool(fact.get("source_url")) and bool(fact.get("quote")) and bool(fact.get("value"))
