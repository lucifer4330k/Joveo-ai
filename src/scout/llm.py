"""Model factory with retry and fallback.

Every structured LLM call goes through `structured()`:
  primary model (native JSON-schema output) -> retry once ->
  primary model (tool-calling structured output) -> fallback model -> raise.
The caller learns which model answered, and run notes record it.

When no provider key is set, `structured()` runs the offline heuristic passed
by the node instead, so the graph still runs end to end (clearly labelled).
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Callable, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

from .config import FALLBACK_MODEL, PRIMARY_MODEL, llm_is_live

log = logging.getLogger("scout.llm")
T = TypeVar("T", bound=BaseModel)
OFFLINE = "offline-heuristic"
_PROMPTS = Path(__file__).with_name("prompts")


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    return (_PROMPTS / f"{name}.md").read_text(encoding="utf-8")


@lru_cache(maxsize=4)
def chat_model(model_id: str) -> BaseChatModel:
    # No temperature: current Claude models reject non-default sampling params.
    return init_chat_model(model_id, max_tokens=16000, timeout=90, max_retries=2)


def _attempts(schema: type[T]):
    for model_id in (PRIMARY_MODEL, FALLBACK_MODEL):
        yield model_id, "json_schema"
        yield model_id, "function_calling"


def structured(schema: type[T], system: str, user: str, offline: Callable[[], T]) -> tuple[T, str]:
    """Run one structured call. Returns (validated model, model id that answered)."""
    if not llm_is_live():
        return offline(), OFFLINE
    messages = [SystemMessage(system), HumanMessage(user)]
    last_exc: Exception | None = None
    for model_id, method in _attempts(schema):
        try:
            runnable = chat_model(model_id).with_structured_output(schema, method=method)
            result = runnable.invoke(messages)
            if result is None:
                raise ValueError("model returned no structured output")
            if not isinstance(result, schema):
                result = schema.model_validate(result)
            return result, model_id
        except Exception as exc:  # malformed JSON, validation error, provider error
            last_exc = exc
            log.warning("structured call %s via %s/%s failed: %s", schema.__name__, model_id, method, exc)
    raise RuntimeError(f"All models failed for {schema.__name__}: {last_exc}") from last_exc


def tool_model(tools: list) -> tuple[BaseChatModel, str]:
    """Model bound to tools for the gather loop (scripted offline model if no key)."""
    if not llm_is_live():
        from .offline import ScriptedToolCaller
        return ScriptedToolCaller(), OFFLINE
    primary = chat_model(PRIMARY_MODEL).bind_tools(tools)
    fallback = chat_model(FALLBACK_MODEL).bind_tools(tools)
    return primary.with_fallbacks([fallback]), PRIMARY_MODEL
