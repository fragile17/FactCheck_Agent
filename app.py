import os

import streamlit as st

from factcheck_core import run_factcheck_pipeline

st.set_page_config(
    page_title="Fact-Check Agent | GEO Truth Layer",
    page_icon="🔎",
    layout="wide",
)

VERDICT_STYLE = {
    "Verified": {"color": "#1a7f37", "bg": "#e6f4ea", "icon": "✅"},
    "Inaccurate": {"color": "#9a6700", "bg": "#fff4e0", "icon": "⚠️"},
    "False": {"color": "#c92a2a", "bg": "#fdecea", "icon": "❌"},
    "Unverifiable": {"color": "#555555", "bg": "#f1f1f1", "icon": "❔"},
}


def verdict_badge(verdict: str) -> str:
    style = VERDICT_STYLE.get(verdict, VERDICT_STYLE["Unverifiable"])
    return (
        f'<span style="background:{style["bg"]}; color:{style["color"]}; '
        f'padding:3px 10px; border-radius:12px; font-weight:600; font-size:0.85rem;">'
        f'{style["icon"]} {verdict}</span>'
    )


def get_api_key() -> str:
    # Priority: Streamlit secrets (for deployed app) > env var > sidebar input (for local testing)
    key = ""
    try:
        key = st.secrets.get("GEMINI_API_KEY", "")
    except Exception:
        key = ""
    if not key:
        key = os.environ.get("GEMINI_API_KEY", "")
    return key


def main():
    st.title("🔎 Fact-Check Agent")
    st.caption("Upload a marketing or business PDF. This tool extracts factual claims and verifies each one against live web data — flagging anything Verified, Inaccurate, or False.")

    api_key = get_api_key()

    with st.sidebar:
        st.header("Settings")
        if not api_key:
            api_key = st.text_input(
                "Gemini API Key",
                type="password",
                help="Free to get at aistudio.google.com/apikey — no credit card required. Not stored, only held for this session.",
            )
        else:
            st.success("API key loaded from app secrets.")

        st.markdown("---")
        st.markdown(
            "**How it works**\n\n"
            "1. Extract text from your PDF\n"
            "2. Gemini identifies checkable claims (stats, dates, financial/technical figures)\n"
            "3. Each claim is checked against live Google Search\n"
            "4. Results are flagged Verified / Inaccurate / False / Unverifiable\n"
        )
        st.markdown("---")
        st.caption("Built as a GEO 'Truth Layer' fact-checking agent.")

    uploaded_file = st.file_uploader("Upload a PDF", type=["pdf"])

    run_clicked = st.button("Run Fact-Check", type="primary", disabled=not uploaded_file)

    if run_clicked:
        if not api_key:
            st.error("Please provide a Gemini API key in the sidebar to continue.")
            st.stop()

        pdf_bytes = uploaded_file.read()

        progress_bar = st.progress(0.0)
        status_text = st.empty()

        def progress_callback(msg, frac):
            progress_bar.progress(min(frac, 1.0))
            status_text.info(msg)

        with st.spinner("Running fact-check pipeline..."):
            try:
                output = run_factcheck_pipeline(
                    api_key=api_key,
                    pdf_bytes=pdf_bytes,
                    progress_callback=progress_callback,
                )
            except Exception as e:
                st.error(f"Something went wrong while running the pipeline: {e}")
                st.stop()

        progress_bar.empty()
        status_text.empty()

        if output.get("error"):
            st.warning(output["error"])
            st.stop()

        results = output["results"]

        if not results:
            st.info("No checkable factual claims (stats, dates, financial/technical figures) were found in this document.")
            st.stop()

        if output.get("truncated"):
            st.warning(
                f"This document contained more claims than the {len(results)} verified here. "
                "Showing results for the first batch to keep runtime and cost bounded."
            )

        # Summary counts
        counts = {"Verified": 0, "Inaccurate": 0, "False": 0, "Unverifiable": 0}
        for r in results:
            counts[r.verdict] = counts.get(r.verdict, 0) + 1

        st.markdown("### Summary")
        cols = st.columns(4)
        labels = ["Verified", "Inaccurate", "False", "Unverifiable"]
        for col, label in zip(cols, labels):
            style = VERDICT_STYLE[label]
            col.markdown(
                f'<div style="background:{style["bg"]}; border-radius:10px; padding:14px; text-align:center;">'
                f'<div style="font-size:1.8rem; font-weight:700; color:{style["color"]};">{counts[label]}</div>'
                f'<div style="color:{style["color"]}; font-weight:600;">{style["icon"]} {label}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )

        st.markdown("### Detailed Report")

        # Sort: False and Inaccurate first (most actionable), then Unverifiable, then Verified
        order = {"False": 0, "Inaccurate": 1, "Unverifiable": 2, "Verified": 3}
        sorted_results = sorted(results, key=lambda r: order.get(r.verdict, 4))

        for r in sorted_results:
            claim = r.claim
            page_label = f" (page {claim.page})" if claim.page else ""
            header = f"{VERDICT_STYLE[r.verdict]['icon']} {claim.text[:90]}{'...' if len(claim.text) > 90 else ''}"
            with st.expander(header):
                st.markdown(verdict_badge(r.verdict), unsafe_allow_html=True)
                st.markdown(f"**Claim:** {claim.text}{page_label}")
                if claim.context:
                    st.markdown(f"**Context:** {claim.context}")
                st.markdown(f"**Type:** {claim.claim_type.title()}")
                if r.explanation:
                    st.markdown(f"**Why:** {r.explanation}")
                if r.correct_fact:
                    st.markdown(f"**Correct / current fact:** {r.correct_fact}")
                if r.sources:
                    st.markdown("**Sources:**")
                    for s in r.sources:
                        st.markdown(f"- [{s}]({s})")

        # CSV export
        import csv
        import io

        csv_buffer = io.StringIO()
        writer = csv.writer(csv_buffer)
        writer.writerow(["Claim", "Page", "Type", "Verdict", "Explanation", "Correct Fact", "Sources"])
        for r in results:
            writer.writerow(
                [
                    r.claim.text,
                    r.claim.page or "",
                    r.claim.claim_type,
                    r.verdict,
                    r.explanation,
                    r.correct_fact,
                    " | ".join(r.sources),
                ]
            )

        st.download_button(
            label="Download report as CSV",
            data=csv_buffer.getvalue(),
            file_name="factcheck_report.csv",
            mime="text/csv",
        )

    elif not uploaded_file:
        st.info("Upload a PDF above and click **Run Fact-Check** to begin.")


if __name__ == "__main__":
    main()
