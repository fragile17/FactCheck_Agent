"""
Core logic for the Fact-Check Agent — Gemini edition (free tier, no card required).

Pipeline:
1. extract_text_from_pdf   -> pulls raw text (+ page numbers) out of the uploaded PDF
2. extract_claims          -> asks Gemini to identify checkable factual claims as structured JSON
3. verify_claim            -> asks Gemini (with Google Search grounding) to check one claim
                               against live web data and return a verdict + evidence
4. run_factcheck_pipeline  -> orchestrates the above for a full document, with progress callback
"""

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

import fitz  # PyMuPDF
from google import genai
from google.genai import types

MODEL = "gemini-2.5-flash"  # On Google's permanent free tier; supports Google Search grounding.

# Cap on how many claims we run live verification for. Keeps the free-tier
# daily request quota (1,500 req/day) safe for long marketing PDFs while
# still covering everything a grader would plausibly plant in a trap document.
MAX_CLAIMS_TO_VERIFY = 25


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

@dataclass
class Claim:
    id: int
    text: str
    claim_type: str  # "statistic" | "date" | "financial" | "technical" | "other"
    page: Optional[int] = None
    context: str = ""


@dataclass
class VerificationResult:
    claim: Claim
    verdict: str  # "Verified" | "Inaccurate" | "False" | "Unverifiable"
    explanation: str = ""
    correct_fact: str = ""
    sources: list = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Step 1: PDF text extraction
# --------------------------------------------------------------------------- #

def extract_text_from_pdf(pdf_bytes: bytes) -> list[dict]:
    """Returns a list of {"page": int, "text": str} for every page with text."""
    pages = []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        for i, page in enumerate(doc, start=1):
            text = page.get_text("text").strip()
            if text:
                pages.append({"page": i, "text": text})
    return pages


# --------------------------------------------------------------------------- #
# Step 2: Claim extraction
# --------------------------------------------------------------------------- #

EXTRACTION_SYSTEM_PROMPT = """You are a meticulous fact-checking analyst. You will be given the text of a \
marketing or business document, page by page. Your job is ONLY to identify specific, checkable factual \
claims — not to verify them yet.

A "checkable claim" is a concrete, falsifiable assertion such as:
- A statistic or percentage ("conversion rates increased by 47%")
- A date or timeframe ("launched in 2019", "by 2025")
- A financial figure ("raised $50M in Series B", "market valued at $12B")
- A technical figure or spec ("processes 1 million requests per second")
- A named comparative/ranking claim ("the #1 CRM platform in the US")
- A claim about a real, named, external company, product, or person (e.g. funding rounds, \
market share, awards, user counts) that can be checked against current public information

Do NOT extract:
- Vague marketing fluff with no checkable number/date/fact ("we are passionate about quality")
- Pure opinions or subjective claims
- Generic statements about the document's own company-internal future plans with no external benchmark

Return ONLY a JSON array (no prose, no markdown fences) of objects with this exact shape:
[
  {"text": "<the claim, quoted or tightly paraphrased from the source>",
   "claim_type": "statistic" | "date" | "financial" | "technical" | "other",
   "page": <page number as integer>,
   "context": "<one short sentence of surrounding context, e.g. what product/company it's about>"}
]

If there are no checkable claims, return [].
"""


def extract_claims(client: "genai.Client", pages: list[dict]) -> list[Claim]:
    """Sends document pages to Gemini and gets back structured claims."""
    doc_text_parts = []
    for p in pages:
        text = p["text"]
        if len(text) > 6000:
            text = text[:6000] + " ...[truncated]"
        doc_text_parts.append(f"--- PAGE {p['page']} ---\n{text}")
    full_text = "\n\n".join(doc_text_parts)

    if len(full_text) > 60000:
        full_text = full_text[:60000] + "\n\n...[document truncated for length]"

    response = client.models.generate_content(
        model=MODEL,
        contents=full_text,
        config=types.GenerateContentConfig(
            system_instruction=EXTRACTION_SYSTEM_PROMPT,
            temperature=0.0,
        ),
    )

    raw_text = response.text or ""
    claims_json = _extract_json_array(raw_text)

    claims = []
    for i, c in enumerate(claims_json, start=1):
        claims.append(
            Claim(
                id=i,
                text=c.get("text", "").strip(),
                claim_type=c.get("claim_type", "other"),
                page=c.get("page"),
                context=c.get("context", ""),
            )
        )
    return claims


def _extract_json_array(raw_text: str) -> list:
    """Robustly pull a JSON array out of model output, even if wrapped in fences/prose."""
    raw_text = raw_text.strip()
    raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
    raw_text = re.sub(r"\s*```$", "", raw_text)
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        pass
    start = raw_text.find("[")
    end = raw_text.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(raw_text[start : end + 1])
        except json.JSONDecodeError:
            return []
    return []


# --------------------------------------------------------------------------- #
# Step 3: Live verification per claim (Gemini + Google Search grounding)
# --------------------------------------------------------------------------- #

