# Architecture

Crosscheck is a supervisor plus three agents and a set of deterministic checks. This
document is the design record: what each part owns, what it is allowed to produce, and
what happens when it fails.

## Shape of a run

```
api/index.py  (HTTP)  ──►  Orchestrator.run(question)
                             │
                             ├── agents.plan()      LLM  → Plan
                             ├── Retriever.search() tool → passages[]
                             ├── agents.draft()     LLM  → claims[] + answer
                             ├── agents.audit()     LLM  → verdict per claim
                             ├── checks.evaluate_claim()  pure functions
                             ├── agents.draft(feedback)   LLM  (repair, ≤1 round)
                             └── Orchestrator._decide()   policy
```

Everything a run does is appended to a `Trace` as an event with a phase, agent,
status, latency and token count. The trace is returned with the result and rendered as
a waterfall in the UI, so a judge or a debugger can see the run rather than a summary
of it.

## Components

### `crosscheck/llm.py` — provider client

Speaks the OpenAI chat-completions shape. One public method, `complete_json`, which
returns parsed JSON or raises. It owns:

* **Timeouts** on every call (25 s default).
* **Retries** with exponential backoff on 429, 5xx and network errors.
* **Model fallback**: after the primary model exhausts its attempts, the same call is
  retried once on a second model. This is why a rate-limited run still completes.
* **JSON repair**: if the reply does not parse, the model gets its own output back with
  one instruction to return valid JSON. A second failure raises.
* **Fault injection** for the demo: `llm_500`, `bad_json`.

`LLMUnavailable` (two or more hard failures) is a different signal from `LLMError`: the
supervisor degrades the run instead of failing it.

### `crosscheck/tools.py` — retrieval

Two key-free public sources: the Wikipedia search API (with `explaintext` extracts) and
Europe PMC (abstracts). The retriever owns what the agents should never think about:

* per-call timeout, retry with backoff
* a minimum interval between calls to the same host
* an in-process cache keyed by `source::query::limit`, reported on the trace as a hit
* passage chunking with **stable ids** derived from a hash of title and text, so a
  claim's citation is reproducible across runs

Retrieval failure is not fatal: a source that fails after its retries is recorded and
the run continues with the other source's passages. Zero passages is a legitimate
outcome that leads to abstention.

### `crosscheck/agents.py` — three roles, three contracts

Each agent has a system prompt that states its job and its prohibitions, and an output
contract that is validated in code. A contract violation triggers one retry with the
validation error appended, then raises.

| Agent | Input | Output contract |
| --- | --- | --- |
| Planner | question | 1–3 sub-questions, 1–2 short queries each, retrieval kind |
| Answer | question + numbered passages | 2–5 atomic claims with `evidence_ids`, plus a short answer |
| Auditor | claims + only their cited passages | verdict (`supported` / `partial` / `unsupported`), reason, and the **exact quote** relied on |

The auditor never sees a passage a claim did not cite. That is deliberate: it cannot
rescue a claim with unrelated context.

### `crosscheck/checks.py` — the part that cannot be talked into agreeing

An LLM auditor can be persuaded by a confident-sounding claim. These four checks
cannot:

1. **`citation_exists`** — the cited ids must exist in this run, and there must be at
   least one.
2. **`number_grounded`** — every number in the claim must appear in the cited text,
   after normalising thousands separators and trailing `.0`.
3. **`lexical_support`** — at least 30% of the claim's content words (stopwords
   removed) must appear in a cited passage.
4. **`quote_verified`** — the auditor's quote must be found in the cited text, either
   verbatim after normalisation or with a longest-common-substring of at least 85% of
   its length. A fabricated quote fails the claim, which is how the checker itself is
   checked.

A claim is `supported` only when the model says supported **and** all four checks pass.
A failed deterministic check overrides a model verdict of `supported`.

### `crosscheck/orchestrator.py` — the supervisor

Owns the loop and every policy decision:

* **Step budget and deadline**: `max_rounds` (default 2) and `deadline_ms` (default
  40 s). The deadline is checked before each model or tool call.
* **Audit loop**: audit → if failures, one repair round with structured feedback (the
  failed claim, its verdict, and the failing check details) → re-audit.
* **Release policy**: `coverage = (supported + 0.5 × partial) / total`. The answer is
  released only if at least one claim is supported and coverage clears
  `min_coverage` (default 0.7). Otherwise the run abstains, keeps the verified
  fragments visible, and names what failed.
* **Degraded mode**: `LLMUnavailable` or a missed deadline produces a run that returns
  the evidence it retrieved and an explicit statement that no answer was produced.

## State and cost

Run state lives in the returned result and the trace; there is no database. The
retrieval cache is process-local and resets with the function instance. A run makes
3–5 model calls (plan, draft, audit, optional repair and re-audit); the UI shows the
count and the token totals from the provider's usage metadata.

## Deployment

`api/index.py` is a single Vercel Python function using only the standard library. It
holds `dispatch(method, path, body)`, which the local dev server (`dev.py`) calls
directly, so local and deployed behaviour are the same code path. Static files live in
`public/` and are served by Vercel's static layer. `vercel.json` maps `/api/*` to the
function and allows a 60-second budget.

## Known limits

* A claim can be "supported" by a passage that is itself wrong. The audit checks
  consistency with retrieved sources, not truth.
* Multi-hop reasoning is out of scope: claims are checked against the passages they
  cite, not against a chain of inference.
* The lexical check is a blunt instrument; a paraphrased claim with few shared content
  words can fail even when it is supported. That is a deliberate trade: false
  abstention over false confidence.
* Passage windows are 1,200–1,400 characters, so a claim that needs a fact stated
  elsewhere in a long article can fail.
