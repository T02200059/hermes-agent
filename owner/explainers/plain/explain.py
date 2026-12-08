"""[owner] plain — LLM call (active review + rewrite). Never raises; never writes session.

One call does both jobs (review + rewrite); an over-length body triggers exactly
one corrective retry. Two calls would double latency for a manual command, and
the retry only fires when the length cap is actually missed.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from owner.explainers import llm as llm_mod
from owner.explainers.config import load_kind_config
from owner.explainers.plain import prompt as prompt_mod

logger = logging.getLogger("hermes.owner.explainers.plain")

_MAX_TOKENS = 1800
# The corrective retry gets a tighter budget — a smaller ceiling is itself a hint.
_RETRY_MAX_TOKENS = 1400

_BODY_RE = re.compile(r"正文：\s*\n(.*?)(?:\n\s*自审：|\Z)", re.DOTALL)
_VERDICT_RE = re.compile(r"判断：\s*(需要翻译|不需要翻译)")


def body_text(output: str) -> str:
    m = _BODY_RE.search(output or "")
    return m.group(1).strip() if m else ""


def verdict_of(output: str) -> str:
    """``需要翻译`` / ``不需要翻译`` / ``""`` (unparsed)."""
    m = _VERDICT_RE.search(output or "")
    return m.group(1) if m else ""


def needs_rewrite(output: str) -> bool:
    return verdict_of(output) == "需要翻译"


def explain(
    question: str,
    evidence: str,
    final: str,
    *,
    level: str = prompt_mod.DEFAULT_LEVEL,
    cfg: Optional[dict[str, Any]] = None,
    route_info: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Run review + rewrite. Returns the model's sectioned output, or None.

    Retries once when the body exceeds the level cap. A retry that still
    exceeds is returned as-is (fail-open) — the notice is more useful long than
    missing, and ``max_output_chars`` is the hard backstop.
    """
    try:
        merged = cfg if isinstance(cfg, dict) else load_kind_config("plain")
        lv = level if level in prompt_mod.LEVELS else prompt_mod.DEFAULT_LEVEL
        cap = prompt_mod.cap_for(lv)
        messages = prompt_mod.build_messages(question, evidence, final, level=lv)
        out_cap = int(merged.get("max_output_chars") or 1500)

        text = llm_mod.call_explainer_llm(
            "plain",
            messages,
            cfg=merged,
            max_tokens=_MAX_TOKENS,
            max_output_chars=out_cap,
            route_info=route_info,
        )
        if not text:
            return None
        # 「不需要翻译」has no body to measure.
        if not needs_rewrite(text):
            return text

        actual = len(body_text(text))
        if actual <= cap:
            return text

        logger.info(
            "plain body over cap level=%s actual=%s cap=%s; corrective retry", lv, actual, cap
        )
        if isinstance(route_info, dict):
            route_info["plain_retry"] = {"actual": actual, "cap": cap}
        retry = llm_mod.call_explainer_llm(
            "plain",
            prompt_mod.retry_messages(messages, actual, cap),
            cfg=merged,
            max_tokens=_RETRY_MAX_TOKENS,
            max_output_chars=out_cap,
            route_info=route_info,
        )
        if not retry:
            return text
        retry_len = len(body_text(retry))
        if retry_len < actual:
            return retry
        logger.info(
            "plain retry did not shorten (retry=%s actual=%s); keep first", retry_len, actual
        )
        return text
    except Exception as exc:
        logger.debug("plain explain failed: %s", exc)
        return None


async def explain_async(
    question: str,
    evidence: str,
    final: str,
    *,
    level: str = prompt_mod.DEFAULT_LEVEL,
    cfg: Optional[dict[str, Any]] = None,
    route_info: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    try:
        merged = cfg if isinstance(cfg, dict) else load_kind_config("plain")
        timeout_s = llm_mod.resolve_explainer_call("plain", merged)["timeout_s"]

        import asyncio

        def _call() -> Optional[str]:
            return explain(
                question,
                evidence,
                final,
                level=level,
                cfg=merged,
                route_info=route_info,
            )

        return await asyncio.wait_for(asyncio.to_thread(_call), timeout=timeout_s * 2)
    except Exception as exc:
        logger.debug("plain explain_async failed: %s", exc)
        return None
