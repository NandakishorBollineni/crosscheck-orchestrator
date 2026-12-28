"""Crosscheck: a research system where no claim ships without a source.

Package layout:
  llm           provider client: retries, fallback model, JSON repair
  tools         Wikipedia and Europe PMC retrieval with cache and backoff
  agents        planner, answerer, auditor (prompts + output contracts)
  checks        deterministic verification that cannot be talked into agreeing
  orchestrator  the supervisor: audit loop, release policy, degraded mode
  trace         per-run event log rendered by the UI
"""

from .orchestrator import Orchestrator
from .tools import Retriever
from .llm import LLMClient, client_from_env

__all__ = ["Orchestrator", "Retriever", "LLMClient", "client_from_env"]
