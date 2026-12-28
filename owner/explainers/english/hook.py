"""[owner] C13 — english explainer hook（终局英文回复旁白；不改原文）。

官方源码零侵入：经 owner-extensions 注册。
- 不改写原文（始终 return None，避免抢走 output_guard 的 first-wins）。
- 判定为英文回复后，后台线程调辅助模型翻译，再经网关 adapter 另发一条
  「🔤 系统提示：…」消息（飞书命中 notice 卡）。
- 顶级约束：display.language 须为中文；overlay.yaml enabled 三级查找。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import inspect
import logging
import threading
from typing import Any, Optional

from owner.explainers.common import (
    coerce_session_source,
    display_language_is_chinese,
    normalize_platform,
    pack_explainer_route,
    reply_anchor_from_source,
    send_metadata_for_thread,
    unpack_explainer_route,
)
from owner.explainers.config import load_kind_config, resolve_enabled
from owner.explainers.english.detect import looks_like_english_reply
from owner.explainers.english.explain import explain as explain_sync
from owner.explainers.english.prompt import format_delivery

logger = logging.getLogger("hermes.owner.explainers.english")


_GATEWAY_REF: Any = None
_ADAPTERS: dict[str, Any] = {}
_REF_LOCK = threading.Lock()

# session_id / gateway_session_key → (platform, chat_id, thread_id, reply_to_message_id)
_SESSION_ROUTES: OrderedDict[str, tuple[str, str, str, str]] = OrderedDict()
_SESSION_ROUTES_MAX = 512
_ROUTE_LOCK = threading.Lock()


def _remember_route_locked(key: str, route: tuple[str, str, str, str]) -> None:
    if not key:
        return
    _SESSION_ROUTES[key] = route
    _SESSION_ROUTES.move_to_end(key)
    while len(_SESSION_ROUTES) > _SESSION_ROUTES_MAX:
        _SESSION_ROUTES.popitem(last=False)

# 去重：同一 session+正文指纹短时只解说一次
_RECENT: dict[str, float] = {}
_RECENT_LOCK = threading.Lock()
_RECENT_TTL_S = 120.0
_RECENT_MAX = 256


def register_hooks(ctx: Any) -> None:
    ctx.register_hook("pre_gateway_dispatch", _on_pre_gateway_dispatch)
    ctx.register_hook("transform_llm_output", _on_transform_llm_output)
    logger.debug("english_explainer hooks registered")


def _derive_session_key(gateway: Any, source: Any, event: Any, session_key: str) -> str:
    """官方 ``pre_gateway_dispatch`` 只传 ``event`` + ``gateway``（无 ``session_key``）时的兜底推导。

    同 ``owner/explainers/recap/auto.py::_derive_session_key``：先问 gateway，再退回
    ``build_session_key(source)``。推导不出时返回空串（调用方照旧跳过登记）。
    """
    key = str(session_key or "").strip()
    if key:
        return key
    if gateway is not None and source is not None:
        try:
            derive = getattr(gateway, "_session_key_for_source", None)
            if callable(derive):
                derived = derive(source)
                if isinstance(derived, str) and derived.strip():
                    return derived.strip()
        except Exception:
            logger.debug("english_explainer derive session_key via gateway failed", exc_info=True)
    if source is not None:
        try:
            from gateway.session import build_session_key

            derived = build_session_key(source)
            if isinstance(derived, str) and derived.strip():
                return derived.strip()
        except Exception:
            logger.debug("english_explainer build_session_key failed", exc_info=True)
    return ""


def _route_from_session_entry(entry: Any) -> tuple[str, str, str, str]:
    """``SessionEntry`` → (platform, chat_id, thread_id, reply_to)；缺字段给空串。"""
    origin = getattr(entry, "origin", None)
    if origin is None:
        return pack_explainer_route("", "")
    platform = normalize_platform(getattr(origin, "platform", "") or getattr(entry, "platform", "") or "")
    chat_id = str(getattr(origin, "chat_id", "") or "").strip()
    thread_id = str(getattr(origin, "thread_id", "") or "").strip()
    return pack_explainer_route(platform, chat_id, thread_id, reply_anchor_from_source(origin))


def _on_pre_gateway_dispatch(**kwargs: Any) -> None:
    """缓存 gateway / adapters，并记下本轮 session → platform/chat_id。"""
    global _GATEWAY_REF
    gateway = kwargs.get("gateway")
    event = kwargs.get("event")
    source = coerce_session_source(kwargs.get("source"))
    if source is None and event is not None:
        source = coerce_session_source(getattr(event, "source", None))
    session_key = _derive_session_key(
        gateway, source, event,
        str(
            kwargs.get("session_key")
            or kwargs.get("gateway_session_key")
            or getattr(event, "session_key", "")
            or ""
        ),
    )
    platform = ""
    chat_id = ""
    thread_id = ""
    reply_to = ""
    if source is not None:
        platform = str(getattr(source, "platform", "") or "")
        chat_id = str(getattr(source, "chat_id", "") or "")
        thread_id = str(getattr(source, "thread_id", "") or "").strip()
        reply_to = reply_anchor_from_source(source, event)
    if event is not None:
        if not platform:
            platform = str(getattr(event, "platform", "") or "")
        if not chat_id:
            chat_id = str(getattr(event, "chat_id", "") or "")
        if not thread_id:
            # Native topic id only; never event.root_id (that is a quote).
            thread_id = str(getattr(event, "thread_id", "") or "").strip()
        if not reply_to:
            reply_to = reply_anchor_from_source(source, event)
    platform = platform.lower().replace("Platform.", "").strip()
    if hasattr(platform, "value"):
        platform = str(getattr(platform, "value", platform))

    # Normalize enum-ish strings: "Platform.FEISHU" / "feishu"
    p = str(platform or "").lower()
    if "." in p:
        p = p.split(".")[-1]
    platform = p

    if gateway is not None:
        try:
            adapters = getattr(gateway, "adapters", {}) or {}
            with _REF_LOCK:
                _GATEWAY_REF = gateway
                for key, adapter in adapters.items():
                    k = str(getattr(key, "value", key) or "").lower()
                    if k:
                        _ADAPTERS[k] = adapter
        except Exception:
            logger.debug("english_explainer cache adapters failed", exc_info=True)

    if session_key and platform and chat_id:
        route = pack_explainer_route(platform, chat_id, thread_id, reply_to)
        with _ROUTE_LOCK:
            _remember_route_locked(session_key, route)
        # 另按 session_id 登记：transform_llm_output 只带 agent.session_id，不带 session_key。
        try:
            store = getattr(gateway, "session_store", None) if gateway is not None else None
            lookup = getattr(store, "lookup_by_session_key", None) if store is not None else None
            if callable(lookup) and not inspect.iscoroutinefunction(lookup):
                entry = lookup(session_key)
                sid = str(getattr(entry, "session_id", "") or "").strip()
                if sid:
                    with _ROUTE_LOCK:
                        _remember_route_locked(sid, route)
        except Exception:
            logger.debug("english_explainer session_id alias failed", exc_info=True)


def _route_for_session_id(session_id: str) -> Optional[tuple[str, str, str, str]]:
    """``transform_llm_output`` 只带 ``agent.session_id`` → 回查 gateway session_store 补路由。

    官方 payload 没有 session_key，路由表命中失败时靠 ``SessionEntry.origin`` 还原
    (platform, chat_id, thread_id, reply_to)。直查 / 异步 store / 查不到都返回 None。
    """
    if not session_id:
        return None
    with _REF_LOCK:
        gateway = _GATEWAY_REF
    store = getattr(gateway, "session_store", None) if gateway is not None else None
    lookup = getattr(store, "lookup_by_session_id", None) if store is not None else None
    if not callable(lookup) or inspect.iscoroutinefunction(lookup):
        return None
    try:
        entry = lookup(str(session_id))
    except Exception:
        logger.debug("english_explainer lookup_by_session_id failed", exc_info=True)
        return None
    if entry is None:
        return None
    route = _route_from_session_entry(entry)
    if not route[1]:
        return None
    with _ROUTE_LOCK:
        _remember_route_locked(str(session_id), route)
        sk = str(getattr(entry, "session_key", "") or "").strip()
        if sk:
            _remember_route_locked(sk, route)
    return route


def _lookup_route(session_id: str, platform_hint: str) -> tuple[str, str, str, str]:
    sid = str(session_id or "").strip()
    if sid:
        with _ROUTE_LOCK:
            hit = _SESSION_ROUTES.get(sid)
            if hit is not None:
                _SESSION_ROUTES.move_to_end(sid)
                return unpack_explainer_route(hit)
    p = str(platform_hint or "").lower()
    if "." in p:
        p = p.split(".")[-1]
    return pack_explainer_route(p, "")


def _resolve_adapter(platform: str) -> Any:
    p = str(platform or "").lower()
    with _REF_LOCK:
        if p in _ADAPTERS:
            return _ADAPTERS[p]
        # common aliases
        if p in {"lark", "feishu"}:
            return _ADAPTERS.get("feishu") or _ADAPTERS.get("lark")
        gw = _GATEWAY_REF
    if gw is None:
        return None
    adapters = getattr(gw, "adapters", {}) or {}
    try:
        from gateway.config import Platform

        enum_map = {
            "feishu": getattr(Platform, "FEISHU", None),
            "qqbot": getattr(Platform, "QQBOT", None),
            "telegram": getattr(Platform, "TELEGRAM", None),
            "discord": getattr(Platform, "DISCORD", None),
            "slack": getattr(Platform, "SLACK", None),
        }
        enum_key = enum_map.get(p)
        if enum_key is not None and enum_key in adapters:
            return adapters[enum_key]
    except Exception:
        pass
    return adapters.get(p)


def _resolve_loop(adapter: Any) -> Any:
    candidates = []
    if adapter is not None:
        candidates.append(getattr(adapter, "_loop", None))
        candidates.append(getattr(adapter, "_ws_thread_loop", None))
    with _REF_LOCK:
        gw = _GATEWAY_REF
    if gw is not None:
        candidates.append(getattr(gw, "_loop", None))
    for loop in candidates:
        if loop is None:
            continue
        try:
            if getattr(loop, "is_closed", lambda: False)():
                continue
        except Exception:
            continue
        return loop
    return None


def _should_skip_recent(session_id: str, text: str) -> bool:
    import hashlib
    import time

    digest = hashlib.sha1(f"{session_id}|{text[:800]}".encode("utf-8", "ignore"), usedforsecurity=False).hexdigest()
    now = time.time()
    with _RECENT_LOCK:
        # prune
        dead = [k for k, ts in _RECENT.items() if now - ts > _RECENT_TTL_S]
        for k in dead:
            _RECENT.pop(k, None)
        if digest in _RECENT:
            return True
        _RECENT[digest] = now
        if len(_RECENT) > _RECENT_MAX:
            # drop oldest
            oldest = sorted(_RECENT.items(), key=lambda x: x[1])[: len(_RECENT) - _RECENT_MAX]
            for k, _ in oldest:
                _RECENT.pop(k, None)
        return False


def _on_transform_llm_output(
    response_text: str,
    session_id: str = "",
    model: str = "",
    platform: str = "",
    reasoning_text: str = "",
    interrupted: bool = False,
    **kwargs: Any,
):
    """检测英文回复并调度侧路解说。始终返回 None（不改原文）。"""
    try:
        if interrupted:
            return
        if not response_text or not isinstance(response_text, str):
            return
        if not display_language_is_chinese():
            return

        platform_l = str(platform or "").lower()
        if "." in platform_l:
            platform_l = platform_l.split(".")[-1]
        route_platform, chat_id, thread_id, reply_to = _lookup_route(session_id, platform_l)
        if not chat_id:
            # 路由表未命中 → 回查 session_store（SessionEntry.origin 带 platform/chat_id）
            fallback = _route_for_session_id(session_id)
            if fallback is not None:
                route_platform, chat_id, thread_id, reply_to = fallback
        if not platform_l:
            platform_l = route_platform
        if not resolve_enabled("english", platform_l, chat_id or None):
            return

        detection = looks_like_english_reply(response_text)
        if not detection:
            return
        if _should_skip_recent(session_id, response_text):
            return

        cfg = load_kind_config("english")
        # 后台执行：避免卡住 transform_llm_output 热路径
        threading.Thread(
            target=_bg_translate_and_send,
            kwargs={
                "response_text": response_text,
                "cfg": cfg,
                "platform": platform_l,
                "chat_id": chat_id,
                "session_id": session_id,
                "detection": detection,
                "thread_id": thread_id,
                "reply_to_message_id": reply_to,
            },
            name="english-explainer",
            daemon=True,
        ).start()
    except Exception:
        logger.debug("english_explainer transform hook failed", exc_info=True)
    return


def _bg_translate_and_send(
    *,
    response_text: str,
    cfg: dict,
    platform: str,
    chat_id: str,
    session_id: str,
    detection: dict,
    thread_id: str = "",
    reply_to_message_id: str = "",
) -> None:
    try:
        route_info: dict = {}
        # cfg is keyword-only on explain(); positional was a latent TypeError.
        translation = explain_sync(response_text, cfg=cfg, route_info=route_info)
        body = format_delivery(translation or "")
        if not body:
            return
        adapter = _resolve_adapter(platform)
        if adapter is None or not chat_id:
            logger.debug(
                "english_explainer skip send (adapter/chat missing) "
                "platform=%s chat=%s session=%s detection=%s",
                platform,
                bool(chat_id),
                session_id,
                detection.get("reason"),
            )
            return
        loop = _resolve_loop(adapter)
        if loop is None:
            logger.debug("english_explainer no event loop for send")
            return

        send_ok = False
        msg_id = None

        metadata = send_metadata_for_thread(thread_id, reply_to_message_id)

        async def _send() -> None:
            nonlocal send_ok, msg_id
            try:
                res = await adapter.send(chat_id, body, metadata=metadata)
                send_ok = True
                if res is not None:
                    msg_id = getattr(res, "message_id", None)
                    if getattr(res, "success", True) is False:
                        send_ok = False
            except Exception as exc:
                logger.debug("english_explainer send failed: %s", exc)

        fut = asyncio.run_coroutine_threadsafe(_send(), loop)
        try:
            fut.result(timeout=max(5.0, int(cfg.get("timeout_ms") or cfg.get("explainer_timeout_ms") or 30000) / 1000.0 + 5))
        except Exception as exc:
            logger.debug("english_explainer send wait failed: %s", exc)
            send_ok = False
        if send_ok:
            try:
                from owner.explainers.persist import persist_notice

                persist_notice(
                    session_id,
                    "english",
                    body,
                    trigger="reply",
                    platform_message_id=str(msg_id) if msg_id else None,
                    cfg=cfg,
                    route_info=route_info,
                    extra_meta={
                        "detection_reason": (detection or {}).get("reason"),
                    },
                )
            except Exception:
                logger.debug("english_explainer persist failed", exc_info=True)
    except Exception:
        logger.debug("english_explainer background failed", exc_info=True)


def maybe_explain_english_reply(response_text: str, **kwargs):
    """Test/helper entry: run transform hook body (always returns None)."""
    return _on_transform_llm_output(response_text, **kwargs)
