"""[owner] plain — build the current turn's full context for review + rewrite.

Unlike recap (which flattens the whole visible transcript), plain needs the
**current turn's evidence chain**: the user question, the agent's intermediate
tool calls, the tools' real returns, and the reasoning. That evidence is what
makes active review possible — a claim with no tool return behind it is how
hallucination / unbacked-assertion findings get caught.

Scope stops at the latest real user main turn. Tool results are clipped
per-item (head+tail) so one 12k web_search dump cannot crowd out the rest.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Optional

from owner.explainers.common import DEFAULT_MAX_INPUT_CHARS, clip_input
from owner.explainers.recap.auto import _is_real_user_turn

logger = logging.getLogger("hermes.owner.explainers.plain")

# Per-item caps (head+tail clip). Tuned so a turn with several web_search dumps
# still leaves room for the final reply.
TOOL_RESULT_CAP = 4000
TOOL_CALLS_CAP = 800
REASONING_CAP = 1500
QUESTION_CAP = 2000

# Synthetic / control prefixes are judged by ``_is_real_user_turn`` (imported above from
# recap.auto) — one list, one owner. Do not re-declare them here.


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                if part.get("type") in {"text", "input_text", "output_text"} or "text" in part:
                    parts.append(str(part.get("text") or ""))
        return "\n".join(p.strip() for p in parts if p and str(p).strip()).strip()
    return str(content).strip()


def _clip_middle(text: str, cap: int) -> str:
    """Keep head + tail, drop the middle. Unlike ``clip_input`` (tail-only)."""
    s = (text or "").strip()
    if cap <= 0 or len(s) <= cap:
        return s
    head = cap // 2
    tail = cap - head
    return f"{s[:head]}\n…（省略中间 {len(s) - cap} 字）…\n{s[-tail:]}"


def _as_json_text(value: Any, cap: int) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return _clip_middle(value, cap)
    try:
        import json

        return _clip_middle(json.dumps(value, ensure_ascii=False), cap)
    except Exception:
        return _clip_middle(str(value), cap)


def turn_bounds(messages: list[Any]) -> Optional[tuple[int, int]]:
    """``(start, end)`` index pair for the latest *completed* turn, or None.

    ``end`` is the latest assistant message that actually carries text — the
    reply being rewritten. ``start`` is the latest real user main turn at or
    before it.

    Anchoring on the reply (rather than on the last message) is what makes this
    safe for a manually invoked command: a trailing unanswered user message, the
    command's own ``/plain`` line, or a side-channel notice appended after the
    reply would otherwise turn the "latest turn" into an empty slice and make
    the question the wrong one.
    """
    if not messages:
        return None
    reply_idx: Optional[int] = None
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if not isinstance(msg, dict):
            continue
        if str(msg.get("role") or "").strip().lower() != "assistant":
            continue
        if _content_to_text(msg.get("content")):
            reply_idx = i
            break
    if reply_idx is None:
        return None
    for i in range(reply_idx, -1, -1):
        if _is_real_user_turn(messages[i]):
            return i, reply_idx
    return None


def latest_assistant_text(messages: list[Any]) -> str:
    """Latest non-empty assistant reply (the thing being rewritten)."""
    for msg in reversed(messages or []):
        if not isinstance(msg, dict):
            continue
        if str(msg.get("role") or "").strip().lower() != "assistant":
            continue
        text = _content_to_text(msg.get("content"))
        if text:
            return text
    return ""


def build_turn_context(
    messages: list[Any],
    *,
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
) -> Optional[dict[str, Any]]:
    """Split the latest turn into question / evidence / final reply.

    Returns None when there is no real user turn or no final assistant text.
    ``evidence`` is already clipped per item; the whole payload is then clipped
    to ``max_input_chars`` (tail-preserving, via ``clip_input``).
    """
    bounds = turn_bounds(messages)
    if bounds is None:
        return None
    start, end = bounds
    # ``turn_bounds`` already guaranteed messages[end] is a non-empty assistant
    # reply; take it from the index so question/evidence/final stay one turn.
    final = _content_to_text(messages[end].get("content"))
    if not final:
        return None

    question = _content_to_text(messages[start].get("content"))
    question = _clip_middle(question, QUESTION_CAP)

    parts: list[str] = []
    tool_count = 0
    for msg in messages[start + 1 : end]:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").strip().lower()
        if role == "assistant":
            calls = _as_json_text(msg.get("tool_calls"), TOOL_CALLS_CAP)
            if calls:
                parts.append(f"[AI 调用工具] {calls}")
            reasoning = _as_json_text(
                msg.get("reasoning") or msg.get("reasoning_content"), REASONING_CAP
            )
            if reasoning:
                parts.append(f"[AI 推理] {reasoning}")
        elif role == "tool":
            tool_count += 1
            name = str(msg.get("tool_name") or "tool")
            body = _clip_middle(_content_to_text(msg.get("content")), TOOL_RESULT_CAP)
            if body:
                parts.append(f"[工具 {name} 返回] {body}")

    evidence = "\n\n".join(parts) if parts else "（本轮无工具调用）"
    budget = int(max_input_chars or 0) or DEFAULT_MAX_INPUT_CHARS
    evidence = clip_input(evidence, budget)

    return {
        "question": question,
        "evidence": evidence,
        "final": final,
        "tool_results": tool_count,
        "turn_messages": end - start + 1,
    }


def load_turn_context(
    session_id: str,
    *,
    max_input_chars: int = DEFAULT_MAX_INPUT_CHARS,
) -> Optional[dict[str, Any]]:
    """Read the session transcript and build the latest turn's context.

    Uses the compression tip so a compacted session still resolves. Never
    raises — returns None on any read failure (the command reports it).
    """
    sid = str(session_id or "").strip()
    if not sid:
        return None
    try:
        from persistence_assembly import open_persistence_reader, profile_scope
        from persistence.conversation.messages import ConversationRequest

        with open_persistence_reader(profile_scope().profile_dir) as store:
            store.ready()
            resolved = store.sessions.resolve_id(sid) or sid
            try:
                tip = store.lineage.tip(resolved) or resolved
            except Exception:
                tip = resolved
            messages = [
                m.as_openai_message()
                for m in store.messages.read_conversation(
                    tip, ConversationRequest(repair_alternation=True)
                )
            ]
        return build_turn_context(messages, max_input_chars=max_input_chars)
    except Exception as exc:
        logger.debug("plain load_turn_context failed sid=%s: %s", sid, exc)
        return None
