"""[owner] C05 / C06 / T2-9: API Server 扩展模块（从 gateway/platforms/api_server.py 抽离）.

将 370 行飞书多 profile 传输路由（`/v1/feishu/inbound`、`/v1/feishu/card-actions`）与
LDAP 身份鉴权/反向代理（`/v1/ldap/identity/{identity}/access` + middleware）全部收口在
``owner/`` 内，官方 ``api_server.py`` 仅保留极薄委托。
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# [owner] B37: 只缓存成功导入的对象，不缓存瞬时 ImportError / AttributeError。
_owner_lazy: dict[str, Any] = {}


def owner_import(module: str, name: str) -> Any:
    key = f"{module}.{name}"
    if key in _owner_lazy:
        return _owner_lazy[key]
    try:
        obj = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError):
        return None
    _owner_lazy[key] = obj
    return obj


def _inbound_profile_rejection(body: Any) -> Optional[str]:
    verifier = owner_import("owner.feishu.profile_routing", "verify_inbound_target_profile")
    if verifier is None:
        return None
    try:
        return verifier(body)
    except Exception as exc:
        logger.warning("[API] target-profile verification failed (%s); accepting", exc)
        return None


def _profile_mismatch_response(web: Any, openai_error: Any, reason: str) -> Any:
    return web.json_response(openai_error(reason, code="profile_mismatch"), status=409)


def _send_only_rejection(web: Any, openai_error: Any, adapter: Any, doorway: str) -> Optional[Any]:
    verdict: Optional[tuple[str, str]] = None
    checker = owner_import("owner.feishu.profile_routing", "send_only_gate_rejection")
    if checker is not None:
        try:
            verdict = checker(adapter, doorway)
        except Exception as exc:
            logger.warning("[API] send_only gate check failed (%s); denying closed", exc)
            verdict = (f"{doorway}_not_send_only", "send_only gate check failed")
    elif getattr(adapter, "_connection_mode", "") != "send_only":
        verdict = (f"{doorway}_not_send_only", "send_only gate unavailable")
    if verdict is None:
        return None
    code, message = verdict
    return web.json_response(openai_error(message, code=code), status=403)


async def _identity_gate_rejection(web: Any, openai_error: Any, identity: str, request: Any) -> Optional[Any]:
    fn = owner_import("owner.gateway.identity_routing", "identity_gate_rejection")
    if fn is None:
        return None
    try:
        return await fn(identity, request, web=web, openai_error=openai_error)
    except Exception as exc:
        logger.error("[API] identity gate rejection helper failed (%s); denying closed", exc)
        return web.json_response(
            openai_error(
                "LDAP backend unavailable; identity could not be verified",
                code="ldap_backend_unavailable",
            ),
            status=503,
        )


def make_identity_routing_middleware(*, web: Any, openai_error: Any) -> Any:
    """C06: identity auth gate + reverse-proxy middleware."""
    factory = owner_import("owner.gateway.identity_routing", "make_identity_routing_middleware")
    if factory is None:
        @web.middleware
        async def _noop(request, handler):
            return await handler(request)

        return _noop

    async def _gate_rejection(identity: str, request: Any) -> Any:
        return await _identity_gate_rejection(web, openai_error, identity, request)

    return factory(
        web=web,
        owner_import=owner_import,
        gate_rejection=_gate_rejection,
        logger_=logger,
    )


async def handle_ldap_identity_access(
    api_adapter: Any, request: Any, *, web: Any, openai_error: Any,
) -> Any:
    """GET /v1/ldap/identity/{identity}/access — C06 read-only probe."""
    handler = owner_import("owner.gateway.identity_routing", "handle_ldap_identity_access")
    if handler is None:
        return web.json_response(
            openai_error(
                "Identity routing module unavailable on this gateway",
                code="gateway_unavailable",
            ),
            status=503,
        )
    return await handler(
        request,
        web=web,
        check_auth=api_adapter._check_auth,
        owner_import=owner_import,
        logger_=logger,
    )


async def handle_feishu_inbound(
    api_adapter: Any, request: Any, *, web: Any, openai_error: Any,
) -> Any:
    """POST /v1/feishu/inbound — C05 multi-profile routing transport."""
    auth_err = api_adapter._check_auth(request)
    if auth_err:
        return auth_err
    body, err = await api_adapter._read_json_body(request)
    if err:
        return err

    mismatch = _inbound_profile_rejection(body)
    if mismatch:
        return _profile_mismatch_response(web, openai_error, mismatch)

    schema_version = body.get("schema_version", 0)
    if schema_version not in (0, 1):
        return web.json_response(
            openai_error(
                f"Unsupported Feishu inbound schema_version: {schema_version}",
                code="unsupported_schema_version",
            ),
            status=400,
        )

    text_body = body.get("text") or body.get("input") or ""
    open_id = str(body.get("open_id") or "").strip()
    chat_id = str(body.get("chat_id") or "").strip()
    chat_type = str(body.get("chat_type") or "p2p").strip()
    message_id = body.get("message_id") or None
    media_expected = bool(body.get("media_expected", False))

    if (not text_body or not str(text_body).strip()) and not media_expected:
        return web.json_response(
            openai_error("text is required", code="invalid_request"), status=400
        )
    if not open_id and not chat_id:
        return web.json_response(
            openai_error("open_id or chat_id is required", code="invalid_request"),
            status=400,
        )

    get_adapter = owner_import("owner.feishu.profile_routing", "_get_inprocess_feishu_adapter")
    adapter = get_adapter() if get_adapter is not None else None
    if adapter is None or not hasattr(adapter, "build_forwarded_inbound_event"):
        logger.warning("[api_server] /v1/feishu/inbound: no Feishu adapter in this container")
        return web.json_response(
            openai_error("Feishu adapter unavailable", code="feishu_unavailable"),
            status=503,
        )

    send_only_err = _send_only_rejection(web, openai_error, adapter, "inbound")
    if send_only_err is not None:
        return send_only_err

    forwarded_kwargs = {
        "text": str(text_body),
        "open_id": open_id,
        "chat_id": chat_id,
        "chat_type": chat_type,
        "message_id": str(message_id) if message_id else None,
        "message_type": str(body.get("message_type") or "text"),
        "user_id": str(body.get("user_id") or "").strip(),
        "union_id": str(body.get("union_id") or "").strip(),
        "is_bot": bool(body.get("is_bot", False)),
        "thread_id": str(body.get("thread_id") or "").strip() or None,
        "reply_to_message_id": (
            str(body.get("reply_to_message_id") or "").strip() or None
        ),
        "reply_to_text": body.get("reply_to_text"),
        "raw_message_type": str(body.get("raw_message_type") or ""),
        "raw_content": str(body.get("raw_content") or ""),
        "media_expected": media_expected,
    }

    admission_budget = 12.0
    try:
        event = await asyncio.wait_for(
            adapter.build_forwarded_inbound_event(**forwarded_kwargs, defer_media=True),
            timeout=admission_budget,
        )
    except TimeoutError:
        logger.warning(
            "[api_server] feishu inbound admission exceeded %.0fs budget (message_id=%s)",
            admission_budget,
            message_id,
        )
        event = None
    except Exception as exc:
        logger.warning(
            "[api_server] /v1/feishu/inbound admission failed: %s", exc, exc_info=True
        )
        event = None

    if event is None:
        return web.json_response(
            openai_error(
                "Feishu inbound admission failed",
                code="feishu_inbound_admission_failed",
            ),
            status=503,
        )

    async def _dispatch_admitted() -> None:
        dispatch_event = event
        if media_expected:
            try:
                hydrated = await asyncio.wait_for(
                    adapter.build_forwarded_inbound_event(**forwarded_kwargs),
                    timeout=90.0,
                )
                if hydrated is not None:
                    dispatch_event = hydrated
            except Exception:
                logger.warning(
                    "[api_server] feishu inbound media rehydration failed after ack (message_id=%s)",
                    message_id,
                    exc_info=True,
                )
                if not str(text_body).strip():
                    return
        await adapter._dispatch_inbound_event(dispatch_event)

    task = asyncio.create_task(_dispatch_admitted())
    api_adapter._track_background_task(task)

    def _finish_forwarded_inbound(done_task: asyncio.Task) -> None:
        if done_task.cancelled():
            return
        try:
            exc = done_task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            logger.error(
                "[api_server] forwarded Feishu inbound task failed after admission (message_id=%s): %s",
                message_id or "unknown",
                exc,
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    task.add_done_callback(_finish_forwarded_inbound)
    return web.json_response(
        {
            "accepted": True,
            "schema_version": schema_version or 1,
            "message_id": str(message_id) if message_id else None,
        },
        status=202,
    )


async def handle_feishu_card_action(
    api_adapter: Any, request: Any, *, web: Any, openai_error: Any,
) -> Any:
    """POST /v1/feishu/card-actions — C05 card-action transport."""
    auth_err = api_adapter._check_auth(request)
    if auth_err:
        return auth_err
    body, err = await api_adapter._read_json_body(request)
    if err:
        return err

    mismatch = _inbound_profile_rejection(body)
    if mismatch:
        return _profile_mismatch_response(web, openai_error, mismatch)

    get_adapter = owner_import("owner.feishu.profile_routing", "_get_inprocess_feishu_adapter")
    adapter = get_adapter() if get_adapter is not None else None
    if adapter is None or not hasattr(adapter, "_dispatch_card_action"):
        logger.warning("[api_server] /v1/feishu/card-actions: no Feishu adapter in this container")
        return web.json_response(
            openai_error("Feishu adapter unavailable", code="feishu_unavailable"),
            status=503,
        )

    send_only_err = _send_only_rejection(web, openai_error, adapter, "card_action")
    if send_only_err is not None:
        return send_only_err

    handle_payload = owner_import("owner.feishu.profile_routing", "handle_card_action_payload")
    handle = owner_import("owner.feishu.profile_routing", "handle_card_action_request")
    try:
        if handle_payload is not None:
            payload = handle_payload(adapter, body)
        else:
            card = handle(adapter, body) if handle is not None else None
            payload = {"card": card}
    except Exception:
        logger.warning("[api_server] /v1/feishu/card-actions dispatch failed", exc_info=True)
        return web.json_response({"card": None}, status=200)
    return web.json_response(payload, status=200)
