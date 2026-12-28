"""LLM client.

One job: turn a prompt plus a JSON contract into parsed JSON, and make every
failure mode explicit instead of silent.

The client speaks the OpenAI chat-completions shape so the provider is a
config value, not a rewrite. It owns:

  * timeouts on every call
  * retry with exponential backoff on 429 / 5xx / network errors
  * a fallback model when the primary keeps failing
  * JSON validation with one repair turn
  * token accounting, so a run's cost is visible in the trace
  * deterministic fault injection for the demo (chaos flags)

If the provider is unusable after retries and fallback, the client raises
LLMUnavailable and the supervisor degrades the run instead of inventing an
answer.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"


class LLMError(Exception):
    """A model call failed after retries."""


class LLMUnavailable(LLMError):
    """Provider down or rate limiting: the run must degrade."""


class LLMClient:
    def __init__(self, api_key: str, model: str, base_url: str = DEFAULT_BASE_URL,
                 fallback_model: str | None = None, timeout: float = 25.0,
                 max_retries: int = 2, chaos=None):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.fallback_model = fallback_model
        self.timeout = timeout
        self.max_retries = max_retries
        self.chaos = set(chaos or [])
        self.calls = 0
        self.prompt_tokens = 0
        self.output_tokens = 0
        self._injected_errors = 0

    # ------------------------------------------------------------------ public
    def complete_json(self, system: str, prompt: str, schema_hint: str,
                      trace=None, step: str = "llm") -> dict:
        """Return parsed JSON, or raise LLMError. `schema_hint` is shown to the model."""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt + "\n\nReturn one JSON object only, "
                                                   "matching this shape:\n" + schema_hint},
        ]
        text = self._with_retries(messages, trace=trace, step=step)
        parsed = _try_parse(text)
        if parsed is not None:
            return parsed

        # One repair turn: hand the model its own broken output back.
        if trace is not None:
            trace.add(step=step, agent="schema-guard", kind="repair", status="warn",
                      detail="reply was not valid JSON; one repair turn")
        repair = messages + [
            {"role": "assistant", "content": text[:3000]},
            {"role": "user", "content": "That was not valid JSON. Reply again with only "
                                        "the JSON object, no prose and no code fences."},
        ]
        text2 = self._with_retries(repair, trace=trace, step=step + ":repair")
        parsed2 = _try_parse(text2)
        if parsed2 is None:
            raise LLMError("invalid JSON after repair turn")
        return parsed2

    # ----------------------------------------------------------------- private
    def _with_retries(self, messages, trace=None, step: str = "llm") -> str:
        delay = 0.6
        errors: list[str] = []
        models = [self.model] + ([self.fallback_model] if self.fallback_model else [])
        for model in models:
            for attempt in range(self.max_retries + 1):
                started = time.time()
                try:
                    if "llm_500" in self.chaos and self._injected_errors < 2:
                        self._injected_errors += 1
                        raise LLMError("injected provider error (503)")
                    if "bad_json" in self.chaos and self._injected_errors == 0:
                        self._injected_errors = 1
                        if trace is not None:
                            trace.add(step=step, agent="model", kind="llm", status="ok",
                                      ms=int((time.time() - started) * 1000),
                                      detail="injected malformed reply (chaos)")
                        return '{"claims": [ {"id": "c1", "text": "truncated'
                    content, usage = self._post(model, messages)
                    self.calls += 1
                    self.prompt_tokens += usage.get("prompt_tokens", 0)
                    self.output_tokens += usage.get("completion_tokens", 0)
                    if trace is not None:
                        trace.add(step=step, agent="model", kind="llm", status="ok",
                                  ms=int((time.time() - started) * 1000),
                                  detail=f"model call, attempt {attempt + 1}",
                                  tokens=usage.get("total_tokens"))
                    return content
                except LLMError as exc:
                    errors.append(f"{model}: {exc}")
                    if "requests per day" in str(exc) or "tokens per day" in str(exc):
                        if trace is not None:
                            trace.add(step=step, agent="model", kind="fallback", status="warn",
                                      detail="daily quota exhausted; failing over")
                        break
                    if trace is not None:
                        trace.add(step=step, agent="model", kind="retry", status="warn",
                                  ms=int((time.time() - started) * 1000),
                                  detail=f"attempt {attempt + 1} failed: {str(exc)[:140]}")
                    if attempt == self.max_retries:
                        break
                    time.sleep(delay)
                    delay *= 2
            if len(models) > 1 and model != models[-1] and trace is not None:
                trace.add(step=step, agent="model", kind="fallback", status="warn",
                          detail="switching to the fallback model")
        if len(errors) >= 2:
            raise LLMUnavailable(errors[-1])
        raise LLMError(errors[-1] if errors else "unknown error")

    def _post(self, model: str, messages):
        url = f"{self.base_url}/chat/completions"
        body = {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": 1600,
            "response_format": {"type": "json_object"},
        }
        if "gpt-oss" in model:
            body["reasoning_effort"] = "low"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": "crosscheck-orchestrator/1.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            retry_after = exc.headers.get("retry-after") if exc.headers else None
            if exc.code == 429 and retry_after:
                try:
                    time.sleep(min(float(retry_after), 10.0))
                except (TypeError, ValueError):
                    pass
            raise LLMError(f"HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"network: {exc}") from exc
        choices = payload.get("choices") or []
        if not choices:
            raise LLMError("no choices in response")
        content = (choices[0].get("message") or {}).get("content") or ""
        if not content.strip():
            raise LLMError(f"empty completion (finish_reason="
                           f"{choices[0].get('finish_reason')})")
        return content, payload.get("usage", {})


def _try_parse(text: str):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            value = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def client_from_env(chaos=None) -> LLMClient:
    key = os.environ.get("GROQ_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise LLMError("GROQ_API_KEY is not set")
    return LLMClient(
        api_key=key,
        model=os.environ.get("LLM_MODEL", "qwen/qwen3.8-27b"),
        base_url=os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL),
        fallback_model=os.environ.get("LLM_FALLBACK_MODEL", "openai/gpt-oss-120b"),
        chaos=chaos,
    )
