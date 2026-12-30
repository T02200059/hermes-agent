"""Feishu interactive card send helpers (C11 base).

Core lives here per 二次开发规范: adapter only does thin import + call.
Profile tagging (C05) is fail-open and only active in send_only mode.
Includes REST bypass (``send_card_via_rest``) for freeze/notify paths that
must not touch the WebSocket client's token (queue status card lifecycle).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from owner.plugin_bridge import FeishuAdapter  # [owner] A1-2 插件适配器（仅类型注解）

from gateway.platforms.base import SendResult

logger = logging.getLogger(__name__)

# [owner] C11: 飞书对「消息已创建、但卡片正文没渲染出来」的请求返回 [2200] internal error，
# 而且不返回 message_id（聊天里留下的占位卡也撤不掉）。2026-11-26 实测：5 分钟内 31 次
# 2200 与聊天里 32 条占位卡逐秒 1:1 对应 —— 也就是说内容已经发出去了。这类码再重试只会
# 把同一段内容发第 2、3 遍，所以按「已送达」处理，让调用方停手（auto-card 的
# v2 → v1 → 纯文本降级链不会因它再发一条）。
_DELIVERED_ERROR_CODES = frozenset({"2200"})


def is_delivered_error(error: Optional[str]) -> bool:
    """True when ``error`` carries a code meaning the message WAS created anyway."""
    text = str(error or "")
    return any(f"[{code}]" in text for code in _DELIVERED_ERROR_CODES)


def _resolve_receive_target(chat_id: str, metadata: Optional[dict[str, Any]] = None) -> tuple[str, str]:
    """Resolve (receive_id, receive_id_type) for Feishu im/v1/messages create.

    DM (p2p) paths require open_id + receive_id_type=open_id. Interactive cards
    in a topic must not use this create path with receive_id_type=thread_id
    (API 99992402); callers should use ``_resolve_card_delivery`` / the reply
    API instead. Group messages without a thread still use chat_id.
    """
    raw_chat_type = (metadata or {}).get("chat_type", "") or ""
    is_dm = raw_chat_type.strip().lower() in ("p2p", "dm")

    if is_dm:
        open_id = str(
            (metadata or {}).get("open_id") or (metadata or {}).get("sender_open_id") or ""
        ).strip()
        if open_id.startswith("ou_"):
            return open_id, "open_id"
        if chat_id.startswith("oc_"):
            return chat_id, "chat_id"
        if open_id.startswith("on_"):
            return open_id, "union_id"
        if open_id:
            return open_id, "user_id"
        logger.warning(
            "DM metadata missing open_id; falling back to chat_id (will likely 230001). "
            "chat_id=%r metadata_keys=%s",
            chat_id, sorted((metadata or {}).keys()),
        )
        return chat_id, "chat_id"

    return chat_id, "chat_id"


def _thread_id_from_metadata(metadata: Optional[dict[str, Any]] = None) -> str:
    return str((metadata or {}).get("thread_id") or "").strip()


def _reply_to_from_metadata(metadata: Optional[dict[str, Any]] = None) -> str:
    return str((metadata or {}).get("reply_to_message_id") or "").strip()


def _resolve_card_delivery(
    chat_id: str, metadata: Optional[dict[str, Any]] = None
) -> tuple[str, ...]:
    """How to deliver an interactive card.

    Returns either:
      - ``("reply", message_id)`` — use im/v1/messages/{id}/reply with reply_in_thread
      - ``("thread_pending", thread_id)`` — topic send, but no reply anchor yet
        (caller may fetch the last thread message; must NOT create on chat_id)
      - ``("create", receive_id, receive_id_type)`` — main-chat / DM create path
    """
    thread_id = _thread_id_from_metadata(metadata)
    if thread_id:
        reply_to = _reply_to_from_metadata(metadata)
        if reply_to:
            return ("reply", reply_to)
        return ("thread_pending", thread_id)
    receive_id, receive_id_type = _resolve_receive_target(chat_id, metadata)
    return ("create", receive_id, receive_id_type)



def _inject_profile_tag(node: Any, profile_tag: str) -> None:
    """Recursively set ``hermes_profile`` on interactive button values (C05 prep)."""
    if isinstance(node, dict):
        if node.get("tag") == "button":
            value = node.get("value")
            if isinstance(value, dict):
                value.setdefault("hermes_profile", profile_tag)
        for child in node.values():
            _inject_profile_tag(child, profile_tag)
    elif isinstance(node, list):
        for item in node:
            _inject_profile_tag(item, profile_tag)


def _maybe_tag_card_profile(adapter: FeishuAdapter, card: dict[str, Any]) -> None:
    """Tag buttons with this container's profile when connection_mode is send_only.

    Source of truth is ``container_profile_identity()`` (same as T2-9 inbound
    ownership) — ``HERMES_PROFILE`` / ``user_routing.container_profile``.
    Do **not** use ``get_active_profile_name()``: under the Docker target layout
    ``HERMES_HOME=/root/.hermes`` that helper returns ``"default"`` and cards
    would ship untagged, breaking Hub card-action routing.

    Fail-open on unexpected errors (card left untagged). Non-send_only is a
    no-op. send_only with no resolvable identity logs a WARNING once-ish.
    """
    try:
        if getattr(adapter, "_connection_mode", "") != "send_only":
            return
        from owner.feishu.profile_routing import container_profile_identity

        profile_tag = container_profile_identity()
        if profile_tag and profile_tag not in ("default", "custom"):
            _inject_profile_tag(card, profile_tag)
            return
        logger.warning(
            "[Feishu] send_only card not tagged with hermes_profile "
            "(set HERMES_PROFILE or user_routing.container_profile); "
            "Hub card-action routing will treat clicks as local"
        )
    except Exception:
        logger.debug("[Feishu] hermes_profile tag injection skipped", exc_info=True)



async def _resolve_interactive_reply_to(
    adapter: FeishuAdapter,
    metadata: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Return a topic message id so interactive cards can use the reply API.

    Creating an interactive card with receive_id_type=thread_id fails with
    Feishu 99992402. Official ``_send_raw_message`` already uses
    ``reply_in_thread=True`` when reply_to / metadata.reply_to_message_id is set.
    """
    delivery = _resolve_card_delivery("", metadata)
    if delivery[0] == "reply":
        return delivery[1]
    if delivery[0] != "thread_pending":
        return None
    thread_id = delivery[1]
    fetch = getattr(adapter, "_fetch_last_message_in_thread", None)
    if not callable(fetch):
        return None
    try:
        last = await fetch(thread_id)
    except Exception:
        logger.debug(
            "[Feishu] fetch last thread message failed thread_id=%s", thread_id, exc_info=True
        )
        return None
    if last:
        return str(last)
    return None


