"""Run trace.

Every agent call, tool call, retry and policy decision appends one event here.
The UI renders it as a waterfall; the JSON export is what a judge (or a
debugger) reads to see exactly what happened in a run.
"""

from __future__ import annotations

import time


class Trace:
    def __init__(self):
        self.started = time.time()
        self.events: list[dict] = []

    def add(self, step: str, agent: str, kind: str, status: str = "ok",
            detail: str = "", ms: int | None = None, tokens: int | None = None) -> None:
        self.events.append({
            "i": len(self.events),
            "at_ms": int((time.time() - self.started) * 1000),
            "step": step,
            "agent": agent,
            "kind": kind,
            "status": status,
            "detail": detail,
            "ms": ms,
            "tokens": tokens,
        })

    def mark(self, step: str, status: str, detail: str = "") -> None:
        self.add(step=step, agent="supervisor", kind="decision",
                 status=status, detail=detail)

    def to_list(self) -> list[dict]:
        return list(self.events)

    @property
    def elapsed_ms(self) -> int:
        return int((time.time() - self.started) * 1000)
