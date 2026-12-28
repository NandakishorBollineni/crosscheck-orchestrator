"""The three agents.

Each one is a role with its own system prompt, its own output contract and its
own validation. They never talk to each other directly: the supervisor passes
structured data between them, which is what makes each step inspectable and
independently re-runnable.

  Planner  -> sub-questions and search queries
  Answerer -> atomic claims, each tied to passage ids, plus a short answer
  Auditor  -> a verdict per claim, with the exact quote it relied on
"""

from __future__ import annotations

import json

from .llm import LLMError

PLAN_SCHEMA = """{
  "sub_questions": [{"question": "string", "queries": ["string", "..."]}],
  "kind": "general" | "clinical"
}"""

ANSWER_SCHEMA = """{
  "claims": [{"id": "c1", "text": "string", "evidence_ids": ["wiki-ab12cd", "..."]}],
  "answer": "string"
}"""

AUDIT_SCHEMA = """{
  "judgements": [{"claim_id": "c1",
                  "verdict": "supported" | "partial" | "unsupported",
                  "reason": "string",
                  "quote": "exact words copied from the cited passage, or empty"}]
}"""

PLANNER_SYSTEM = """You are the planner in a multi-agent research system.
You do not answer the question. You decide how to look it up.

Rules:
- Split the question into one to three sub-questions that together would answer it.
- For each sub-question give one or two short search queries of three to six words.
- Set kind to "clinical" when the question is about medicine, health, biology or
  clinical evidence, so the retriever also searches a biomedical literature index.
  Otherwise set kind to "general".
- Never add facts of your own. Never answer the question."""

ANSWERER_SYSTEM = """You are the answer agent in a multi-agent research system.
You answer only from the numbered passages you are given. Your output is audited
by a second agent and by deterministic string checks, so an unsupported claim
will be caught and the whole answer can be withheld.

Rules:
- Write two to five atomic factual claims. One fact per claim, no compound claims.
- Every claim must cite at least one passage id from the list, in evidence_ids.
- Use only what the passages state. Do not add outside knowledge, do not infer,
  do not round numbers, do not generalise.
- If the passages do not support the question, return an empty claims list and
  say in answer that the retrieved passages do not answer it.
- Then write a short answer of two to four sentences that is a synthesis of your
  claims only. It must not contain a fact that is not in one of the claims."""

AUDITOR_SYSTEM = """You are the audit agent in a multi-agent research system.
You are given claims and, for each claim, the exact passages it cites. You judge
whether those passages, on their own, support the claim. You are the reason this
system can be trusted, so you are strict.

Verdicts:
- "supported": every material part of the claim is stated in the cited passages.
- "partial": the passages support part of the claim, but not all of it.
- "unsupported": the passages do not support the claim, or the claim adds
  numbers, dates, names or qualifiers that are not in them.

For each claim also return quote: the exact span copied character for character
from the cited passage that supports your verdict. If the claim is unsupported,
return an empty quote. A quote that is not in the passage is treated as
fabricated evidence and the claim fails.

Never use outside knowledge. Never soften a verdict to be helpful."""

REPAIR_NOTE = """This is repair round {round}. The previous draft was audited and some
claims failed. Rewrite the claims using only the passages below:

- Drop a claim if the passages do not support it.
- Rewrite a claim if only part of it was supported, keeping only the supported part.
- You may cite different passage ids than the previous draft.
- Keep the claims that already passed, unchanged."""


def plan(client, question: str, trace) -> dict:
    prompt = f"Question: {question}\n\nProduce the research plan."
    data = _call(client, PLANNER_SYSTEM, prompt, PLAN_SCHEMA, _validate_plan,
                 trace, step="plan")
    subs = data["sub_questions"][:3]
    for sub in subs:
        sub["queries"] = [q for q in sub.get("queries", []) if q.strip()][:2]
    if not subs or not any(sub["queries"] for sub in subs):
        raise LLMError("planner returned no usable queries")
    return {"sub_questions": subs, "kind": data.get("kind", "general")}


