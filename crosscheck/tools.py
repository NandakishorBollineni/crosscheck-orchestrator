"""Retrieval tools.

Two real, public, key-free sources (Wikipedia and Europe PMC) wrapped in one
runner that owns the operational behaviour the agents should not care about:
per-call timeout, retry with backoff, a small in-process cache, a minimum
interval between calls to the same host, and passage chunking with stable IDs
so every claim downstream can point at an exact passage.

Every call is recorded on the trace: source, query, latency, attempt, result
count, and whether it came from cache.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.parse
import urllib.request

USER_AGENT = "crosscheck-orchestrator/1.0 (hackathon demo; contact: kishorboll2004@gmail.com)"
WIKI_API = "https://en.wikipedia.org/w/api.php"
EPMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"


class ToolError(Exception):
    pass


class Passage(dict):
    """A retrieved chunk: id, source, title, url, text."""


class Retriever:
    def __init__(self, timeout: float = 6.0, max_retries: int = 2,
                 cache: dict | None = None, chaos=None):
        self.timeout = timeout
        self.max_retries = max_retries
        self.cache = cache if cache is not None else {}
        self.chaos = chaos or set()
        self._last_call = {}

    # ------------------------------------------------------------------ public
    def search(self, query: str, kind: str = "general", limit: int = 3,
               trace=None) -> list[Passage]:
        """Search one source and return up to `limit` passages."""
        sources = ["wikipedia", "europepmc"] if kind == "clinical" else ["wikipedia"]
        out: list[Passage] = []
        for source in sources:
            try:
                out.extend(self._search_one(source, query, limit, trace))
            except ToolError as exc:
                if trace is not None:
                    trace.add(step="retrieve", agent=f"tool:{source}", kind="tool",
                              status="fail", detail=f"{query!r}: {exc}")
        return out

    # ----------------------------------------------------------------- private
    def _search_one(self, source: str, query: str, limit: int, trace) -> list[Passage]:
        key = f"{source}::{query}::{limit}"
        if key in self.cache:
            if trace is not None:
                trace.add(step="retrieve", agent=f"tool:{source}", kind="tool",
                          status="cache", detail=f"{query!r} (cache hit)")
            return self.cache[key]

        started = time.time()
        delay = 0.5
        last_error = "unknown"
        for attempt in range(self.max_retries + 1):
            try:
                self._rate_limit(source)
                if "source_timeout" in self.chaos and attempt == 0:
                    raise ToolError("read timeout (injected)")
                passages = (self._wikipedia(query, limit) if source == "wikipedia"
                            else self._europepmc(query, limit))
                self.cache[key] = passages
                if trace is not None:
                    trace.add(step="retrieve", agent=f"tool:{source}", kind="tool",
                              status="ok" if passages else "empty",
                              ms=int((time.time() - started) * 1000),
                              detail=f"{query!r} -> {len(passages)} passages"
                                     f" (attempt {attempt + 1})")
                return passages
            except Exception as exc:  # noqa: BLE001 - tool boundary
                last_error = str(exc)
                if trace is not None:
                    trace.add(step="retrieve", agent=f"tool:{source}", kind="retry",
                              status="warn",
                              ms=int((time.time() - started) * 1000),
                              detail=f"{query!r} attempt {attempt + 1}: {last_error[:120]}")
                if attempt == self.max_retries:
                    break
                time.sleep(delay)
                delay *= 2
        raise ToolError(last_error)

    def _rate_limit(self, source: str) -> None:
        now = time.time()
        wait = 0.25 - (now - self._last_call.get(source, 0))
        if wait > 0:
            time.sleep(wait)
        self._last_call[source] = time.time()

    def _get_json(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _wikipedia(self, query: str, limit: int) -> list[Passage]:
        params = {
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": query, "gsrlimit": str(limit), "prop": "extracts",
            "explaintext": "1", "exsentences": "6", "exlimit": "max",
            "redirects": "1",
        }
        url = WIKI_API + "?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        pages = (data.get("query") or {}).get("pages") or {}
        out = []
        for page in sorted(pages.values(), key=lambda p: p.get("index", 99)):
            text = (page.get("extract") or "").strip()
            if not text:
                continue
            title = page.get("title", "Untitled")
            out.append(Passage(
                id=_passage_id("wiki", title, text),
                source="wikipedia",
                title=title,
                url="https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
                text=_clean(text)[:1400],
            ))
        return out

    def _europepmc(self, query: str, limit: int) -> list[Passage]:
        params = {"query": query, "format": "json", "pageSize": str(limit),
                  "resultType": "core"}
        data = self._get_json(EPMC_API + "?" + urllib.parse.urlencode(params))
        out = []
        for item in (data.get("resultList") or {}).get("result", [])[:limit]:
            abstract = (item.get("abstractText") or "").strip()
            if not abstract:
                continue
            title = item.get("title") or "Untitled"
            doi = item.get("doi")
            pmid = item.get("pmid")
            url = (f"https://doi.org/{doi}" if doi else
                   (f"https://europepmc.org/article/MED/{pmid}" if pmid else
                    "https://europepmc.org/"))
            out.append(Passage(
                id=_passage_id("epmc", title, abstract),
                source="europepmc",
                title=_clean(title),
                url=url,
                text=_clean(abstract)[:1400],
            ))
        return out


def _passage_id(prefix: str, title: str, text: str) -> str:
    digest = hashlib.sha1((title + "|" + text).encode("utf-8")).hexdigest()[:6]
    return f"{prefix}-{digest}"


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()
