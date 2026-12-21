"""[owner] plain — LLM call (active review + rewrite). Never raises; never writes session.

One call does both jobs (review + rewrite); a body that leaks a forbidden identifier triggers
exactly one corrective retry. Length is NOT enforced — 字数不是硬规则，长度跟着内容走;
only identifier leaks are corrected. Two calls would double latency for a manual command, and
the retry only fires when the first body actually leaks.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from owner.explainers import llm as llm_mod
from owner.explainers.config import load_kind_config
from owner.explainers.plain import prompt as prompt_mod

logger = logging.getLogger("hermes.owner.explainers.plain")

# The auxiliary model is a reasoning model: it spends completion tokens on reasoning_content before
# any content appears, and that reasoning is long and stochastic — the same 37k-char evidence produced
# 13.3k and 22.0k chars of reasoning on two consecutive runs. A budget tight enough to act as a
# "limit" therefore starves the body, and an empty content makes _invoke_llm return None, so the
# notice does not come out short — it does not come out at all. So this is a ceiling, not a limit:
# reasoning is never rationed. Length is controlled where it belongs, in the prompt (per-bullet and
# total caps, forbidden identifiers) plus the max_output_chars backstop.
_MAX_TOKENS = 32000

# Same reasoning: a long audit must not be cut off mid-thought. Measured 19.9s and 29.5s on the two
# largest real turns, and a reasoning run of 22k chars takes longer still — the shared explainer
# default of 30s would already have killed the second one. 3 min is headroom, not a target; a normal
# call still returns in seconds. This floor is plain-only on purpose: recap / progress / english are
# automatic paths, where a 3-minute hang would stall a background thread.
_MIN_TIMEOUT_MS = 180000


def _with_timeout_floor(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return *cfg* with a timeout that survives a long reasoning run (never lowers an explicit one)."""
    out = dict(cfg)
    try:
        current = int(out.get("timeout_ms") or out.get("explainer_timeout_ms") or 0)
    except (TypeError, ValueError):
        current = 0
    if current < _MIN_TIMEOUT_MS:
        out["timeout_ms"] = _MIN_TIMEOUT_MS
    return out


def _max_tokens_for(cfg: dict[str, Any]) -> int:
    """Ceiling override via kind config ``max_tokens``; defaults to the reasoning-safe 32000.

    A lower configured ceiling is taken as-is — switching the auxiliary model to one with a
    smaller max-output limit then works without a code change (an oversized ceiling would make
    the API reject the call outright and the notice would always fail).
    """
    try:
        value = int(cfg.get("max_tokens") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else _MAX_TOKENS


_BODY_RE = re.compile(r"正文：\s*\n(.*?)(?:\n\s*自审：|\Z)", re.DOTALL)
_VERDICT_RE = re.compile(r"判断：\s*(需要翻译|不需要翻译)")

# Forbidden in the body: the whole point is that the reader keeps the original for the details.
# File paths / file:line are ALLOWED (2026-12-08 用户决定) — they help locate things and are not
# architecture noise. Requires BOTH a hex letter (a-f) and a digit: commit hashes virtually always
# mix digits and letters, while all-hex English words ("defaced") do not — this keeps ordinary
# words out of the forbidden set.
_HASH_RE = re.compile(r"\b(?=[0-9a-f]{7,40}\b)(?=[0-9a-f]*\d)[0-9a-f]*[a-f][0-9a-f]*\b")
_LONG_CODE_RE = re.compile(r"`[^`\n]{12,}`")
# A backticked span that looks like a path (contains "/") is allowed content, not a leak.
_PATHISH_RE = re.compile(r"/")


def forbidden_hits(body: str) -> list[str]:
    """Concrete forbidden fragments in *body* (commit hashes, long non-path code spans)."""
    text = body or ""
    hits: list[str] = []
    hits.extend(_HASH_RE.findall(text))
    hits.extend(
        m.strip("`") for m in _LONG_CODE_RE.findall(text) if not _PATHISH_RE.search(m)
    )
    # De-duplicate, keep order.
    seen: set[str] = set()
    out: list[str] = []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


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

    Retries once when the body exceeds the level cap or leaks a forbidden identifier. A retry that
    still misses is returned as-is (fail-open) — the notice is more useful imperfect than missing,
    and ``max_output_chars`` is the hard backstop.
    """
    try:
        merged = cfg if isinstance(cfg, dict) else load_kind_config("plain")
        merged = _with_timeout_floor(merged if isinstance(merged, dict) else {})
        lv = level if level in prompt_mod.LEVELS else prompt_mod.DEFAULT_LEVEL
        messages = prompt_mod.build_messages(question, evidence, final, level=lv)
        out_cap = int(merged.get("max_output_chars") or 1500)

        text = llm_mod.call_explainer_llm(
            "plain",
            messages,
            cfg=merged,
            max_tokens=_max_tokens_for(merged),
            max_output_chars=out_cap,
            route_info=route_info,
        )
        if not text:
            logger.warning(
                "plain explainer returned no text (level=%s evidence=%s) — "
                "the call failed or produced no content",
                lv,
                len(evidence or ""),
            )
            return None
        # 「不需要翻译」has no body to measure.
        if not needs_rewrite(text):
            return text

        # Length is a soft guide only (字数不是硬规则); identifier leaks are the one
        # thing corrected mechanically.
        actual = len(body_text(text))
        hits = forbidden_hits(body_text(text))
        if not hits:
            return text

        logger.info(
            "plain body leaks identifiers level=%s actual=%s forbidden=%s",
            lv,
            actual,
            hits[:6],
        )
        if isinstance(route_info, dict):
            route_info["plain_retry"] = {"actual": actual, "forbidden": hits[:6]}
        # Same generous ceiling as the first call: the retry re-sends the same evidence and reasons
        # over it again.
        retry = llm_mod.call_explainer_llm(
            "plain",
            prompt_mod.retry_messages(messages, hits=hits),
            cfg=merged,
            max_tokens=_max_tokens_for(merged),
            max_output_chars=out_cap,
            route_info=route_info,
        )
        if not retry:
            return text
        retry_body = body_text(retry)
        retry_hits = forbidden_hits(retry_body)
        # Keep the retry only when it actually removes leaks; a rewrite that still leaks the same
        # or more identifiers is churn, not improvement.
        if len(retry_hits) < len(hits):
            return retry
        logger.info(
            "plain retry did not reduce leaks (forbidden %s->%s); keep first",
            len(hits),
            len(retry_hits),
        )
        return text
    except Exception as exc:
        # Manual command: a swallowed failure is invisible to the user (they only see
        # 「生成失败」), so log at warning with the stack, not debug.
        logger.warning("plain explain failed: %s", exc, exc_info=True)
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
        # Floor the timeout here too: the outer wait_for must outlive the reasoning of BOTH calls
        # (first call + one corrective retry), otherwise it cuts the thread off mid-audit.
        merged = _with_timeout_floor(merged if isinstance(merged, dict) else {})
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
