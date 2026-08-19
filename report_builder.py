"""Render a ComparisonReport into a .docx styled like a hand-written copy
review: named fields (Meta Title, Hero Headline, Stat 1, Section 2, ...),
inline `old → new` word diffs (strikethrough red -> gray arrow -> yellow
highlight), and unchanged fields still shown in full for context.
"""

from __future__ import annotations

from datetime import datetime

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.shared import RGBColor

from align import AlignedItem, word_level_diff
from compare import ComparisonReport, FieldResult, ListFieldResult, SectionResult

RED = RGBColor(0xC0, 0x00, 0x00)
GRAY = RGBColor(0x88, 0x88, 0x88)


def _add_diff_runs(paragraph, ops: list[tuple[str, str]]) -> None:
    i = 0
    while i < len(ops):
        tag, text = ops[i]
        if not text:
            i += 1
            continue
        if tag == "equal":
            paragraph.add_run(text + " ")
            i += 1
        elif tag == "delete":
            run = paragraph.add_run(text)
            run.font.strike = True
            run.font.color.rgb = RED
            if i + 1 < len(ops) and ops[i + 1][0] == "insert":
                arrow = paragraph.add_run(" → ")
                arrow.font.color.rgb = GRAY
                insert_run = paragraph.add_run(ops[i + 1][1])
                insert_run.font.highlight_color = WD_COLOR_INDEX.YELLOW
                paragraph.add_run(" ")
                i += 2
            else:
                paragraph.add_run(" ")
                i += 1
        elif tag == "insert":
            run = paragraph.add_run(text)
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
            paragraph.add_run(" ")
            i += 1
        else:
            i += 1


def _add_item_paragraph(document: Document, item: AlignedItem, baseline_noun: str) -> None:
    paragraph = document.add_paragraph()
    if item.status == "same":
        paragraph.add_run(item.new_text or item.old_text or "")
        note = paragraph.add_run("  (unchanged)")
        note.italic = True
        note.font.color.rgb = GRAY
    elif item.status == "modified":
        ops = word_level_diff(item.old_text or "", item.new_text or "")
        _add_diff_runs(paragraph, ops)
    elif item.status == "new":
        run = paragraph.add_run(item.new_text or "")
        run.font.highlight_color = WD_COLOR_INDEX.YELLOW
        note = paragraph.add_run(f"  (new — not currently on {baseline_noun})")
        note.italic = True
        note.font.color.rgb = GRAY
    elif item.status == "removed":
        run = paragraph.add_run(item.old_text or "")
        run.font.strike = True
        run.font.color.rgb = RED
        note = paragraph.add_run(f"  (on {baseline_noun}, not found in the doc)")
        note.italic = True
        note.font.color.rgb = GRAY
    elif item.status == "unverified":
        paragraph.add_run(item.new_text or item.old_text or "")
        note = paragraph.add_run(f"  (couldn't verify against {baseline_noun} — see warning above)")
        note.italic = True
        note.font.color.rgb = GRAY


def _add_field(document: Document, result: FieldResult, baseline_noun: str) -> None:
    document.add_heading(result.label, level=3)
    _add_item_paragraph(document, result.item, baseline_noun)


def _add_section(document: Document, section: SectionResult, index: int, baseline_noun: str) -> None:
    heading = document.add_heading(level=3)
    heading.add_run(f"Section {index} — ")
    if section.headline_status == "modified":
        ops = word_level_diff(section.page_headline or "", section.doc_headline or "")
        heading.add_run('"')
        _add_diff_runs(heading, ops)
        heading.add_run('"')
    else:
        label = section.doc_headline or section.page_headline or ""
        heading.add_run(f'"{label}"')
        if section.headline_status == "new":
            note = heading.add_run("  (new section)")
            note.italic = True
        elif section.headline_status == "removed":
            note = heading.add_run(f"  (on {baseline_noun}, not found in the doc)")
            note.italic = True

    if not section.paragraphs:
        document.add_paragraph("(no body paragraphs found)").italic = True
        return

    for para_item in section.paragraphs:
        _add_item_paragraph(document, para_item, baseline_noun)


def _add_list_field(document: Document, result: ListFieldResult, baseline_label: str) -> None:
    document.add_heading(result.label, level=3)
    paragraph = document.add_paragraph()
    paragraph.add_run(f"{baseline_label}: ").bold = True
    paragraph.add_run(", ".join(result.page_values) if result.page_values else "(none)")

    paragraph2 = document.add_paragraph()
    paragraph2.add_run("Uploaded doc: ").bold = True
    for i, value in enumerate(result.doc_values):
        if i > 0:
            paragraph2.add_run(", ")
        run = paragraph2.add_run(value)
        if value in result.added:
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    if not result.doc_values:
        paragraph2.add_run("(none)")

    if result.removed:
        removed_p = document.add_paragraph()
        removed_p.add_run("No longer selected: ").bold = True
        run = removed_p.add_run(", ".join(result.removed))
        run.font.strike = True
        run.font.color.rgb = RED


