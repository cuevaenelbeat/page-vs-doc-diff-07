"""Build a structured, field-by-field comparison between a live page and an
authoring doc, ready for report_builder to render."""

from __future__ import annotations

from dataclasses import dataclass, field

from align import AlignedItem, align_blocks, diff_field, normalize
from doc_model import DocContent
from page_model import PageContent

# Only these show up in a live page's "Details" module; Region, Content
# Type, and Partners never do, so they're left out when the baseline is a
# URL. When comparing two docs instead, there's no such limitation, so all
# of them are worth comparing.
LIVE_PAGE_DETAILS_FIELDS = ["Industry", "Use Case", "Cloud", "Product"]
ALL_DETAILS_FIELDS = ["Industry", "Region", "Content Type", "Product", "Use Case", "Cloud", "Partners"]


@dataclass
class FieldResult:
    label: str
    item: AlignedItem


@dataclass
class SectionResult:
    label: str
    page_headline: str | None
    doc_headline: str | None
    headline_status: str
    paragraphs: list[AlignedItem] = field(default_factory=list)


@dataclass
class ListFieldResult:
    label: str
    page_values: list[str]
    doc_values: list[str]
    added: list[str]
    removed: list[str]

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


@dataclass
class ComparisonReport:
    seo: list[FieldResult] = field(default_factory=list)
    hero: list[FieldResult] = field(default_factory=list)
    quote: list[FieldResult] = field(default_factory=list)
    quote_available: bool = True
    intro: FieldResult | None = None
    sections: list[SectionResult] = field(default_factory=list)
    web_filters: list[ListFieldResult] = field(default_factory=list)


def _field(label: str, old_text: str | None, new_text: str | None) -> FieldResult | None:
    item = diff_field(old_text, new_text)
    if item is None:
        return None
    return FieldResult(label=label, item=item)


def _combine(header: str | None, description: str | None) -> str | None:
    header = (header or "").strip()
    description = (description or "").strip()
    if not header and not description:
        return None
    if header and description:
        return f"{header} — {description}"
    return header or description


def _list_field(label: str, page_values: list[str], doc_values: list[str]) -> ListFieldResult | None:
    if not page_values and not doc_values:
        return None
    norm_page = {normalize(v) for v in page_values}
    norm_doc = {normalize(v) for v in doc_values}
    added = [v for v in doc_values if normalize(v) not in norm_page]
    removed = [v for v in page_values if normalize(v) not in norm_doc]
    return ListFieldResult(label=label, page_values=page_values, doc_values=doc_values, added=added, removed=removed)


def _align_sections(page: PageContent, doc: DocContent, threshold: float) -> list[SectionResult]:
    page_by_headline = {s.headline: s for s in page.sections}
    doc_by_headline = {s.headline: s for s in doc.sections}

    aligned = align_blocks(
        [s.headline for s in page.sections],
        [s.headline for s in doc.sections],
        threshold,
    )

    results: list[SectionResult] = []
    for item in aligned:
        page_section = page_by_headline.get(item.old_text) if item.old_text else None
        doc_section = doc_by_headline.get(item.new_text) if item.new_text else None

        if doc_section is not None:
            label = doc_section.headline
        elif page_section is not None:
            label = page_section.headline
        else:
            continue

        paragraphs = align_blocks(
            page_section.paragraphs if page_section else [],
            doc_section.paragraphs if doc_section else [],
            threshold,
        )
        results.append(
            SectionResult(
                label=label,
                page_headline=page_section.headline if page_section else None,
                doc_headline=doc_section.headline if doc_section else None,
                headline_status=item.status,
                paragraphs=paragraphs,
            )
        )
    return results


def build_comparison(
    page: PageContent,
    doc: DocContent,
    threshold: float = 0.5,
    details_fields: list[str] | None = None,
) -> ComparisonReport:
    details_fields = details_fields if details_fields is not None else LIVE_PAGE_DETAILS_FIELDS
    report = ComparisonReport()

    for label, old_text, new_text in [
        ("Meta Title", page.title, doc.page_title),
        ("Meta Description", page.meta_description, doc.meta_description),
        ("OG Headline", page.og_title, doc.og_headline),
        ("OG Subhead", page.og_description, doc.og_subhead),
    ]:
        result = _field(label, old_text, new_text)
        if result:
            report.seo.append(result)

    hero_fields = [("Headline", page.hero_headline, doc.hero_headline)]
    if doc.hero_subhead or page.hero_subhead:
        hero_fields.append(("Subhead", page.hero_subhead, doc.hero_subhead))
    for i in range(3):
        page_stat = page.stats[i] if i < len(page.stats) else None
        doc_stat = doc.stats[i] if i < len(doc.stats) else None
        page_text = _combine(page_stat.header, page_stat.description) if page_stat else None
        doc_text = _combine(doc_stat.header, doc_stat.description) if doc_stat else None
        hero_fields.append((f"Stat {i + 1}", page_text, doc_text))
    for label, old_text, new_text in hero_fields:
        result = _field(label, old_text, new_text)
        if result:
            report.hero.append(result)

    doc_source_bits = [doc.quote_name, doc.quote_title]
    doc_source = ", ".join(b for b in doc_source_bits if b) or None

    report.quote_available = page.quote_available or not (doc.quote_text or doc_source)
    if not page.quote_available and (doc.quote_text or doc_source):
        # The live page's quote wasn't visible in the fetched HTML (it's likely
        # rendered client-side), so there's nothing to diff against — surface the
        # doc's copy for manual review instead of misreporting it as "new".
        if doc.quote_text:
            report.quote.append(FieldResult("Quote", AlignedItem("unverified", new_text=doc.quote_text)))
        if doc_source:
            report.quote.append(FieldResult("Source", AlignedItem("unverified", new_text=doc_source)))
    else:
        quote_result = _field("Quote", page.quote_text, doc.quote_text)
        if quote_result:
            report.quote.append(quote_result)
        source_result = _field("Source", page.quote_source, doc_source)
        if source_result:
            report.quote.append(source_result)

    report.intro = _field("Intro Paragraph", page.intro_paragraph, doc.intro_paragraph)

    report.sections = _align_sections(page, doc, threshold)

    for label in details_fields:
        page_values = page.details.get(label, [])
        doc_values = doc.web_filters.get(label, [])
        list_result = _list_field(label, page_values, doc_values)
        if list_result:
            report.web_filters.append(list_result)

    return report
