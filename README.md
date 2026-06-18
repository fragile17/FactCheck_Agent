# Fact-Check Agent — The Truth Layer

A web app that automates claim verification in marketing/business PDFs. Upload a PDF, and the
app extracts checkable factual claims (statistics, dates, financial figures, technical specs),
searches the live web to verify each one, and flags every claim as **Verified**, **Inaccurate**
(outdated/close-but-wrong), **False** (fabricated/contradicted), or **Unverifiable**.

**Live app:** _add your deployed Streamlit Cloud URL here_

---

## How it works

```
PDF Upload
    │
    ▼
1. Extract text (PyMuPDF) — page by page
    │
    ▼
2. Claim extraction (Gemini 2.5 Flash) — identifies stats, dates, financial/technical
    figures as structured JSON, with page number + context for each claim
    │
    ▼
3. Live verification (Gemini + Google Search grounding) — for each claim, Gemini
    searches the live web and compares the claim against current evidence
    │
    ▼
4. Report — color-coded verdicts in the UI, with explanation, corrected fact,
    and source links; exportable as CSV
```

### Why this design

- **Two-pass LLM pipeline** (extract, then verify) instead of one big prompt. Asking a model to
  both find claims *and* verify them in a single pass tends to produce shallow or skipped
  verification on long documents. Separating the steps keeps each call focused and lets us run
  a fresh, grounded search per claim rather than once for the whole document.
- **Gemini's built-in Google Search grounding tool** is used instead of a separate search API.
  This keeps the architecture to a single provider/key, returns real citation URLs via
  `groundingMetadata` (not just text the model claims to have read), and — practically — Gemini
  is the only major LLM provider with a genuinely free, no-credit-card API tier, which matters
  for a take-home assessment.
- **"Inaccurate" vs "False" is an explicit instruction**, not an afterthought — the verification
  prompt specifically tells the model to classify "outdated but once-true" claims (e.g. a stale
  funding figure or a superseded ranking) as *Inaccurate*, and reserve *False* for fabricated or
  directly contradicted claims. This is the distinction a real trap document is designed to test.
- **Claim cap (25 per document)** keeps the free-tier daily request quota (1,500 requests/day)
  safe even on long PDFs. Most real marketing decks contain far fewer than 25 checkable claims;
  if a document exceeds this, the UI tells the user explicitly rather than silently dropping
  results.

---

## Tech stack

| Layer | Choice |
|---|---|
| Frontend | Streamlit |
| PDF parsing | PyMuPDF (`fitz`) |
| LLM | Gemini 2.5 Flash via the `google-genai` SDK |
| Live verification | Gemini's native Google Search grounding tool (no separate search API) |
| Deployment | Streamlit Community Cloud |
| Cost | $0 — Google AI Studio's Gemini API free tier requires no credit card |

---

## Running locally

```bash
git clone <this-repo-url>
cd factcheck-agent
pip install -r requirements.txt

# Provide your API key either via environment variable...
export GEMINI_API_KEY="AQ.Ab8RN6Lw-w3AJYxIIvHIt8rRPKH1bH4zSU_EnTb7GSar0RYrXQ"

# ...or via Streamlit secrets (recommended for consistency with deployment):
cp .streamlit/secrets.toml.example .streamlit/secrets.toml
# then edit .streamlit/secrets.toml and paste your real key

streamlit run app.py
```

The app will be live at `http://localhost:8501`. If no key is found in secrets/env, the sidebar
will prompt for one (useful for quick local testing — the key is never stored, only held in the
running session).

### Generating a test "trap" PDF

```bash
python make_trap_pdf.py
```

This creates `trap_document.pdf` containing a mix of true, outdated, and entirely fabricated
claims (a fictional company claiming to have overtaken AWS, an outdated CPU spec presented as
cutting-edge, a fabricated funding round, etc.) — useful for sanity-checking the pipeline end to
end before relying on a real evaluator's trap document.

---

## Getting a free Gemini API key (no credit card required)

1. Go to [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
2. Sign in with any Google account.
3. Click **Create API key**. That's it — no billing setup, no card.
4. The free tier covers Gemini 2.5 Flash at roughly 1,500 requests/day, which is comfortably
   enough for many full document runs.

Note: free-tier traffic may be used by Google to improve their products, so avoid running this
on documents containing sensitive/confidential data. For a marketing PDF or this assignment's
trap document, that's a non-issue.

---

## Deploying to Streamlit Community Cloud

1. Push this repo to GitHub.
2. Go to [share.streamlit.io](https://share.streamlit.io) and sign in with GitHub.
3. Click **New app**, select this repository, branch `main`, and set the main file to `app.py`.
4. Before deploying (or after, under **Settings → Secrets**), add:
   ```toml
   GEMINI_API_KEY = "your-real-key"
   ```
5. Deploy. The app will rebuild automatically on every push to `main`.

---

## Known limitations

- PDFs that are scanned images with no embedded text layer won't extract any text (no OCR step in
  this version). Text-based PDFs (the vast majority of marketing decks/reports) work fully.
- Verification quality depends on the live web actually having indexed information about the
  claim's subject. Extremely obscure or very recent claims may come back as "Unverifiable" rather
  than confidently True/False — this is intentional; the app does not guess when evidence is thin.
- Documents with more than 25 checkable claims are truncated to the first 25 to stay safely
  within free-tier daily quotas; this limit is configurable in `factcheck_core.py`
  (`MAX_CLAIMS_TO_VERIFY`).
- The free tier has request-rate limits (requests/minute). The app adds a small delay between
  claim verifications to stay under these; very large documents may take a few minutes to
  process fully.

---

## Repository structure

```
factcheck-agent/
├── app.py                       # Streamlit frontend
├── factcheck_core.py            # Extraction + verification pipeline logic
├── make_trap_pdf.py             # Generates a synthetic test PDF with planted false/outdated claims
├── requirements.txt
├── .streamlit/secrets.toml.example
├── .gitignore
└── README.md
```
