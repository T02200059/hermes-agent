"""[owner] plain — /plain slash command (plugin-registered).

Reviews the latest turn's evidence chain and rewrites the final reply in plain
language. Delivered as a notice card (Feishu auto_card notice rule); the
original reply is never touched and nothing enters the agent model transcript.

Usage::

    /plain              # engineer level (default)
    /plain oneliner     # one-line conclusion
    /plain engineer     # conclusion + decisions + trade-offs
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from owner.explainers.common import DEFAULT_MAX_INPUT_CHARS, normalize_platform
from owner.explainers.config import load_kind_config, resolve_enabled
from owner.explainers.plain import prompt as prompt_mod
from owner.explainers.plain.context import load_turn_context
from owner.explainers.plain.explain import explain, verdict_of

logger = logging.getLogger("hermes.owner.explainers.plain")

_EMPTY = "🗣️ 系统提示：当前会话还没有可解读的回复。"
_DISABLED = "🗣️ 系统提示：plain 未启用（见 overlay.yaml explainers.plain）。"
_NO_SESSION = "🗣️ 系统提示：找不到当前会话，无法生成人话版。"
_FAILED = "🗣️ 系统提示：人话版生成失败，请稍后再试。"
_NO_REPLY = "🗣️ 系统提示：本轮没有可解读的最终回复。"

_LEVEL_HINT = (
    "🗣️ 系统提示：档位只支持 oneliner / engineer，例如 `/plain oneliner`。"
)


async def handle_plain_command(
    raw_args: str = "",
    *,
    source: Any = None,
    session_id: str = "",
    session_key: str = "",
    platform: str = "",
    event: Any = None,
    **_kwargs: Any,
) -> Optional[str]:
    """Handle /plain → notice-prefixed review + plain-language rewrite."""
    if source is None and event is not None:
        source = getattr(event, "source", None)

    plat = normalize_platform(platform) or normalize_platform(
        getattr(source, "platform", "") if source is not None else ""
    )
    chat_id = ""
    if source is not None:
        chat_id = str(getattr(source, "chat_id", "") or "")

    if not resolve_enabled("plain", plat, chat_id or None):
        return _DISABLED

    raw_level = str(raw_args or "").strip()
    level = prompt_mod.normalize_level(raw_level)
    if raw_level and level == prompt_mod.DEFAULT_LEVEL and raw_level.lower() not in {
        "engineer",
        "-engineer",
        "default",
        "-default",
    }:
        # Unknown arg that fell back to the default — say so instead of silently
        # ignoring it (engineer / default / empty are all legitimate).
        return _LEVEL_HINT

    sid = str(session_id or "").strip()
    if not sid and source is not None:
        try:
            from gateway.session_context import get_session_env

            sid = get_session_env("HERMES_SESSION_ID", "") or sid
        except Exception:
            pass
    if not sid:
        return _NO_SESSION

    cfg = load_kind_config("plain")
    budget = int(cfg.get("max_input_chars") or DEFAULT_MAX_INPUT_CHARS)

    try:
        ctx = await asyncio.to_thread(load_turn_context, sid, max_input_chars=budget)
    except Exception as exc:
        logger.warning("/plain load turn context failed: %s", exc)
        return _FAILED
    if ctx is None:
        return _NO_REPLY

    route_info: dict = {}
    try:
        text = await asyncio.to_thread(
            explain,
            ctx["question"],
            ctx["evidence"],
            ctx["final"],
            level=level,
            cfg=cfg,
            route_info=route_info,
        )
    except Exception as exc:
        logger.warning("/plain explain failed: %s", exc)
        return _FAILED

    body = prompt_mod.format_delivery(text or "", level=level)
    if not body:
        return _FAILED

    try:
        from owner.explainers.persist import persist_notice

        extra_meta = {
            "level": level,
            "verdict": verdict_of(text or ""),
            "tool_results": ctx.get("tool_results", 0),
            "turn_messages": ctx.get("turn_messages", 0),
            "source_chars": len(ctx.get("final") or ""),
            "evidence_chars": len(ctx.get("evidence") or ""),
        }
        extra_meta.update({k: v for k, v in route_info.items() if k != "task"})
        persist_notice(
            sid,
            "plain",
            body,
            trigger="manual",
            cfg=cfg,
            route_info=route_info,
            extra_meta=extra_meta,
        )
    except Exception:
        logger.debug("/plain persist failed", exc_info=True)
    return body
