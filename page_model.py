"""Fetch a live Databricks customer-story page and pull out the specific,
named pieces of copy that the authoring doc controls: SEO meta tags, hero
headline/subhead/stats, pull quote, intro paragraph, body sections (H2 +
paragraphs), and the Industry/Use Case/Cloud/Product tags shown in the
page's "Details" module.

Selectors below were reverse-engineered from a real customer-story page and
target the data-cy attributes and section classes Databricks' site uses, so
they're specific to that template rather than fully generic HTML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import requests
from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 PageVsDocDiff/2.0"
)

STRIP_TAGS = ["script", "style", "nav", "noscript", "svg", "form", "iframe"]

_TITLE_SUFFIX_RE = re.compile(r"\s*\|\s*Databricks\s*$", re.IGNORECASE)


class FetchError(Exception):
    """Raised when the live page can't be fetched."""


@dataclass
class PageStat:
    header: str
    description: str


@dataclass
class PageSection:
    headline: str
    paragraphs: list[str] = field(default_factory=list)


@dataclass
class PageContent:
    url: str
    title: str | None = None
    meta_description: str | None = None
    og_title: str | None = None
    og_description: str | None = None
    hero_headline: str | None = None
    hero_subhead: str | None = None
    stats: list[PageStat] = field(default_factory=list)
    quote_text: str | None = None
    quote_source: str | None = None
    quote_available: bool = False
    intro_paragraph: str | None = None
    sections: list[PageSection] = field(default_factory=list)
    details: dict[str, list[str]] = field(default_factory=dict)
    js_render_error: str | None = None


def _clean(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def _meta_content(soup: BeautifulSoup, **attrs) -> str | None:
    tag = soup.find("meta", attrs=attrs)
    return _clean(tag.get("content")) if tag else None


def _extract_hero(soup: BeautifulSoup, content: PageContent) -> None:
    hero = soup.find(attrs={"data-cy": "HeroCustomer"})
    if not hero:
        return
    h1 = hero.find("h1")
    if h1:
        content.hero_headline = _clean(h1.get_text(" ", strip=True))
        # Any paragraph-like text after the H1 within the hero block is a subhead.
        subhead_bits = []
        for el in h1.find_all_next(["p", "h2", "h3"]):
            if hero not in el.parents:
                break
            text = _clean(el.get_text(" ", strip=True))
            if text:
                subhead_bits.append(text)
        if subhead_bits:
            content.hero_subhead = " ".join(subhead_bits)


def _extract_stats(soup: BeautifulSoup, content: PageContent) -> None:
    stat_box = soup.find(attrs={"data-cy": "StatBox"})
    if not stat_box:
        return
    for group in stat_box.find_all("div", recursive=False):
        paragraphs = group.find_all("p")
        if len(paragraphs) >= 2:
            header = _clean(paragraphs[0].get_text(" ", strip=True))
            description = _clean(paragraphs[1].get_text(" ", strip=True))
            if header and description:
                content.stats.append(PageStat(header=header, description=description))


def _extract_quote(soup: BeautifulSoup, content: PageContent) -> None:
    quote_el = soup.find(attrs={"data-cy": "ParagraphQuote"}) or soup.find(attrs={"data-cy": "Quote"})
    if not quote_el:
        return
    text = _clean(quote_el.get_text(" ", strip=True))
    if not text:
        return  # present in the DOM but rendered client-side; nothing to compare
    content.quote_available = True
    blockquote = quote_el.find("blockquote")
    if blockquote:
        content.quote_text = _clean(blockquote.get_text(" ", strip=True))
        cite = quote_el.find("cite") or quote_el.find(attrs={"data-cy": "QuoteSource"})
        content.quote_source = _clean(cite.get_text(" ", strip=True)) if cite else None
    else:
        content.quote_text = text


def _extract_body(soup: BeautifulSoup, content: PageContent) -> None:
    scope = soup.find(class_="main-customer-content") or soup.find("main")
    if not scope:
        return
    elements = scope.find_all(["h2", "h3", "p"])

    intro_bits: list[str] = []
    current_section: PageSection | None = None
    seen_h2 = False

    for el in elements:
        text = _clean(el.get_text(" ", strip=True))
        if not text:
            continue
        if el.name == "h2":
            seen_h2 = True
            current_section = PageSection(headline=text)
            content.sections.append(current_section)
        elif not seen_h2:
            intro_bits.append(text)
        elif current_section is not None:
            current_section.paragraphs.append(text)

    if intro_bits:
        content.intro_paragraph = " ".join(intro_bits)


def _extract_details(soup: BeautifulSoup, content: PageContent) -> None:
    label_el = None
    for candidate in soup.find_all(["p", "h2", "h3", "h4"]):
        if candidate.get_text(strip=True) == "Details":
            label_el = candidate
            break
    if not label_el:
        return
    details_list = label_el.find_next_sibling("ul")
    if not details_list:
        return
    for item in details_list.find_all("li", recursive=False):
        label_span = item.find("span")
        if not label_span:
            continue
        label = _clean(label_span.get_text(" ", strip=True))
        if not label:
            continue
        label = label.rstrip(":").strip()
        links = item.find_all("a")
        if links:
            values = [_clean(a.get_text(" ", strip=True)) for a in links]
        else:
            remainder = item.get_text(" ", strip=True)
            remainder = remainder[len(label_span.get_text(" ", strip=True)):]
            values = [v.strip() for v in remainder.split(",")]
        content.details[label] = [v for v in values if v]


def fetch_page_content(url: str, timeout: int = 20, render_js: bool = False) -> PageContent:
    """Fetch and parse a customer-story page. If `render_js` is True, try a
    headless-browser fetch first (needed to see content like the pull quote
    that's rendered client-side after load) and silently fall back to a
    plain HTTP request if that fails for any reason."""
    if not re.match(r"^https?://", url.strip(), re.IGNORECASE):
        url = "https://" + url.strip()

    html: str | None = None
    js_render_error: str | None = None

    if render_js:
        from browser_fetch import BrowserFetchError, fetch_rendered_html

        try:
            html = fetch_rendered_html(url)
        except BrowserFetchError as exc:
            js_render_error = str(exc)

    if html is None:
        try:
            response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise FetchError(f"Could not fetch {url}: {exc}") from exc
        html = response.text

    soup = BeautifulSoup(html, "lxml")

    content = PageContent(url=url)
    content.js_render_error = js_render_error

    if soup.title and soup.title.string:
        content.title = _clean(_TITLE_SUFFIX_RE.sub("", soup.title.string))

    content.meta_description = _meta_content(soup, name="description")
    content.og_title = _meta_content(soup, property="og:title")
    content.og_description = _meta_content(soup, property="og:description")

    for tag in soup.find_all(STRIP_TAGS):
        tag.decompose()

    _extract_hero(soup, content)
    _extract_stats(soup, content)
    _extract_quote(soup, content)
    _extract_body(soup, content)
    _extract_details(soup, content)

    return content
