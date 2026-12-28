"""Evaluation harness.

Runs every question in eval/questions.json through the real pipeline (real
retrieval, real model calls) and writes eval/results.json, which the app serves
at /api/eval and the README quotes.

Scoring is deliberately simple and harsh:
  * an answerable question passes only if the run released an answer AND the
    expected fact appears in the released answer or in a verified claim
  * an unanswerable question passes only if the run abstained
  * `unsupported_released` counts claims that failed the audit but still ended
    up inside a released answer. It should stay at zero.

    python3 eval/run_eval.py            # full run, writes results.json
    python3 eval/run_eval.py --limit 4  # quick smoke run
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "api"))

from crosscheck import Orchestrator, Retriever, client_from_env  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--skip", type=int, default=0)
    parser.add_argument("--pace", type=float, default=0.0,
                        help="seconds to wait between questions (provider rate limits)")
    parser.add_argument("--out", default=os.path.join(ROOT, "eval", "results.json"))
    args = parser.parse_args()

    with open(os.path.join(ROOT, "eval", "questions.json"), encoding="utf-8") as handle:
        questions = json.load(handle)
    if args.skip:
        questions = questions[args.skip:]
    if args.limit:
        questions = questions[: args.limit]

    cache: dict = {}
    rows = []
    for index, item in enumerate(questions):
        if index and args.pace:
            time.sleep(args.pace)
        client = client_from_env()
        orchestrator = Orchestrator(client, Retriever(cache=cache))
        result = orchestrator.run(item["question"])
        released_text = (result["answer"] + " " + " ".join(
            c["text"] for c in result["claims"] if c["verdict"] == "supported")).lower()

        if item["expect"] == "abstain":
            correct = result["status"] == "abstained"
            note = "abstained as expected" if correct else f"released an answer ({result['status']})"
        else:
            hit = [k for k in item.get("must_include", []) if k.lower() in released_text]
            correct = result["status"] == "answered" and bool(hit)
            if result["status"] != "answered":
                note = f"{result['status']} instead of answered"
            elif not hit:
                note = "answered without the expected fact"
            else:
                note = f"matched {hit[0]!r}"

        unsupported_released = 0
        if result["status"] == "answered":
            unsupported_released = sum(1 for c in result["claims"]
                                       if c["verdict"] != "supported")

        rows.append({
            "id": item["id"],
            "question": item["question"],
            "expect": item["expect"],
            "status": result["status"],
            "coverage": result["coverage"],
            "claims": len(result["claims"]),
            "unsupported_released": unsupported_released,
            "correct": correct,
            "note": note,
            "elapsed_ms": result["stats"]["elapsed_ms"],
            "llm_calls": result["stats"]["llm_calls"],
        })
        print(f"{item['id']:<4} {result['status']:<10} cov={result['coverage']:.2f} "
              f"{'PASS' if correct else 'FAIL'}  {item['question'][:60]}  ({note})")

    answerable = [r for r in rows if r["expect"] == "answer"]
    unanswerable = [r for r in rows if r["expect"] == "abstain"]
    summary = {
        "answerable": len(answerable),
        "answered_correct": sum(1 for r in answerable if r["correct"]),
        "unanswerable": len(unanswerable),
        "abstained_unanswerable": sum(1 for r in unanswerable if r["correct"]),
        "unsupported_released": sum(r["unsupported_released"] for r in rows),
        "mean_elapsed_ms": int(sum(r["elapsed_ms"] for r in rows) / max(len(rows), 1)),
        "total_llm_calls": sum(r["llm_calls"] for r in rows),
    }
    payload = {
        "ran_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "model": os.environ.get("LLM_MODEL", "openai/gpt-oss-120b"),
        "summary": summary,
        "rows": rows,
    }
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)

    print("\nsummary:", json.dumps(summary))
    print("written:", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
