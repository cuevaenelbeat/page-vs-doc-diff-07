"""Adapt a DocContent (extracted from an authoring .docx) into the same
shape as PageContent, so an "original doc" can stand in for "the live page"
as the comparison baseline. This lets compare.build_comparison() work
unchanged regardless of whether the baseline came from a URL or a doc.
"""

from __future__ import annotations

from doc_model import DocContent
from page_model import PageContent, PageSection, PageStat


def doc_content_as_baseline(doc: DocContent, label: str = "original doc") -> PageContent:
    page = PageContent(url=label)
    page.title = doc.page_title
    page.meta_description = doc.meta_description
    page.og_title = doc.og_headline
    page.og_description = doc.og_subhead
    page.hero_headline = doc.hero_headline
    page.hero_subhead = doc.hero_subhead
    page.stats = [PageStat(header=s.header, description=s.description) for s in doc.stats]
    page.quote_text = doc.quote_text
    source_bits = [doc.quote_name, doc.quote_title]
    page.quote_source = ", ".join(b for b in source_bits if b) or None
    # There's no "rendered client-side" concept when comparing two docs —
    # whatever's in the original doc is simply what's there (or isn't).
    page.quote_available = True
    page.intro_paragraph = doc.intro_paragraph
    page.sections = [PageSection(headline=s.headline, paragraphs=list(s.paragraphs)) for s in doc.sections]
    page.details = {k: list(v) for k, v in doc.web_filters.items()}
    return page
