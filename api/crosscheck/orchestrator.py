"""The supervisor.

One run is a bounded loop: plan, retrieve, draft, audit, repair, then either
release an answer or withhold it. The supervisor owns every policy decision:

  * a step budget and a wall-clock deadline for the whole run
  * the audit loop, capped at `max_rounds`
  * the release policy: an answer ships only when enough of its claims survive
    the audit; otherwise the run abstains and says why
  * degraded mode: if the model provider fails past its retries, the run
    returns the evidence it did retrieve and says the answer was not produced,
    instead of guessing

Nothing here calls a model directly: it calls the agents, and records what they
did on the trace.
"""

from __future__ import annotations

import time
import uuid

from . import agents, checks
from .llm import LLMError, LLMUnavailable
from .tools import Retriever
from .trace import Trace

DEFAULT_OPTIONS = {
    "max_rounds": 2,
    "min_coverage": 0.7,
    "deadline_ms": 40000,
    "max_passages": 8,
}


class DeadlineExceeded(Exception):
    pass


class Orchestrator:
    def __init__(self, client, retriever: Retriever | None = None, options=None):
        self.client = client
        self.retriever = retriever or Retriever()
        self.options = dict(DEFAULT_OPTIONS)
        self.options.update(options or {})

    def run(self, question: str) -> dict:
        run_id = uuid.uuid4().hex[:12]
        trace = Trace()
        deadline = time.time() + self.options["deadline_ms"] / 1000.0
        result = {
            "run_id": run_id,
            "question": question,
            "status": "error",
            "answer": "",
            "caveat": "",
            "plan": {},
            "claims": [],
            "evidence": [],
            "coverage": 0.0,
            "rounds": 0,
            "policy": {
                "min_coverage": self.options["min_coverage"],
                "max_rounds": self.options["max_rounds"],
                "deadline_ms": self.options["deadline_ms"],
            },
        }

        try:
            self._check_deadline(deadline, trace, "plan")
            plan = agents.plan(self.client, question, trace)
            result["plan"] = plan

            passages = self._retrieve(plan, trace, deadline)
            result["evidence"] = [dict(p) for p in passages]
            if not passages:
                trace.mark("finalize", "abstained", "no evidence retrieved")
                result["status"] = "abstained"
                result["answer"] = ("I could not answer this: the retrieval step "
                                    "returned no usable passages.")
                return self._finish(result, trace)

            by_id = {p["id"]: p for p in passages}
            draft = agents.draft(self.client, question, passages, trace)

            evaluated: list[dict] = []
            rounds = 0
            for round_no in range(1, self.options["max_rounds"] + 1):
                if not draft["claims"]:
                    break
                self._check_deadline(deadline, trace, "audit")
                judgements = agents.audit(self.client, draft["claims"], by_id, trace)
                evaluated = [checks.evaluate_claim(claim, by_id, judgements.get(claim["id"]))
                             for claim in draft["claims"]]
                rounds = round_no
                failed = [c for c in evaluated if c["verdict"] != "supported"]
                trace.mark("audit", "ok" if not failed else "warn",
                           f"round {round_no}: {len(evaluated) - len(failed)}/"
                           f"{len(evaluated)} claims verified")
                if not failed:
                    break
                if round_no == self.options["max_rounds"]:
                    break
                self._check_deadline(deadline, trace, "repair")
                feedback = [{"claim_id": c["id"], "claim": c["text"],
                             "verdict": c["verdict"], "reason": c["model_reason"] or
                             "; ".join(k["detail"] for k in c["checks"] if not k["pass"])}
                            for c in failed]
                draft = agents.draft(self.client, question, passages, trace,
                                     feedback=feedback, round_no=round_no + 1)

            result["claims"] = evaluated
            result["rounds"] = rounds
            result["answer_draft"] = draft.get("answer", "")
            self._decide(result, trace, draft)
            return self._finish(result, trace)

        except DeadlineExceeded:
            trace.mark("finalize", "degraded", "run deadline reached before the answer was verified")
            result["status"] = "degraded"
            result["answer"] = ("The run hit its time limit before the audit finished, so no "
                                "verified answer was released. The retrieved evidence is below.")
            return self._finish(result, trace)
        except LLMUnavailable as exc:
            trace.mark("finalize", "degraded",
                       f"model provider unavailable after retries: {str(exc)[:160]}")
            result["status"] = "degraded"
            result["answer"] = ("The model provider failed past its retries, so this run "
                                "produced no answer. That is the guardrail working: the "
                                "system will not emit an unverified answer.")
            return self._finish(result, trace)
        except LLMError as exc:
            trace.mark("finalize", "error", str(exc)[:200])
            result["status"] = "error"
            result["answer"] = f"The run failed: {exc}"
            return self._finish(result, trace)

    # ----------------------------------------------------------------- private
    def _retrieve(self, plan: dict, trace, deadline) -> list[dict]:
        passages: dict[str, dict] = {}
        for sub in plan["sub_questions"]:
            for query in sub["queries"]:
                self._check_deadline(deadline, trace, "retrieve")
                for passage in self.retriever.search(query, kind=plan["kind"], trace=trace):
                    passages.setdefault(passage["id"], passage)
                if len(passages) >= self.options["max_passages"]:
                    break
            if len(passages) >= self.options["max_passages"]:
                break
        ordered = list(passages.values())[: self.options["max_passages"]]
        trace.mark("retrieve", "ok" if ordered else "warn",
                   f"{len(ordered)} unique passages from "
                   f"{len({p['source'] for p in ordered})} sources")
        return ordered

    def _decide(self, result: dict, trace, draft: dict) -> None:
        claims = result["claims"]
        total = len(claims)
        if total == 0:
            trace.mark("finalize", "abstained", "the answer agent produced no claims")
            result["status"] = "abstained"
            result["answer"] = ("I could not answer this from the retrieved sources. "
                                "No claim could be tied to a passage.")
            return

        supported = sum(1 for c in claims if c["verdict"] == "supported")
        partial = sum(1 for c in claims if c["verdict"] == "partial")
        coverage = (supported + 0.5 * partial) / total
        result["coverage"] = round(coverage, 3)
        dropped = [c for c in claims if c["verdict"] != "supported"]

        if supported == 0 or coverage < self.options["min_coverage"]:
            trace.mark("finalize", "abstained",
                       f"coverage {coverage:.0%} below the {self.options['min_coverage']:.0%} "
                       f"release threshold")
            result["status"] = "abstained"
            result["answer"] = (
                f"I am not releasing an answer. Only {supported} of {total} claims survived "
                f"the audit, below the {self.options['min_coverage']:.0%} threshold this run "
                "requires. The verified fragments and the failed claims are listed below.")
            return

        trace.mark("finalize", "answered",
                   f"coverage {coverage:.0%} clears the {self.options['min_coverage']:.0%} "
                   "release threshold")
        result["status"] = "answered"
        result["answer"] = draft.get("answer", "").strip()
        if dropped:
            result["caveat"] = (f"{supported} of {total} claims were verified; "
                                f"{len(dropped)} claim(s) failed the audit and are excluded "
                                "from what this answer may assert.")

    def _finish(self, result: dict, trace: Trace) -> dict:
        result["trace"] = trace.to_list()
        result["stats"] = {
            "elapsed_ms": trace.elapsed_ms,
            "llm_calls": self.client.calls,
            "prompt_tokens": self.client.prompt_tokens,
            "output_tokens": self.client.output_tokens,
            "events": len(trace.events),
        }
        return result

    def _check_deadline(self, deadline: float, trace: Trace, step: str) -> None:
        if time.time() > deadline:
            raise DeadlineExceeded(step)
