"""Quick manual runs against the live pipeline. Usage:
    python3 scripts/try.py "question" [--chaos llm_500,bad_json]
"""

import sys

sys.path.insert(0, "/workspace/crosscheck/api")

from crosscheck import Orchestrator, Retriever, client_from_env  # noqa: E402


def show(question, chaos=None, options=None):
    client = client_from_env(chaos=chaos)
    result = Orchestrator(client, Retriever(chaos=chaos), options=options).run(question)
    print("=" * 100)
    print("Q:", question, "| chaos:", chaos)
    print("status:", result["status"], "coverage:", result["coverage"],
          "rounds:", result["rounds"], "ms:", result["stats"]["elapsed_ms"],
          "llm_calls:", result["stats"]["llm_calls"])
    print("answer:", result["answer"][:500])
    if result.get("caveat"):
        print("caveat:", result["caveat"])
    for claim in result["claims"]:
        print(f"  [{claim['verdict']}] {claim['text'][:130]}")
        for check in claim["checks"]:
            if not check["pass"]:
                print("     FAIL", check["name"], "-", check["detail"][:140])
    for event in result["trace"]:
        if event["kind"] in ("retry", "fallback", "repair", "decision") or \
                event["status"] in ("warn", "fail", "degraded", "abstained"):
            print("   trace:", event["step"], event["agent"], event["status"],
                  str(event["detail"])[:120])
    return result


if __name__ == "__main__":
    chaos = None
    if "--chaos" in sys.argv:
        chaos = sys.argv[sys.argv.index("--chaos") + 1].split(",")
    questions = [a for a in sys.argv[1:] if not a.startswith("--") and a != str(chaos)]
    if not questions:
        questions = [
            "What share of adults worldwide have hypertension, and how many people does that represent?",
            "What did the Zyrelyx judges say about entry 4471 in the January 2027 review?",
        ]
    for question in questions:
        show(question, chaos=chaos)
