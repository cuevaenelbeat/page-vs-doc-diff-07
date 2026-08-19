import tempfile
from pathlib import Path

import streamlit as st

from align import AlignedItem
from compare import ALL_DETAILS_FIELDS, build_comparison
from doc_model import extract_doc_content
from doc_to_page import doc_content_as_baseline
from page_model import FetchError, fetch_page_content
from report_builder import build_report

st.set_page_config(page_title="Copy Review", page_icon="📝", layout="centered")

st.title("📝 Copy Review")
st.write(
    "Compare a revised authoring .docx against either the live Databricks customer-story "
    "page or the original .docx it was based on. This tool compares them field by field — "
    "Meta Title, Hero Headline, Stat 1, Section 2, Web Filters, and so on — and hands back "
    "a Word doc with the changes marked inline."
)

mode_label = st.radio(
    "Compare the revised doc against...",
    ["A live page URL", "The original .docx"],
    horizontal=True,
)
mode = "url" if mode_label == "A live page URL" else "doc"

with st.form("compare_form"):
    url = None
    original_file = None
    render_js = False

    if mode == "url":
        url = st.text_input("Live page URL", placeholder="https://www.databricks.com/customers/...")
        render_js = st.checkbox(
            "Render JavaScript to catch client-side content (e.g. the pull quote)",
            value=True,
            help=(
                "Launches a headless browser to fully render the page before reading it, "
                "so content that's fetched by client-side JS (some pull-quote widgets, for "
                "example) can be seen. Slower than a plain fetch, and needs the headless "
                "browser to be available in this environment — falls back to a plain fetch "
                "automatically if it isn't."
            ),
        )
    else:
        original_file = st.file_uploader("Original authoring .docx", type=["docx"], key="original")

    uploaded_file = st.file_uploader("Revised authoring .docx", type=["docx"], key="revised")

    with st.expander("Advanced options"):
        threshold = st.slider(
            "Match sensitivity",
            min_value=0.30,
            max_value=0.90,
            value=0.50,
            step=0.05,
            help=(
                "How similar two paragraphs/section headlines must be to be treated as "
                "the same one, just edited. Lower catches more heavily-rewritten "
                "paragraphs but risks pairing unrelated ones; higher is stricter."
            ),
        )
    submitted = st.form_submit_button("Compare", type="primary")