def _rest_last_message_in_thread(
    requests_mod: Any, base_url: str, access_token: str, thread_id: str
) -> Optional[str]:
    """List the latest message in a topic using the REST token (not the WS client)."""
    if not thread_id:
        return None
    try:
        resp = requests_mod.get(
            f"{base_url}/im/v1/messages",
            headers={"Authorization": f"Bearer {access_token}"},
            params={
                "container_id_type": "thread",
                "container_id": thread_id,
                "page_size": 1,
                "sort_type": "ByCreateTimeDesc",
            },
            timeout=10,
        )
        data = resp.json()
        if data.get("code", -1) != 0:
            logger.debug(
                "[Feishu] list thread messages failed (code %s): %s",
                data.get("code"),
                data.get("msg"),
            )
            return None
        items = (data.get("data") or {}).get("items") or []
        if items and isinstance(items[0], dict):
            mid = str(items[0].get("message_id") or "").strip()
            return mid or None
    except Exception:
        logger.debug("[Feishu] list thread messages failed thread_id=%s", thread_id, exc_info=True)
    return None


async def send_card_via_rest(
    adapter: FeishuAdapter,
    chat_id: str,
    card: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
) -> SendResult:
    """Send an interactive card using direct Feishu REST API.

    Acquires its own tenant_access_token (never re-uses the WebSocket
    client's token) so that card sends cannot invalidate or interfere
    with the long-lived connection. Used by queue freeze/notify paths
    that run on a daemon thread via ``asyncio.run``.
    """
    try:
        logger.debug("[Feishu] send_card_via_rest called: chat_id=%s", chat_id)
        import requests as _requests
    except ImportError:
        return SendResult(success=False, error="requests library not available")

    _maybe_tag_card_profile(adapter, card)

    base_url = "https://open.feishu.cn/open-apis"

    try:
        token_resp = _requests.post(  # noqa: ASYNC210 — sync REST avoids WS token refresh
            f"{base_url}/auth/v3/tenant_access_token/internal",
            json={"app_id": adapter._app_id, "app_secret": adapter._app_secret},
            timeout=10,
        )
        token_data = token_resp.json()
        access_token = token_data.get("tenant_access_token", "")
        if not access_token:
            logger.warning("[Feishu] send_card failed to get token: %s", token_data)
            return SendResult(
                success=False,
                error=f"Failed to get Feishu token: {token_data.get('msg', 'unknown')}",
            )
    except Exception as exc:
        return SendResult(success=False, error=f"Feishu token request failed: {exc}")

    payload = json.dumps(card, ensure_ascii=False)
    delivery = _resolve_card_delivery(chat_id, metadata)
    mode = delivery[0]
    reply_to = ""
    if mode == "reply":
        reply_to = delivery[1]
    elif mode == "thread_pending":
        reply_to = _rest_last_message_in_thread(
            _requests, base_url, access_token, delivery[1]
        ) or ""
        if not reply_to:
            logger.warning(
                "[Feishu] send_card_via_rest: topic card has thread_id=%s but no reply "
                "anchor; refusing chat_id fallback (interactive create-by-thread_id is 99992402)",
                delivery[1],
            )
            return SendResult(
                success=False,
                error="Feishu topic interactive card requires reply_in_thread (missing reply anchor)",
            )

    try:
        if reply_to:
            # Reply API + reply_in_thread keeps the card in the topic without 99992402.
            send_resp = _requests.post(  # noqa: ASYNC210 — sync REST avoids WS token refresh
                f"{base_url}/im/v1/messages/{reply_to}/reply",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json={
                    "content": payload,
                    "msg_type": "interactive",
                    "reply_in_thread": True,
                },
                timeout=15,
            )
            receive_id_type = "reply_in_thread"
        else:
            receive_id, receive_id_type = delivery[1], delivery[2]
            send_resp = _requests.post(  # noqa: ASYNC210 — sync REST avoids WS token refresh
                f"{base_url}/im/v1/messages?receive_id_type={receive_id_type}",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json={"receive_id": receive_id, "msg_type": "interactive", "content": payload},
                timeout=15,
            )
        send_data = send_resp.json()
        code = send_data.get("code", -1)
        if code != 0:
            logger.warning(
                "[Feishu] send_card API error (code %d): %s",
                code, send_data.get("msg", "unknown"),
            )
            return SendResult(
                success=False,
                error=f"Feishu API error (code {code}): {send_data.get('msg', 'unknown')}",
            )
        message_id = ""
        msg_data = send_data.get("data", {})
        if isinstance(msg_data, dict):
            message_id = str(msg_data.get("message_id", ""))
        logger.info(
            "[Feishu card] send_via_rest OK chat_id=%s message_id=%s receive_id_type=%s",
            chat_id,
            message_id or "(none)",
            receive_id_type,
        )
        return SendResult(success=True, message_id=message_id)
    except Exception as exc:
        logger.warning("[Feishu] send_card exception: %s", exc)
        return SendResult(success=False, error=f"Feishu card send failed: {exc}")


