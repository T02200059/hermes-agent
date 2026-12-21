"""Feishu interactive model picker card (provider list → model list → confirmation).

三步交互卡片，供飞书用户点选切换模型，无需记忆命令格式。
Step 1: pick provider → Step 2: pick model → 确认（合成 /model 命令）。

核心逻辑 per 二次开发规范：卡片构建器 + 回调处理在 owner/，
plugins/platforms/feishu/adapter.py 只保留状态字典 + 薄胶水委托（C26-feishu-picker）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from owner.feishu.sender_name_helpers import operator_display_name

logger = logging.getLogger(__name__)


def build_provider_card(picker_id: str, providers: list) -> dict[str, Any]:
    """Step 1 card: list providers as buttons (sorted alphabetically)."""
    providers = sorted(providers, key=lambda r: (r.get("slug") or "").lower())
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": f"选择目标 provider（共 {len(providers)} 个）："},
    ]
    for row in providers:
        slug = row.get("slug", "")
        name = row.get("name", "")
        n_models = len(row.get("models") or [])
        label = f"{slug}（{name}）" if name and name != slug else slug
        elements.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": f"{label}  ·  {n_models} 个模型"},
            "type": "default",
            "value": {"hermes_model_picker": "provider", "picker_id": picker_id, "provider": slug},
        })
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {"title": {"content": "🔀 切换模型", "tag": "plain_text"}, "template": "blue"},
        "body": {"elements": elements},
    }


def build_model_card(
    picker_id: str, provider_slug: str, provider_name: str, models: list
) -> dict[str, Any]:
    """Step 2 card: list models for a chosen provider with a back button."""
    label = (
        f"{provider_slug}（{provider_name}）"
        if provider_name and provider_name != provider_slug
        else provider_slug
    )
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": f"Provider: **{label}**\n\n选择目标模型（共 {len(models)} 个）："},
    ]
    for model in models:
        elements.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": model},
            "type": "default",
            "value": {
                "hermes_model_picker": "confirm",
                "picker_id": picker_id,
                "provider": provider_slug,
                "model": model,
            },
        })
    elements.append({
        "tag": "button",
        "text": {"tag": "plain_text", "content": "⬅ 返回"},
        "type": "default",
        "value": {"hermes_model_picker": "back", "picker_id": picker_id},
    })
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"content": f"🔀 切换模型 — {provider_slug}", "tag": "plain_text"},
            "template": "blue",
        },
        "body": {"elements": elements},
    }


def build_done_card(provider: str, model: str, user_name: str, *,
                    retry_after: bool = False) -> dict[str, Any]:
    """Confirmation card shown after a model is selected."""
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"content": f"✅ 已切换到 {model}", "tag": "plain_text"},
            "template": "green",
        },
        "body": {
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"Provider: **{provider}**\n"
                        f"模型: **{model}**\n\n"
                        + (
                            # [owner] C14/P3: degenerate-origin pick — session
                            # scoped, and the interrupted turn re-runs next.
                            f"由 {user_name or '用户'} 切换（仅当前会话），正在自动重试上一条提问…"
                            if retry_after else
                            f"由 {user_name or '用户'} 发起全局切换。"
                        )
                    ),
                },
            ],
        },
    }


def handle_picker_action(
    *,
    adapter: Any,
    action_value: dict[str, Any],
    event: Any,
) -> Any:  # returns P2CardActionTriggerResponse | None
    """Process a model picker card callback.

    Dispatches on the ``hermes_model_picker`` step value:
    - ``provider`` → build model list card
    - ``back`` → rebuild provider list card
    - ``confirm`` → route /model command + build done card

    Returns a ``P2CardActionTriggerResponse`` with ``CallBackCard`` when the
    card should be updated inline, or a toast-only response when state has
    been lost (gateway restart, etc.) so the user sees a hint instead of a
    stuck loading state.

    **Never returns an empty response** (``P2CardActionTriggerResponse()``
    with no card or toast) — that causes the Feishu client to keep the
    loading spinner indefinitely.
    """
    # Lazy import to keep removability (delete owner/feishu/ → no crash).
    try:
        from lark_oapi.event.callback.model.p2_card_action_trigger import (
            CallBackCard,
            CallBackToast,
            P2CardActionTriggerResponse,
        )
    except ImportError:
        return None

    # Normalise: accept dict or JSON-string action_value (SDK version skew).
    if isinstance(action_value, str) and action_value.strip():
        import json as _json
        try:
            parsed = _json.loads(action_value)
            if isinstance(parsed, dict):
                action_value = parsed
        except Exception:
            pass

    if not isinstance(action_value, dict):
        return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                               "卡片数据异常，请重新执行 /providers")

    picker_id = action_value.get("picker_id", "")
    step = action_value.get("hermes_model_picker", "")

    try:
        if step == "provider":
            provider_slug = action_value.get("provider", "")
            state = getattr(adapter, "_model_picker_state", {}).get(picker_id)
            if not state or not provider_slug:
                return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                                       "会话已过期，请重新执行 /providers")
            rows = state.get("providers", [])
            provider_row = next((r for r in rows if r.get("slug") == provider_slug), None)
            if not provider_row:
                return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                                       f"未找到 provider「{provider_slug}」，请重新执行 /providers")
            models = provider_row.get("models") or []
            name = provider_row.get("name", provider_slug)
            logger.info(
                "[Feishu card] model_picker step=provider picker_id=%s provider=%s models=%d",
                picker_id,
                provider_slug,
                len(models),
            )
            return _card_response(
                P2CardActionTriggerResponse, CallBackCard,
                build_model_card(picker_id, provider_slug, name, models),
            )

        if step == "back":
            state = getattr(adapter, "_model_picker_state", {}).get(picker_id)
            if not state:
                return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                                       "会话已过期，请重新执行 /providers")
            rows = state.get("providers", [])
            logger.info(
                "[Feishu card] model_picker step=back picker_id=%s providers=%d",
                picker_id,
                len(rows),
            )
            return _card_response(
                P2CardActionTriggerResponse, CallBackCard,
                build_provider_card(picker_id, rows),
            )

        if step == "confirm":
            provider = action_value.get("provider", "")
            model = action_value.get("model", "")
            state = getattr(adapter, "_model_picker_state", {}).pop(picker_id, {})
            if not state:
                return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                                       "会话已过期，模型未切换。请重新执行 /providers")
            operator = getattr(event, "operator", None)
            open_id = str(getattr(operator, "open_id", "") or "")
            user_name = operator_display_name(adapter, open_id)
            # [owner] C14/P3: degenerate-card origin — session-scoped switch (one
            # bad reply must not rewrite the global model) + auto /retry after it.
            retry_after = bool(state.get("retry_after"))
            command = (
                f"/model {model} --provider {provider}"
                + ("" if retry_after else " --global")
            )

            # Route the synthetic command through the adapter.
            commands = [command, "/retry"] if retry_after else [command]
            _route_picker_command(adapter, commands, open_id, state)
            logger.info(
                "[Feishu card] model_picker step=confirm picker_id=%s command=%s user=%s retry_after=%s",
                picker_id,
                command,
                user_name,
                retry_after,
            )

            return _card_response(
                P2CardActionTriggerResponse, CallBackCard,
                build_done_card(provider, model, user_name, retry_after=retry_after),
            )

        return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                               f"未知操作「{step}」，请重新执行 /providers")

    except Exception as exc:
        logger.warning("[Feishu] model picker action failed (step=%s): %s", step, exc, exc_info=True)
        return _toast_response(P2CardActionTriggerResponse, CallBackToast,
                               "操作失败，请重试")


def _route_picker_command(
    adapter: Any, command: str | list[str], open_id: str, state: dict
) -> None:
    """Route model picker confirm(s) as synthetic command event(s).

    Submits the command(s) through the adapter's event loop as
    ``MessageType.COMMAND`` events so they follow the same processing
    path as a manually typed ``/model ...`` command (including
    --global persistence). ``command`` may be a list — the events run
    sequentially **inside one coroutine** (C14/P3: ``/model`` must land
    before the auto ``/retry`` re-runs the turn on the new model; two
    separately submitted coroutines could interleave at their awaits).
    """
    import uuid as _uuid
    from datetime import datetime

    source = state.get("source") if isinstance(state, dict) else None
    if source is None:
        return
    chat_id = getattr(source, "chat_id", "") or ""
    if not chat_id:
        return

    loop = getattr(adapter, "_loop", None)
    if loop is None:
        return

    commands = [command] if isinstance(command, str) else list(command or [])

    async def _dispatch():
        try:
            from gateway.platforms.base import MessageEvent, MessageType

            handler = getattr(adapter, "_message_handler", None)
            for cmd in commands:
                synthetic_event = MessageEvent(
                    text=cmd,
                    message_type=MessageType.COMMAND,
                    source=source,
                    raw_message=None,
                    message_id="",  # no reply_to - synthetic, not a real Feishu message
                    timestamp=datetime.now(),
                )

                # Call the gateway message handler directly (not
                # _handle_message_with_guards) so the command is
                # processed synchronously and its response is sent to the
                # user.  Going through _handle_message_with_guards ->
                # handle_message -> _start_session_processing spawns a
                # fire-and-forget background task that is silently dropped
                # when the session is idle (no active agent turn to attach
                # to), causing the model switch to never execute while the
                # done-card already told the user it succeeded.
                if handler is not None:
                    response = await handler(synthetic_event)
                    # Send the response just like handle_message would for
                    # a bypass command (inline dispatch path).
                    if response:
                        _text = response.strip() if isinstance(response, str) else str(response)
                        if _text:
                            # v2 public send (auto-card + retry); old tree used _send_with_retry
                            await adapter.send(
                                chat_id=chat_id,
                                content=_text,
                            )
                logger.info(
                    "[Feishu card] model_picker command routed OK command=%s chat_id=%s",
                    cmd,
                    chat_id,
                )
        except Exception as exc:
            logger.warning("[Feishu] model picker route failed: %s", exc, exc_info=True)

    adapter._submit_on_loop(loop, _dispatch())


def _empty_response(resp_cls: Any) -> Any:
    """Return a bare P2CardActionTriggerResponse or None.

    DEPRECATED for model_picker: prefer ``_toast_response`` so the Feishu
    client shows a hint instead of a stuck loading spinner.  Kept for
    external callers that may still import this symbol.
    """
    return resp_cls() if resp_cls else None


def _toast_response(resp_cls: Any, toast_cls: Any, text: str) -> Any:
    """Return a P2CardActionTriggerResponse that shows a toast.

    Unlike an empty response (which leaves the card stuck in a loading
    state), a toast-only response dismisses the spinner and shows the
    user a short message — they can then manually re-run the command.
    """
    if resp_cls is None or toast_cls is None:
        return None
    response = resp_cls()
    toast = toast_cls()
    toast.type = "info"
    toast.content = text
    response.toast = toast
    return response


def _card_response(resp_cls: Any, card_cls: Any, card_data: dict) -> Any:
    """Return a P2CardActionTriggerResponse with a CallBackCard."""
    if resp_cls is None or card_cls is None:
        return None
    response = resp_cls()
    card = card_cls()
    card.type = "raw"
    card.data = card_data
    response.card = card
    return response


# =============================================================================
# Moved out of plugins/platforms/feishu/adapter.py (T2-14)
#
# The adapter used to hold the send-side glue (state write + send + trace log)
# and the action-side trace log inline, in the upstream class body. Both were
# pure local code with no upstream counterpart, so moving them out deletes no
# upstream line and cannot create merge debt.
# =============================================================================


async def send_model_picker_card(
    adapter: Any,
    *,
    chat_id: str,
    providers: list,
    source: Any,
    metadata: Optional[dict[str, Any]] = None,
    retry_after: bool = False,
) -> None:
    """Send an interactive model picker card: record state, send, trace.

    The picker state must land in ``adapter._model_picker_state`` *before* the
    card goes out so a click that races the send still finds its provider list
    (``handle_picker_action`` reads it back by ``picker_id``).

    ``retry_after`` (C14/P3 degenerate card): the confirm click switches the
    model session-scoped (no ``--global``) and then auto-routes ``/retry`` —
    the degenerate turn re-runs on the new model without a second tap.
    """
    import uuid

    picker_id = str(uuid.uuid4())
    adapter._model_picker_state[picker_id] = {
        "providers": providers,
        "source": source,
        "retry_after": bool(retry_after),
    }
    result = await adapter.send_card(
        chat_id=chat_id,
        card=build_provider_card(picker_id, providers),
        metadata=metadata,
    )
    logger.info(
        "[Feishu card] model_picker sent picker_id=%s chat_id=%s providers=%d success=%s message_id=%s",
        picker_id,
        chat_id,
        len(providers or []),
        bool(getattr(result, "success", False)),
        getattr(result, "message_id", None) or "(none)",
    )


def dispatch_model_picker_action(
    adapter: Any, *, event: Any, action_value: dict[str, Any], loop: Any
) -> Any:
    """Trace then delegate a model-picker callback to ``handle_picker_action``.

    ``loop`` is accepted (and unused) so the adapter's shell keeps the exact
    signature of the other card-action handlers.
    """
    step = action_value.get("hermes_model_picker", "?") if isinstance(action_value, dict) else "?"
    picker_id = action_value.get("picker_id", "?") if isinstance(action_value, dict) else "?"
    logger.info(
        "[Feishu card] model_picker action step=%s picker_id=%s",
        step,
        picker_id,
    )
    return handle_picker_action(
        adapter=adapter,
        action_value=action_value,
        event=event,
    )