if submitted:
    if mode == "url" and (not url or not uploaded_file):
        st.error("Please provide both a URL and a revised .docx file.")
        st.stop()
    if mode == "doc" and (not original_file or not uploaded_file):
        st.error("Please upload both the original and revised .docx files.")
        st.stop()

    tmp_dir = Path(tempfile.mkdtemp(prefix="copy-review-"))
    details_fields = None  # use build_comparison's default (live-page fields) unless in doc mode

    if mode == "url":
        with st.spinner(
            "Fetching the live page..." if not render_js else
            "Fetching the live page (rendering JavaScript — this can take a bit longer)..."
        ):
            try:
                page = fetch_page_content(url, render_js=render_js)
            except FetchError as exc:
                st.error(str(exc))
                st.stop()

        if not page.hero_headline and not page.sections:
            st.error(
                "Couldn't find the expected customer-story layout on that page "
                "(no hero headline or body sections). Double-check the URL."
            )
            st.stop()

        baseline_source = url
    else:
        with st.spinner("Reading the original document..."):
            original_path = tmp_dir / "original.docx"
            original_path.write_bytes(original_file.getvalue())
            try:
                original_doc = extract_doc_content(str(original_path))
            except Exception as exc:  # noqa: BLE001 - surface any python-docx parse error to the user
                st.error(f"Couldn't read the original .docx file: {exc}")
                st.stop()

        if not original_doc.hero_headline and not original_doc.sections:
            st.error(
                "Couldn't find the expected fields in the original document. Make sure it "
                "follows the customer-story authoring template (a 'Web page meta content' "
                "section with Placement / Notes / Content tables)."
            )
            st.stop()

        page = doc_content_as_baseline(original_doc, label=original_file.name)
        baseline_source = original_file.name
        details_fields = ALL_DETAILS_FIELDS

    with st.spinner("Reading the uploaded document..."):
        doc_path = tmp_dir / "uploaded.docx"
        doc_path.write_bytes(uploaded_file.getvalue())
        try:
            doc = extract_doc_content(str(doc_path))
        except Exception as exc:  # noqa: BLE001 - surface any python-docx parse error to the user
            st.error(f"Couldn't read that .docx file: {exc}")
            st.stop()

    if not doc.hero_headline and not doc.sections:
        st.error(
            "Couldn't find the expected fields in the uploaded document. Make sure it "
            "follows the customer-story authoring template (a 'Web page meta content' "
            "section with Placement / Notes / Content tables)."
        )
        st.stop()

    with st.spinner("Comparing content..."):
        report = build_comparison(page, doc, threshold=threshold, details_fields=details_fields)

    def count(items):
        return sum(1 for i in items if i.status not in ("same", "unverified"))

    seo_n = count(f.item for f in report.seo)
    hero_n = count(f.item for f in report.hero)
    quote_n = count(f.item for f in report.quote)
    intro_n = 1 if report.intro and report.intro.item.status != "same" else 0
    body_n = sum(
        (1 if s.headline_status != "same" else 0) + count(s.paragraphs) for s in report.sections
    )
    filters_n = sum(1 for wf in report.web_filters if wf.changed)
    total = seo_n + hero_n + quote_n + intro_n + body_n + filters_n

    cols = st.columns(6)
    for col, (label, n) in zip(
        cols,
        [("SEO", seo_n), ("Hero", hero_n), ("Quote", quote_n), ("Intro", intro_n), ("Body", body_n), ("Filters", filters_n)],
    ):
        col.metric(label, n)

    if mode == "url":
        if page.js_render_error:
            st.info(
                "Tried to render the page with a headless browser but fell back to a plain "
                f"fetch instead: {page.js_render_error}"
            )
        if not report.quote_available:
            st.warning(
                "The live page's pull quote appears to be rendered client-side and wasn't "
                "visible in the fetched HTML, so it couldn't be automatically verified — "
                "check it manually."
            )

    baseline_noun = "the live page" if mode == "url" else "the original doc"

    if total == 0:
        st.success(f"No differences detected — the document matches {baseline_noun}.")
    else:
        st.subheader("Preview")

        def show_field(label, item):
            if item.status in ("same", "unverified"):
                return
            with st.container(border=True):
                st.markdown(f"**{label}**")
                if item.status == "modified":
                    st.markdown(f"Old: {item.old_text}")
                    st.markdown(f"New: {item.new_text}")
                elif item.status == "new":
                    st.markdown(f"New: {item.new_text}")
                elif item.status == "removed":
                    st.markdown(f"Removed: {item.old_text}")

        for f in report.seo + report.hero + report.quote:
            show_field(f.label, f.item)
        if report.intro:
            show_field("Intro Paragraph", report.intro.item)
        for s in report.sections:
            if s.headline_status != "same":
                headline_item = AlignedItem(
                    status=s.headline_status, old_text=s.page_headline, new_text=s.doc_headline
                )
                show_field(f"Section headline: {s.label}", headline_item)
        for wf in report.web_filters:
            if wf.changed:
                with st.container(border=True):
                    st.markdown(f"**{wf.label}**")
                    if wf.added:
                        st.markdown(f"Added: {', '.join(wf.added)}")
                    if wf.removed:
                        st.markdown(f"Removed: {', '.join(wf.removed)}")

    report_path = tmp_dir / "copy-review.docx"
    build_report(baseline_source, uploaded_file.name, report, str(report_path), mode=mode)

    st.download_button(
        "⬇️ Download copy review (.docx)",
        data=report_path.read_bytes(),
        file_name="copy-review.docx",
        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

st.divider()
with st.expander("How this works / limitations"):
    st.markdown(
        """
- **Live page mode**: fetched with a plain HTTP request by default. Meta Title/Description/OG
  tags come from `<head>`; Hero, Stats, Pull Quote, body sections, and the Details module
  (Industry/Use Case/Cloud/Product) come from specific selectors this tool targets on
  Databricks customer-story pages. Content rendered client-side by JavaScript (some
  pull-quote widgets, for example) won't be seen unless "Render JavaScript" is enabled,
  which launches a headless browser instead — slower, and it silently falls back to a
  plain fetch if the headless browser isn't available in this environment.
- **Original-doc mode**: compares the revised .docx directly against an original .docx
  using the same field extraction on both sides, instead of fetching a live page. Since
  there's no "live page" limitation in this mode, Region/Content Type/Partners are also
  compared (they're never shown on a live page, but both docs have them).
- **Uploaded docs**: read with `python-docx`. Everything above "Web page meta content"
  (Asana/Figma links, language, resources) is internal-only and ignored. Table rows are
  matched by their Placement-column label (Page Title, Hero headline, Stat 1 header,
  Industry, etc.) against a known field registry, so unrecognized rows are skipped
  automatically.
- **Web Filters** (Product / Use Case / Cloud / etc.): the app assumes a properly-finished
  doc has irrelevant options *deleted* from the list, so everything still present in that
  cell counts as "selected." A doc that still lists every possible option (not yet
  pruned) will show as very different — that's expected, not a bug. If the doc started
  as a **Google Doc with checkboxes**, this matters even more: Google Docs' checklist
  feature isn't part of the `.docx` format, so checked/unchecked state is lost the
  moment the doc is downloaded as `.docx` — no tool can recover it from the file at that
  point. Delete the unselected options instead of leaving them checked-but-listed if you
  want this field to be diffable.
- **Fields neither extractor captures** — card description/CTA for the customer overview
  page, Explore More tiles, FAQ — are left out entirely in both modes.
- This is a mechanical, rule-based comparison, not an AI review — it won't catch
  things like an inconsistent speaker name or a suspicious unit swap. Always skim the
  report before treating it as final.
        """
    )