def get_card_send_lock(adapter: FeishuAdapter, chat_id: str) -> asyncio.Lock:
    """Per-chat lock serializing multi-chunk auto-card dispatch.

    Separate from ``_get_chat_lock`` (inbound). Bounded LRU like chat locks.
    Callers use ``FeishuAdapter._get_card_send_lock``; missing method degrades
    to nullcontext in auto_card.
    """
    lock = adapter._card_send_locks.get(chat_id)
    if lock is not None:
        adapter._card_send_locks.move_to_end(chat_id)
        return lock
    if len(adapter._card_send_locks) >= adapter.CHAT_LOCK_MAX_SIZE:
        evicted = False
        for key in list(adapter._card_send_locks):
            if not adapter._card_send_locks[key].locked():
                adapter._card_send_locks.pop(key)
                evicted = True
                break
        if not evicted:
            adapter._card_send_locks.pop(next(iter(adapter._card_send_locks)))
    lock = asyncio.Lock()
    adapter._card_send_locks[chat_id] = lock
    return lock


async def send_card(
    adapter: FeishuAdapter,
    *,
    chat_id: str,
    card: dict[str, Any],
    metadata: Optional[dict[str, Any]] = None,
) -> SendResult:
    """Send a Feishu interactive card via official ``_feishu_send_with_retry``.

    Uses ``_finalize_send_result`` so API-level errors (9499 / 1120004 / …)
    surface as failure and auto-card can retry / fall through to plain text.
    """
    try:
        _maybe_tag_card_profile(adapter, card)
        payload = json.dumps(card, ensure_ascii=False)
        meta = dict(metadata) if metadata else None
        reply_to = await _resolve_interactive_reply_to(adapter, meta)
        if reply_to:
            if meta is None:
                meta = {}
            meta.setdefault("reply_to_message_id", reply_to)
        elif _thread_id_from_metadata(meta):
            # Do not create with receive_id_type=thread_id (99992402). Stay
            # in the topic by failing closed so callers can fall back to text.
            logger.warning(
                "[Feishu] send_card: topic card has thread_id=%s but no reply "
                "anchor; skip create-by-thread_id (99992402)",
                _thread_id_from_metadata(meta),
            )
            return SendResult(
                success=False,
                error="Feishu topic interactive card requires reply_in_thread (missing reply anchor)",
            )
        response = await adapter._feishu_send_with_retry(
            chat_id=chat_id,
            msg_type="interactive",
            payload=payload,
            reply_to=reply_to,
            metadata=meta,
        )
        result = adapter._finalize_send_result(response, "card send failed")
        if result.success:
            logger.info(
                "[Feishu card] send_card OK chat_id=%s message_id=%s",
                chat_id,
                result.message_id or "(none)",
            )
        elif is_delivered_error(result.error):
            logger.info(
                "[Feishu card] send_card delivered-with-error chat_id=%s error=%s "
                "(message created, card body not rendered — not retrying)",
                chat_id,
                result.error,
            )
            return SendResult(success=True, message_id="", raw_response=response)
        else:
            logger.warning(
                "[Feishu card] send_card failed chat_id=%s error=%s",
                chat_id,
                result.error,
            )
        return result
    except Exception as exc:
        logger.warning("[Feishu] send_card failed: %s", exc)
        return SendResult(success=False, error=str(exc))