def draft(client, question: str, passages: list[dict], trace,
          feedback: list[dict] | None = None, round_no: int = 1) -> dict:
    prompt = _evidence_block(question, passages)
    if feedback:
        prompt += "\n\n" + REPAIR_NOTE.format(round=round_no) + "\n\n" + json.dumps(
            feedback, indent=2)[:4000]
    data = _call(client, ANSWERER_SYSTEM, prompt, ANSWER_SCHEMA, _validate_answer,
                 trace, step="repair" if feedback else "draft")
    return {"claims": data["claims"][:6], "answer": data.get("answer", "")}


def audit(client, claims: list[dict], passages: dict[str, dict], trace) -> dict[str, dict]:
    payload = []
    for claim in claims:
        cited = [passages[eid] for eid in claim.get("evidence_ids", []) if eid in passages]
        payload.append({
            "claim_id": claim["id"],
            "claim": claim["text"],
            "cited_passages": [{"id": p["id"], "title": p["title"], "text": p["text"][:1200]}
                               for p in cited],
        })
    prompt = ("Judge each claim against its cited passages.\n\n"
              + json.dumps(payload, indent=2)[:12000])
    data = _call(client, AUDITOR_SYSTEM, prompt, AUDIT_SCHEMA, _validate_audit,
                 trace, step="audit")
    return {j["claim_id"]: j for j in data["judgements"]}


# --------------------------------------------------------------------- helpers
def _evidence_block(question: str, passages: list[dict]) -> str:
    lines = [f"Question: {question}", "", "Passages:"]
    for p in passages:
        lines.append(f"[{p['id']}] {p['title']} ({p['source']})")
        lines.append(p["text"][:1200])
        lines.append("")
    return "\n".join(lines)


def _call(client, system: str, prompt: str, schema_hint: str, validate, trace,
          step: str) -> dict:
    data = client.complete_json(system, prompt, schema_hint, trace=trace, step=step)
    error = validate(data)
    if error is None:
        return data
    if trace is not None:
        trace.add(step=step, agent="schema-guard", kind="repair", status="warn",
                  detail=f"output broke the contract: {error}")
    retry_prompt = (prompt + "\n\nYour previous reply broke the output contract: "
                    + error + "\nReply again with only the JSON object.")
    data = client.complete_json(system, retry_prompt, schema_hint, trace=trace,
                                step=step + ":retry")
    error = validate(data)
    if error is not None:
        raise LLMError(f"{step} output invalid after retry: {error}")
    return data


def _validate_plan(data: dict) -> str | None:
    subs = data.get("sub_questions")
    if not isinstance(subs, list) or not subs:
        return "sub_questions must be a non-empty list"
    for sub in subs:
        if not isinstance(sub, dict) or not sub.get("question"):
            return "each sub_question needs a question string"
        if not isinstance(sub.get("queries"), list):
            return "each sub_question needs a queries list"
    if data.get("kind") not in ("general", "clinical"):
        return 'kind must be "general" or "clinical"'
    return None


def _validate_answer(data: dict) -> str | None:
    claims = data.get("claims")
    if not isinstance(claims, list):
        return "claims must be a list"
    if not isinstance(data.get("answer"), str):
        return "answer must be a string"
    for i, claim in enumerate(claims):
        if not isinstance(claim, dict) or not claim.get("text"):
            return f"claim {i} needs a text string"
        if not isinstance(claim.get("evidence_ids"), list):
            return f"claim {i} needs an evidence_ids list"
        claim.setdefault("id", f"c{i + 1}")
    return None


def _validate_audit(data: dict) -> str | None:
    judgements = data.get("judgements")
    if not isinstance(judgements, list):
        return "judgements must be a list"
    for j in judgements:
        if not isinstance(j, dict) or not j.get("claim_id"):
            return "each judgement needs a claim_id"
        if j.get("verdict") not in ("supported", "partial", "unsupported"):
            return "verdict must be supported, partial or unsupported"
    return None
