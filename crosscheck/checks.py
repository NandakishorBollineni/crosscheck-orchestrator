"""Deterministic checks.

The audit agent is a language model, so it can be talked into agreeing with a
claim. These checks are the part of the audit that cannot be talked into
anything: they compare the claim against the retrieved text with plain string
and number matching.

Four checks per claim:

  citation_exists   every cited passage id exists in this run
  number_grounded   every number in the claim appears in the cited passages
  lexical_support   the claim shares enough content words with a cited passage
  quote_verified    the auditor's own supporting quote is really in the passage

A claim can only be marked supported when the model says supported AND all
four checks pass.
"""

from __future__ import annotations

import difflib
import re

STOPWORDS = set("""a an the and or but if then than that this these those of in on at to for
from by with without within about into over under as is are was were be been being it its
their there here they them we you i he she his her not no nor so such can could may might
will would should do does did done have has had also more most less least very much many
some any each other others between during after before above below up down out off again
further once only own same too s t just don now""".split())

NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def normalize(text: str) -> str:
    text = text.lower()
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'")
    text = re.sub(r"\[[0-9]+\]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def numbers_in(text: str) -> set[str]:
    out = set()
    for raw in NUMBER_RE.findall(text):
        cleaned = raw.replace(",", "")
        if cleaned.endswith(".0"):
            cleaned = cleaned[:-2]
        out.add(cleaned)
    return out


def number_grounded(claim_text: str, passage_texts: list[str]) -> tuple[bool, str]:
    claim_numbers = numbers_in(claim_text)
    if not claim_numbers:
        return True, "no numbers to check"
    haystack = " ".join(normalize(p) for p in passage_texts)
    haystack = haystack.replace(",", "")
    missing = sorted(n for n in claim_numbers if n not in haystack)
    if missing:
        return False, "numbers not in cited passages: " + ", ".join(missing)
    return True, f"all {len(claim_numbers)} numbers appear in the cited passages"


def lexical_support(claim_text: str, passage_texts: list[str],
                    threshold: float = 0.30) -> tuple[bool, str]:
    claim_tokens = {t for t in _tokens(claim_text)}
    if not claim_tokens:
        return False, "claim has no content words"
    best = 0.0
    for passage in passage_texts:
        passage_tokens = set(_tokens(passage))
        if not passage_tokens:
            continue
        best = max(best, len(claim_tokens & passage_tokens) / len(claim_tokens))
    if best < threshold:
        return False, f"only {best:.0%} of the claim's content words appear in the cited text"
    return True, f"{best:.0%} of the claim's content words appear in the cited text"


def quote_verified(quote: str, passage_texts: list[str]) -> tuple[bool, str]:
    if not quote or not quote.strip():
        return False, "the auditor gave no supporting quote"
    needle = normalize(quote)
    haystack = " ".join(normalize(p) for p in passage_texts)
    if needle in haystack:
        return True, "auditor quote found verbatim in the cited text"
    matcher = difflib.SequenceMatcher(None, needle, haystack, autojunk=False)
    match = matcher.find_longest_match(0, len(needle), 0, len(haystack))
    if match.size >= 0.85 * len(needle):
        return True, f"auditor quote matches the cited text ({match.size}/{len(needle)} chars)"
    return False, "the auditor's quote does not appear in the cited text (fabricated evidence)"


def evaluate_claim(claim: dict, passages: dict[str, dict], judgement: dict | None) -> dict:
    """Combine the model judgement with the deterministic checks."""
    cited_ids = [eid for eid in claim.get("evidence_ids", []) if eid in passages]
    missing_ids = [eid for eid in claim.get("evidence_ids", []) if eid not in passages]
    texts = [passages[eid]["text"] for eid in cited_ids]

    checks = []
    ok = True

    if missing_ids:
        ok = False
        checks.append({"name": "citation_exists", "pass": False,
                       "detail": "cited passage ids that do not exist: " + ", ".join(missing_ids)})
    elif not cited_ids:
        ok = False
        checks.append({"name": "citation_exists", "pass": False,
                       "detail": "claim cites no passage"})
    else:
        checks.append({"name": "citation_exists", "pass": True,
                       "detail": f"{len(cited_ids)} cited passage(s)"})

    if texts:
        passed, detail = number_grounded(claim["text"], texts)
        checks.append({"name": "number_grounded", "pass": passed, "detail": detail})
        ok = ok and passed

        passed, detail = lexical_support(claim["text"], texts)
        checks.append({"name": "lexical_support", "pass": passed, "detail": detail})
        ok = ok and passed
    else:
        ok = False

    model_verdict = (judgement or {}).get("verdict", "unsupported")
    quote = (judgement or {}).get("quote", "")

    if model_verdict == "unsupported":
        checks.append({"name": "quote_verified", "pass": False,
                       "detail": "auditor marked the claim unsupported"})
        ok = False
    elif texts:
        passed, detail = quote_verified(quote, texts)
        checks.append({"name": "quote_verified", "pass": passed, "detail": detail})
        ok = ok and passed

    if not ok:
        verdict = "unsupported"
    elif model_verdict == "partial":
        verdict = "partial"
    else:
        verdict = "supported"

    return {
        "id": claim.get("id"),
        "text": claim.get("text", ""),
        "evidence_ids": claim.get("evidence_ids", []),
        "verdict": verdict,
        "model_verdict": model_verdict,
        "model_reason": (judgement or {}).get("reason", ""),
        "quote": quote,
        "checks": checks,
    }


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9%]+", normalize(text))
            if len(t) > 2 and t not in STOPWORDS]