def _count_changes(report: ComparisonReport) -> dict[str, int]:
    def not_same(items) -> int:
        return sum(1 for item in items if getattr(item, "status", None) not in ("same", "unverified"))

    counts = {
        "SEO": not_same(f.item for f in report.seo),
        "Hero": not_same(f.item for f in report.hero),
        "Pull Quote": not_same(f.item for f in report.quote),
        "Intro Paragraph": 1 if report.intro and report.intro.item.status != "same" else 0,
        "Body Copy": sum(
            (1 if s.headline_status != "same" else 0) + not_same(s.paragraphs)
            for s in report.sections
        ),
        "Web Filters": sum(1 for wf in report.web_filters if wf.changed),
    }
    return counts


def build_report(
    baseline_source: str,
    doc_filename: str,
    report: ComparisonReport,
    output_path: str,
    mode: str = "url",
) -> None:
    """`baseline_source` is the live URL (mode="url") or the original doc's
    filename (mode="doc"). `mode` drives all the "live page" vs "original
    doc" wording throughout the report."""
    is_url_mode = mode == "url"
    baseline_noun = "the live page" if is_url_mode else "the original doc"
    baseline_label = "Live page" if is_url_mode else "Original doc"

    document = Document()

    document.add_heading("Copy Review", level=0)

    meta = document.add_paragraph()
    meta.italic = True
    if is_url_mode:
        comparing_text = f"Comparing {doc_filename} against the live page at {baseline_source}"
    else:
        comparing_text = f"Comparing {doc_filename} against the original doc {baseline_source}"
    run = meta.add_run(f"{comparing_text} ({datetime.now().strftime('%b %-d, %Y')}).")
    run.font.color.rgb = GRAY

    legend = document.add_paragraph()
    legend.add_run("Legend:  ").bold = True
    hl = legend.add_run(" new / changed copy ")
    hl.font.highlight_color = WD_COLOR_INDEX.YELLOW
    legend.add_run("   ")
    old_copy_label = "current live copy being replaced" if is_url_mode else "original doc copy being replaced"
    strike = legend.add_run(f" {old_copy_label} ")
    strike.font.strike = True
    strike.font.color.rgb = RED

    scope = document.add_paragraph()
    scope.italic = True
    if is_url_mode:
        scope_text = (
            "Scope: this covers page copy only — SEO fields, hero, pull quote, intro, "
            "body, and the Industry/Use Case/Cloud/Product tags shown in the page's "
            "Details module. Production-only fields in the doc (Asana/Figma links, "
            "language, Region, Content Type, card description/CTA for the overview "
            "page, Explore More tiles, FAQ) have no live-page equivalent, so they're "
            "not included."
        )
    else:
        scope_text = (
            "Scope: this covers page copy and the Web Filters selections (Industry, "
            "Region, Content Type, Product, Use Case, Cloud, Partners) — everything "
            "both docs have in common. Fields that aren't part of either doc's "
            "extracted content (Asana/Figma links, language, card description/CTA "
            "for the overview page, Explore More tiles, FAQ) still aren't included."
        )
    scope_run = scope.add_run(scope_text)
    scope_run.font.color.rgb = GRAY

    if is_url_mode and not report.quote_available:
        warning = document.add_paragraph()
        warn_run = warning.add_run(
            "⚠ The live page's pull quote appears to be rendered client-side and "
            "wasn't visible in the fetched HTML, so it couldn't be automatically "
            "verified — check it manually."
        )
        warn_run.italic = True
        warn_run.font.color.rgb = RED

    document.add_paragraph()

    counts = _count_changes(report)
    total = sum(counts.values())
    document.add_heading("At a glance", level=2)
    summary = document.add_paragraph(style="List Bullet")
    if total == 0:
        summary.add_run(f"No differences found — the uploaded doc matches {baseline_noun}.")
    else:
        breakdown = ", ".join(f"{v} in {k}" for k, v in counts.items() if v)
        summary.add_run(
            f"{total} spot(s) where the new copy differs from {baseline_noun} — {breakdown}."
        )
    if any(wf.changed for wf in report.web_filters):
        wf_note = document.add_paragraph(style="List Bullet")
        filters_source = (
            "the live page's Details module currently shows"
            if is_url_mode
            else "the original doc has selected"
        )
        wf_note.add_run(f"The Web Filters tags in the doc don't match what {filters_source}.")

    if report.seo:
        document.add_heading("SEO", level=2)
        for f in report.seo:
            _add_field(document, f, baseline_noun)

    if report.hero:
        document.add_heading("Hero", level=2)
        for f in report.hero:
            _add_field(document, f, baseline_noun)

    if report.quote:
        document.add_heading("Pull Quote", level=2)
        for f in report.quote:
            _add_field(document, f, baseline_noun)

    if report.intro:
        document.add_heading("Intro Paragraph", level=2)
        _add_item_paragraph(document, report.intro.item, baseline_noun)

    if report.sections:
        document.add_heading("Body Copy", level=2)
        for i, section in enumerate(report.sections, start=1):
            _add_section(document, section, i, baseline_noun)

    if report.web_filters:
        document.add_heading("Web Filters", level=2)
        note = document.add_paragraph()
        note.italic = True
        note_text = (
            'Compared against the live page\'s "Details" module.'
            if is_url_mode
            else "Compared against the Web Filters selected in the original doc."
        )
        note_run = note.add_run(note_text)
        note_run.font.color.rgb = GRAY
        for wf in report.web_filters:
            _add_list_field(document, wf, baseline_label)

    document.save(output_path)