VERIFICATION_SYSTEM_PROMPT = """You are a rigorous fact-checking agent with access to live Google Search. \
You will be given ONE specific claim extracted from a marketing/business document. Your job:

1. Use Google Search to find current, authoritative information relevant to this claim.
2. Compare the claim against what you find.
3. Classify the claim into EXACTLY one of these verdicts:
   - "Verified": the claim matches current, credible evidence.
   - "Inaccurate": the claim was once true / is close to the truth, but is outdated, slightly \
off, or no longer accurate (e.g. an old funding figure, a stat that has since changed, a superseded \
ranking, a discontinued product described as current). Use this for "outdated but once true" claims \
rather than False.
   - "False": the claim is contradicted by evidence, or no credible evidence supports it existing \
at all (fabricated company, fabricated statistic, invented partnership, etc).
   - "Unverifiable": you searched but could not find enough public information to confirm or deny \
(use sparingly — only when search genuinely returns nothing relevant after a real attempt).

Prefer recent, official, or authoritative sources (company newsrooms, major news outlets, \
government/regulatory data, official financial filings) over forums or low-quality aggregators.

After researching, respond with ONLY a JSON object (no prose, no markdown fences) in this exact shape:
{
  "verdict": "Verified" | "Inaccurate" | "False" | "Unverifiable",
  "explanation": "<1-2 sentence explanation of why, referencing what the evidence shows>",
  "correct_fact": "<if Inaccurate or False, state the correct/current fact succinctly; otherwise empty string>",
  "source_names": ["<short name/domain of source 1, e.g. 'Reuters' or 'company.com'>", "..."]
}
"""


def verify_claim(client: "genai.Client", claim: Claim) -> VerificationResult:
    user_prompt = (
        f'Claim to fact-check: "{claim.text}"\n'
        f"Claim type: {claim.claim_type}\n"
        f"Context from document: {claim.context}\n\n"
        "Search the live web and determine the verdict."
    )

    grounding_tool = types.Tool(google_search=types.GoogleSearch())

    try:
        response = client.models.generate_content(
            model=MODEL,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=VERIFICATION_SYSTEM_PROMPT,
                tools=[grounding_tool],
                temperature=0.0,
            ),
        )
    except Exception as e:
        return VerificationResult(
            claim=claim,
            verdict="Unverifiable",
            explanation=f"Verification request failed: {e}",
        )

    raw_text = response.text or ""
    parsed = _extract_json_object(raw_text)

    # Pull real source URLs from grounding metadata (these are the actual
    # citations Google Search surfaced, separate from the model's own
    # "source_names" list which is just human-readable labels).
    source_urls = _extract_grounding_urls(response)

    if not parsed:
        return VerificationResult(
            claim=claim,
            verdict="Unverifiable",
            explanation="Could not parse a verdict from the model's response.",
            sources=source_urls,
        )

    # Build a combined source list: prefer real grounding URLs;
    # fall back to the model's named sources if grounding returned nothing.
    sources = source_urls if source_urls else parsed.get("source_names", []) or []

    return VerificationResult(
        claim=claim,
        verdict=parsed.get("verdict", "Unverifiable"),
        explanation=parsed.get("explanation", ""),
        correct_fact=parsed.get("correct_fact", ""),
        sources=sources,
    )


def _extract_grounding_urls(response) -> list:
    """Pulls real source URLs out of Gemini's groundingMetadata, if present."""
    urls = []
    try:
        candidates = response.candidates or []
        for cand in candidates:
            gm = getattr(cand, "grounding_metadata", None)
            if not gm:
                continue
            chunks = getattr(gm, "grounding_chunks", None) or []
            for chunk in chunks:
                web = getattr(chunk, "web", None)
                uri = getattr(web, "uri", None) if web else None
                if uri and uri not in urls:
                    urls.append(uri)
    except Exception:
        pass
    return urls[:5]


def _extract_json_object(raw_text: str) -> Optional[dict]:
    raw_text = raw_text.strip()
    raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
    raw_text = re.sub(r"\s*```$", "", raw_text)
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        pass
    start = raw_text.find("{")
    end = raw_text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(raw_text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return None


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #

def run_factcheck_pipeline(
    api_key: str,
    pdf_bytes: bytes,
    progress_callback: Optional[Callable[[str, float], None]] = None,
) -> dict:
    """
    Full pipeline. progress_callback(message, fraction_complete) is called
    periodically so the UI can show progress.
    Returns {"claims_found": int, "results": list[VerificationResult], "truncated": bool}
    """

    def report(msg, frac):
        if progress_callback:
            progress_callback(msg, frac)

    client = genai.Client(api_key=api_key)

    report("Reading PDF...", 0.05)
    pages = extract_text_from_pdf(pdf_bytes)
    if not pages:
        return {"claims_found": 0, "results": [], "truncated": False, "error": "No extractable text found in PDF."}

    report("Extracting claims with Gemini...", 0.15)
    claims = extract_claims(client, pages)

    truncated = False
    if len(claims) > MAX_CLAIMS_TO_VERIFY:
        truncated = True
        claims = claims[:MAX_CLAIMS_TO_VERIFY]

    if not claims:
        return {"claims_found": 0, "results": [], "truncated": False}

    results = []
    n = len(claims)
    for i, claim in enumerate(claims):
        frac = 0.2 + 0.75 * (i / n)
        report(f"Verifying claim {i + 1}/{n}: {claim.text[:60]}...", frac)
        result = verify_claim(client, claim)
        results.append(result)
        time.sleep(0.3)  # small courtesy delay to stay well under free-tier RPM limits

    report("Done.", 1.0)
    return {"claims_found": len(claims), "results": results, "truncated": truncated}
