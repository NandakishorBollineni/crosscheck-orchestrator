# Crosscheck

A multi-agent research system where **no claim ships without a source**.

You ask a question. One agent plans the research, a second writes atomic claims tied
to the exact passages it read, and a third audits every claim against only those
passages. Plain string and number checks then re-verify the audit, including whether
the auditor's own quote is really in the source. If too few claims survive, the
system **withholds the answer** and says why.

Live demo: https://crosscheck-orchestrator.vercel.app

---

## Why this exists

Retrieval-augmented answers usually fail in one of two ways: the model adds a fact
that is not in the retrieved text, or it cites a passage that does not say what it
claims. Both look like a normal answer. The failure is silent.

Crosscheck treats "is this claim actually supported" as the product, not as a
prompt suggestion:

* every claim must cite passage ids, and those ids must exist in the run
* every number in a claim must appear in the cited text
* the claim must share enough content words with the cited text
* the auditor must return the exact quote it relied on, and that quote is checked
  against the passage — a fabricated quote fails the claim
* failed claims go back for one repair round, then the answer is released only if
  the verified share clears a threshold; otherwise the run abstains

## How a run works

```
question
   │
   ├─ Planner agent ─────────────► sub-questions + search queries
   │
   ├─ Retrieval tools ───────────► Wikipedia · Europe PMC
   │                              timeout, backoff, cache, stable passage ids
   │
   ├─ Answer agent ──────────────► claims[] each with evidence_ids + short answer
   │
   ├─ Audit agent ───────────────► verdict + supporting quote per claim
   │        │
   │        └─ deterministic checks: citation_exists · number_grounded
   │                                lexical_support · quote_verified
   │
   ├─ Repair round (max 2) ──────► failed claims rewritten or dropped
   │
   └─ Supervisor policy ─────────► release answer | withhold answer | degrade
```

Full design notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Package code lives in `api/crosscheck/` so the Vercel function bundle includes it.

## Failure handling

| Failure | What the system does |
| --- | --- |
| Provider 429 / 5xx / network | retry with exponential backoff, then switch to a fallback model |
| Model returns malformed JSON | one schema-repair turn, then the step fails loudly |
| A source times out or errors | retried, then recorded as degraded retrieval; the run continues with what it has |
| Two hard provider failures | run degrades: returns retrieved evidence and an explicit "no answer produced" |
| Claims fail the audit | one repair round, then the release policy decides |
| Not enough verified claims | **abstains** and shows the verified fragments and the failed claims |
| Run exceeds its deadline | stops and degrades rather than emitting an unverified answer |

The UI has fault-injection switches (provider 503, source timeout, malformed JSON) so
each of these paths can be demonstrated live.

## Evaluation

`eval/questions.json` holds 16 questions: 12 answerable with an expected fact, and 4
that the sources cannot answer. `python3 eval/run_eval.py` runs them through the real
pipeline and writes `eval/results.json`, which the app serves at `/api/eval`.

Committed results (see `eval/results.json` for the full table):

Committed results (`eval/results.json`, run in four paced batches against the deployed
pipeline on 28 December 2026):

| Metric | Result |
| --- | --- |
| Answerable questions answered with the expected fact | 8 / 12 |
| Unanswerable questions correctly withheld | 4 / 4 |
| Claims released that had failed the audit | 0 |
| Mean run time | 8.4 s |
| Model calls across 16 runs | 43 |

The four misses are all **false abstentions**, not wrong answers: the audit refused
answers it could not tie to the retrieved text (a different carbon-14 value than the
passage stated, a drug-guideline question whose passages did not carry the
recommendation, a tuberculosis incidence figure that needed a year the passage did not
pin down). That is the trade this system makes on purpose: it would rather withhold
than assert something the sources do not support. `eval/results.json` has every row
with the system's own note on why it decided what it decided.

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate      # optional
cp .env.example .env                                # add your key
python3 dev.py                                      # http://127.0.0.1:8000
```

No third-party Python packages: the app, the agents and the HTTP layer are standard
library only. That is deliberate — it keeps the deployment surface small and the
behaviour readable.

```bash
python3 eval/run_eval.py --limit 4                  # smoke-test the pipeline
python3 scripts/try.py "your question"              # one run, verbose
python3 scripts/try.py "your question" --chaos llm_500,bad_json
```

## Deploy

The app is one Vercel Python function (`api/index.py`) plus static files in `public/`.
Set `GROQ_API_KEY` in the project's environment and deploy; `vercel.json` maps
`/api/*` to the function and allows a 60-second function budget.

## What it does not do

* It does not answer from model memory. If retrieval returns nothing, it abstains.
* It does not verify facts outside the passages it retrieved: a claim can be
  "supported" by a passage that is itself wrong. The audit checks consistency with
  sources, not truth in the world.
* It does not handle multi-hop questions well: each claim is checked against the
  passages it cites, not against a chain of inference.
* It is tuned for short factual questions, not long-form synthesis.

## Credits and provenance

* Retrieval: the public [Wikipedia API](https://www.mediawiki.org/wiki/API:Main_page)
  and [Europe PMC](https://europepmc.org/RestfulWebService) REST API. No key required.
* Model: an OpenAI-compatible chat-completions endpoint (default
  `openai/gpt-oss-120b` on Groq, fallback `qwen/qwen3.8-27b`). The provider is a
  config value; nothing else in the code is provider-specific.
* The "answer, then audit the answer, then withhold it if the audit fails" pattern
  comes from the author's earlier project **Crosscheck** (December 2026), a two-agent
  research app. This repository is a new, from-scratch build during the Zyrelyx
  submission window: new orchestration, new retrieval layer, new deterministic checks,
  new audit-repair loop, new UI, and a different failure model. No code was carried
  over.
* Written during the December 2026 submission window with heavy AI assistance.

MIT licensed.
