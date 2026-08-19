"""Read a Databricks customer-story authoring .docx and pull out only the
fields that have a real counterpart on the live page: everything above
"Web page meta content" (Asana/Figma links, language, resources) is
internal-only and ignored on purpose.

The template lays fields out as table rows: `Placement | Notes | Content`
(sometimes just `Placement | Content`). We walk every table row, and match
each row's Placement-column label against a small registry of known field
names (regex, so minor wording/character-count suffixes don't matter), then
read the row's Content column. Rows whose label we don't recognize (Asana
links, language selection, card-description-for-the-overview-page, etc.)
are simply not collected, which is what gives us the "ignore everything
that isn't page copy" behavior for free.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from docx import Document
from docx.oxml.ns import qn

_PLACEHOLDER_RE = re.compile(
    r"^(same (copy|as) (as )?(above|below)|see (above|below)|tbd|n/?a|coming soon)\.?$",
    re.IGNORECASE,
)


@dataclass
class DocStat:
    header: str
    description: str


@dataclass
class DocSection:
    headline: str
    paragraphs: list[str] = field(default_factory=list)


@dataclass
class DocContent:
    page_title: str | None = None
    meta_description: str | None = None
    og_headline: str | None = None
    og_subhead: str | None = None
    hero_headline: str | None = None
    hero_subhead: str | None = None
    stats: list[DocStat] = field(default_factory=list)
    quote_text: str | None = None
    quote_name: str | None = None
    quote_title: str | None = None
    intro_paragraph: str | None = None
    sections: list[DocSection] = field(default_factory=list)
    web_filters: dict[str, list[str]] = field(default_factory=dict)


# label (Placement column) regex -> registry key. Matched with re.match
# against the lowercased, whitespace-collapsed label text, so trailing
# character-count/case-style notes glued onto the label don't matter.
LABEL_PATTERNS: list[tuple[str, str]] = [
    (r"^page title", "page_title"),
    (r"^seo meta description", "meta_description"),
    (r"^og headline", "og_headline"),
    (r"^og subhead", "og_subhead"),
    (r"^hero headline", "hero_headline"),
    (r"^(hero )?subhead", "hero_subhead"),
    (r"^stat\s*1\s*(–|-)?\s*header", "stat1_header"),
    (r"^stat\s*1\s*(–|-)?\s*description", "stat1_description"),
    (r"^stat\s*2\s*(–|-)?\s*header", "stat2_header"),
    (r"^stat\s*2\s*(–|-)?\s*description", "stat2_description"),
    (r"^stat\s*3\s*(–|-)?\s*header", "stat3_header"),
    (r"^stat\s*3\s*(–|-)?\s*description", "stat3_description"),
    (r"^quote\b", "quote_text"),
    (r"^speaker name", "quote_name"),
    (r"^speaker title", "quote_title"),
    (r"^intro paragraph", "intro_paragraph"),
    (r"^industry", "industry"),
    (r"^region", "region"),
    (r"^content type", "content_type"),
    (r"^product", "product"),
    (r"^use case", "use_case"),
    (r"^cloud", "cloud"),
    (r"^partners", "partners"),
]


def _clean(text: str) -> str:
    text = re.sub(r"^[●•\-\*]\s*", "", text.strip())
    # Some docs prefix headings with an authoring-only heading-level tag
    # (e.g. "[H2] Fragmented systems..."), which never appears on the
    # rendered page and would otherwise make every such field look changed.
    text = re.sub(r"^\[H\d\]\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _is_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER_RE.match(text.strip()))


_TEXT_TAGS = (qn("w:t"),)
_TAB_TAGS = (qn("w:tab"),)
_BREAK_TAGS = (qn("w:br"), qn("w:cr"))
_SDT_TAG = qn("w:sdt")
_SDT_PR_TAG = qn("w:sdtPr")
_SDT_CONTENT_TAG = qn("w:sdtContent")
_DROPDOWN_LIKE_TAGS = (qn("w:dropDownList"), qn("w:comboBox"))
_LAST_VALUE_ATTR = qn("w:lastValue")


def _collect_element_text(el, parts: list[str]) -> None:
    """Recursively collect an element's visible text. python-docx's own
    Cell.text/Paragraph.text don't reliably reach inside structured
    document tags (dropdown/combo-box content controls), which the
    "select one" Web Filters fields (Industry, Region, Content Type) in
    some doc templates are built from — without this, those cells read as
    completely empty."""
    tag = el.tag
    if tag in _TEXT_TAGS:
        parts.append(el.text or "")
        return
    if tag in _TAB_TAGS:
        parts.append("\t")
        return
    if tag in _BREAK_TAGS:
        parts.append("\n")
        return
    if tag == _SDT_TAG:
        sdt_pr = el.find(_SDT_PR_TAG)
        if sdt_pr is not None:
            for control_tag in _DROPDOWN_LIKE_TAGS:
                control = sdt_pr.find(control_tag)
                if control is not None:
                    last_value = control.get(_LAST_VALUE_ATTR)
                    # The dropdown's lastValue attribute is the authoritative
                    # current selection — more reliable than the displayed
                    # run text, which only updates when the control is
                    # actually clicked through in Word.
                    if last_value:
                        parts.append(last_value)
                        return
        sdt_content = el.find(_SDT_CONTENT_TAG)
        if sdt_content is not None:
            for child in sdt_content:
                _collect_element_text(child, parts)
        return
    for child in el:
        _collect_element_text(child, parts)


def _paragraph_text(p_el) -> str:
    parts: list[str] = []
    for child in p_el:
        _collect_element_text(child, parts)
    return "".join(parts)


def _cell_text(tc_el) -> str:
    paragraphs = tc_el.findall(qn("w:p"))
    return "\n".join(_paragraph_text(p) for p in paragraphs)


def _dedup_row_cells(row) -> list[str]:
    """Collapse horizontally-merged cells (python-docx repeats the same
    cell object across a merge span)."""
    texts: list[str] = []
    prev_tc = None
    for cell in row.cells:
        if cell._tc is prev_tc:
            continue
        prev_tc = cell._tc
        texts.append(_cell_text(cell._tc))
    return texts


def _row_label_and_content(cells: list[str]) -> tuple[str, str] | None:
    if len(cells) < 2:
        return None
    label = _clean(cells[0])
    content = cells[-1].strip()
    if not label:
        return None
    return label, content


def _looks_like_embedded_headline(line: str, has_paragraph_yet: bool) -> bool:
    """Some 'Section N' cells actually contain two sections' worth of
    headline+paragraphs run together (the authoring doc doesn't always
    give each on-page H2 its own table row). A short line with no
    sentence-ending punctuation, appearing after at least one real
    paragraph, is almost certainly a second embedded headline rather than
    a continuation of the prose — except a quote attribution ("— Name,
    Title"), which fits that same shape but is never a headline."""
    if not has_paragraph_yet:
        return False
    if len(line) >= 80:
        return False
    if line.startswith(("—", "-", "–")):
        return False
    return not line.endswith((".", "!", "?", '"', "”", "'"))


def _split_into_sections(lines: list[str]) -> list[DocSection]:
    sections: list[DocSection] = []
    current: DocSection | None = None
    for line in lines:
        if current is None:
            current = DocSection(headline=line)
            sections.append(current)
        elif _looks_like_embedded_headline(line, bool(current.paragraphs)):
            current = DocSection(headline=line)
            sections.append(current)
        else:
            current.paragraphs.append(line)
    return sections


def _label_is_known_field(raw_label: str) -> bool:
    low_label = _clean(raw_label).lower()
    return any(re.match(pattern, low_label) for pattern, _ in LABEL_PATTERNS)


def _looks_like_body_section(cells: list[str]) -> bool:
    """A body-copy 'Section N' row: one guidance cell + one content cell
    whose content is itself multiple paragraphs (a headline plus body
    paragraphs, joined with newlines by python-docx)."""
    if len(cells) != 2:
        return False
    content = cells[1].strip()
    if not content:
        return False
    lines = [ln.strip() for ln in content.split("\n") if ln.strip()]
    return len(lines) >= 2


def extract_doc_content(path: str) -> DocContent:
    document = Document(path)
    content = DocContent()

    matches: dict[str, list[str]] = {}

    for table in document.tables:
        rows = [_dedup_row_cells(row) for row in table.rows]

        # Body-copy sections: single-row tables shaped like one big cell of
        # "headline\nparagraph\nparagraph...". Guard against a false match:
        # a single flowing field (Intro paragraph, a Quote, ...) can also end
        # up split across multiple <w:p> elements purely as an editing
        # artifact, so only treat this as a body section when the row's own
        # label doesn't already match a known field — a real "Section N" row
        # has no such label.
        if len(rows) == 1 and _looks_like_body_section(rows[0]) and not _label_is_known_field(rows[0][0]):
            lines = [_clean(ln) for ln in rows[0][1].split("\n") if ln.strip()]
            content.sections.extend(_split_into_sections(lines))
            continue

        for cells in rows:
            parsed = _row_label_and_content(cells)
            if not parsed:
                continue
            label, cell_content = parsed
            low_label = label.lower()
            for pattern, key in LABEL_PATTERNS:
                if re.match(pattern, low_label):
                    matches.setdefault(key, []).append(cell_content)
                    break

    def pick(key: str) -> str | None:
        for candidate in reversed(matches.get(key, [])):
            candidate = candidate.strip()
            if candidate and not _is_placeholder(candidate):
                return _clean(candidate)
        return None

    content.page_title = pick("page_title")
    content.meta_description = pick("meta_description")
    content.og_headline = pick("og_headline")
    content.og_subhead = pick("og_subhead")
    content.hero_headline = pick("hero_headline")
    content.hero_subhead = pick("hero_subhead")
    content.quote_text = pick("quote_text")
    quote_name = pick("quote_name")
    if quote_name:
        quote_name = re.sub(r"^[—\-–]\s*", "", quote_name)
    content.quote_name = quote_name
    content.quote_title = pick("quote_title")
    content.intro_paragraph = pick("intro_paragraph")

    for n in (1, 2, 3):
        header = pick(f"stat{n}_header")
        description = pick(f"stat{n}_description")
        if header or description:
            content.stats.append(DocStat(header=header or "", description=description or ""))

    for key, filter_label in [
        ("industry", "Industry"),
        ("region", "Region"),
        ("content_type", "Content Type"),
        ("product", "Product"),
        ("use_case", "Use Case"),
        ("cloud", "Cloud"),
        ("partners", "Partners"),
    ]:
        raw = matches.get(key)
        if not raw:
            continue
        # Take the last occurrence (later tables tend to be the filled-in,
        # customer-specific one rather than a stray earlier reference).
        options = [ln.strip() for ln in raw[-1].split("\n") if ln.strip()]
        options = [_clean(o) for o in options if not _is_placeholder(o)]
        if options:
            content.web_filters[filter_label] = options

    return content
