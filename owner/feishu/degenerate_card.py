"""[owner] C14/P3 — 生成退化告警的飞书交互卡（重试 / 换模型 / 知道了）。

链路
----
stream_guard 命中 → ``agent._emit_warning(DegenerateNotice)`` → 网关
``run_turn_progress.py::_status_callback_sync`` 的 owner 分支（薄胶水）调
``try_degenerate_card_bridge``：飞书 + 开关开启时，把纯文本告警升级为
v2 交互卡；卡片经 ``send_card_via_rest`` 在**独立 daemon 线程 + asyncio.run**
投递（REST 是同步 requests，不能上事件循环 —— 与 resume/queue 卡片同法）。
失败降级：卡片没发出去 → 回落官方纯文本告警（``runner._schedule`` 线程安全
跳回网关循环），保证「告警必达」与 v2→v1→纯文本降级链一致。

三个按钮
--------
- ``重试``：合成 ``/retry`` 命令事件走 ``_handle_message_with_guards``，
  复用 session 级 rewind+admission 原子机制（重发上一条用户提问、删掉
  退化回复、防陈旧重写）。不存用户原文 —— /retry 自己读 transcript。
- ``换模型``：拉 /providers 的模型清单，发 model_picker（带
  ``retry_after=True`` 旗标）；confirm 后会话级切换 + 自动 /retry。
- ``知道了``：冻结卡片（去掉按钮，防止二次点击重发）。

权限：clicker == 卡片归属者（与 resume 卡同型的 IDOR 防护）。
递归防护：桥接点位于 ``automatic_notices_allowed`` 检查之后（bot-authored
消息不会出卡）。``suppress_warning_notifications`` **不约束**本卡（用户
拍板：卡片是操作入口而非纯告警）；CLI / 其它平台照旧纯文本。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Optional

logger = logging.getLogger(__name__)

# overlay.yaml → owner.feishu.degenerate_card（缺省 fail-open 开启）
DEFAULTS: dict = {
    "enabled": True,
}


def _config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        from owner.patch_config import load_patch_config

        patch = (load_patch_config() or {}).get("feishu", {}).get("degenerate_card")
        if isinstance(patch, dict):
            for key, value in patch.items():
                if key in cfg:
                    cfg[key] = value
    except Exception:
        logger.debug("degenerate_card: overlay config load failed", exc_info=True)
    return cfg


# ---------------------------------------------------------------------------
# 卡片构建
# ---------------------------------------------------------------------------
def build_degenerate_card(
    text: str,
    payload: dict[str, Any],
    *,
    session_key: str = "",
    source_dict: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """构建退化告警交互卡（v2 schema，与 resume/model_picker 同族）。

    正文 markdown 直接复用守卫的告警文本（含判定信号与窗口数据）；
    按钮三枚一行：重试（primary）/ 换模型 / 知道了。
    """
    def _btn(action: str, label: str, btn_type: str) -> dict[str, Any]:
        return {
            "tag": "button",
            "text": {"tag": "plain_text", "content": label},
            "type": btn_type,
            "value": {
                "hermes_action": action,
                "session_key": session_key,
                "turn_id": str(payload.get("turn_id") or ""),
                "model": str(payload.get("model") or ""),
                "source_dict": source_dict or {},
            },
        }

    buttons = [
        _btn("degenerate_retry", "重试", "primary"),
        _btn("degenerate_switch_model", "换模型", "default"),
        _btn("degenerate_dismiss", "知道了", "default"),
    ]
    row = {
        "tag": "column_set",
        "horizontal_align": "left",
        "columns": [
            {"tag": "column", "width": "weighted", "weight": 1, "elements": [b]}
            for b in buttons
        ],
    }
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {
                "content": "💡 生成退化已处置",
                "tag": "plain_text",
            },
            "template": "orange",
        },
        "body": {"elements": [
            {"tag": "markdown", "content": text},
            {"tag": "hr"},
            row,
        ]},
    }


def build_done_card(action: str, *, model: str = "", user_name: str = "") -> dict[str, Any]:
    """点击后的冻结卡：无按钮，防二次点击重复分发（resume 卡同型）。"""
    if action == "degenerate_retry":
        title = "🔄 已发起重试"
        body = (
            f"由 {user_name or '用户'} 发起。\n\n正在重发上一条提问"
            "（复用 /retry 的会话级回绕），新回复稍后送达。"
        )
    elif action == "degenerate_switch_model":
        title = "🎛 请选择新模型"
        body = (
            f"由 {user_name or '用户'} 发起。\n\n模型选择卡已发出："
            "选择后将**仅对当前会话**切换模型，并自动重试上一条提问。"
            + (f"\n\n上一轮模型: **{model}**" if model else "")
        )
    else:  # dismiss
        title = "💡 已知悉"
        body = "本条告警已确认，感谢反馈。"
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {"title": {"content": title, "tag": "plain_text"}, "template": "green"},
        "body": {"elements": [{"tag": "markdown", "content": body}]},
    }


def build_failed_card(reason: str, *, model: str = "", detail: str = "") -> dict[str, Any]:
    """冻结失败卡（与 C12 queue / C04 approval / C27 resume 的 fail 家族对齐）。"""
    title_map = {
        "missing_source": "💡 重试失败",
        "unauthorized": "💡 无权操作该卡片",
        "loop_closed": "💡 提交失败",
        "submit_failed": "💡 提交失败",
        "providers_unavailable": "💡 模型清单获取失败",
        "picker_failed": "💡 模型选择卡发送失败",
    }
    body_map = {
        "missing_source": (
            "卡片回调缺少会话来源信息，已忽略本次点击。\n"
            "可直接发送 `/retry` 重发上一条提问。"
        ),
        "unauthorized": (
            "只有收到本告警的用户可以操作该卡片。\n"
            "如需重试，请自己发送 `/retry`。"
        ),
        "loop_closed": (
            "当前事件循环不可用，无法调度操作。\n"
            "请稍后重试，或直接发送 `/retry`。"
        ),
        "submit_failed": (
            "未能把操作排入处理队列。\n"
            "请重试，或直接发送 `/retry`。"
        ),
        "providers_unavailable": (
            "未能获取可用模型清单。\n"
            "可发送 `/providers` 查看并 `/model <名称>` 手动切换，再 `/retry`。"
        ),
        "picker_failed": (
            "模型选择卡发送失败。\n"
            "可发送 `/providers` 重试选择，或直接 `/retry`。"
        ),
    }
    header = title_map.get(reason, "💡 操作失败")
    body = detail.strip() if detail and detail.strip() else body_map.get(
        reason, "操作失败，请直接发送 `/retry`。"
    )
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {"title": {"content": header, "tag": "plain_text"}, "template": "orange"},
        "body": {"elements": [{"tag": "markdown", "content": body}]},
    }


# ---------------------------------------------------------------------------
# 网关侧桥接（_status_callback_sync 的 owner 分支）
# ---------------------------------------------------------------------------
def try_degenerate_card_bridge(runner: Any, ctx: Any, event_type: str, message: Any) -> bool:
    """飞书平台时把 ``DegenerateNotice`` 升级为交互卡。

    放在官方 ``_status_callback_sync`` 的 mute / ``_status_live`` /
    ``automatic_notices_allowed`` 三道门之后调用；返回 ``True`` 表示已接管
    （卡片线程已派出，失败时线程内回落纯文本），``False`` 表示未接管、
    官方纯文本路径照常执行（非飞书 / 未命中 / 开关关闭 / owner 缺失）。
    """
    try:
        if not _config().get("enabled", True):
            return False
        from owner.stream_guard import DegenerateNotice

        if not isinstance(message, DegenerateNotice):
            return False

        from owner.plugin_bridge import feishu_platform

        if getattr(getattr(ctx, "source", None), "platform", None) != feishu_platform():
            return False
        adapter = getattr(ctx, "_status_adapter", None)
        chat_id = str(getattr(ctx, "_status_chat_id", "") or "")
        if adapter is None or not chat_id:
            return False

        payload = getattr(message, "payload", None)
        if not isinstance(payload, dict):
            payload = {}
        source_dict: dict = {}
        try:
            source_dict = dict(ctx.source.to_dict() or {})
        except Exception:
            logger.debug("degenerate_card: source_dict snapshot failed", exc_info=True)
        session_key = str(getattr(ctx, "session_key", "") or "")

        card = build_degenerate_card(str(message), payload, session_key=session_key, source_dict=source_dict)
        metadata = dict(getattr(ctx, "_status_thread_metadata", None) or {})
        # send_card_via_rest 依赖 chat_type/open_id 解析 receive_id（v3 兼容租户 user_id + oc_* chat_id）
        from owner.feishu.sender_name_helpers import pick_feishu_open_id

        chat_type = getattr(ctx.source, "chat_type", None)
        if chat_type:
            metadata["chat_type"] = chat_type
        open_id = (
            pick_feishu_open_id(
                metadata.get("open_id"),
                metadata.get("sender_open_id"),
                getattr(ctx.source, "user_id", None),
                getattr(ctx.source, "user_id_alt", None),
            )
            or getattr(ctx.source, "user_id", None)
            or getattr(ctx.source, "user_id_alt", None)
        )
        if open_id:
            metadata["open_id"] = open_id

        _spawn_delivery(_deliver(adapter, runner, chat_id, card, metadata, str(message)))
        return True
    except Exception:
        logger.debug("degenerate_card bridge failed", exc_info=True)
        return False


def _spawn_delivery(coro: Any) -> None:
    """daemon 线程 + asyncio.run：REST 卡片发送是同步 requests，不上事件循环。"""
    t = threading.Thread(target=_run_coro, args=(coro,), daemon=True, name="feishu-degenerate-card")
    t.start()


def _run_coro(coro: Any) -> None:  # pragma: no cover - trivial thread wrapper
    try:
        asyncio.run(coro)
    except Exception:
        logger.debug("degenerate_card delivery failed", exc_info=True)


async def _deliver(adapter: Any, runner: Any, chat_id: str, card: dict,
                   metadata: dict, text_fallback: str) -> None:
    """投递卡片；失败回落纯文本告警（经 ``runner._schedule`` 线程安全跳回网关循环）。"""
    from owner.feishu.card_sender import send_card_via_rest

    error = ""
    try:
        result = await send_card_via_rest(adapter, chat_id, card, metadata)
        if result.success:
            logger.info(
                "[Feishu card] degenerate card sent OK chat_id=%s message_id=%s",
                chat_id, getattr(result, "message_id", None) or "(none)",
            )
            return
        error = str(getattr(result, "error", "") or "unknown")
    except Exception as exc:
        error = str(exc)
    # 降级链末端：卡片失败 → 纯文本告警必达
    logger.warning("[Feishu card] degenerate card failed (%s); plain-text fallback", error)
    try:
        runner._schedule(
            adapter.send(chat_id=chat_id, content=text_fallback, metadata=metadata),
            "degenerate card fallback send error",
        )
    except Exception:
        logger.debug("degenerate_card plain-text fallback failed", exc_info=True)


# ---------------------------------------------------------------------------
# 点击处理（card_action.py 分派）
# ---------------------------------------------------------------------------
def handle_degenerate_card_action(
    *,
    adapter: Any,
    event: Any,
    action_value: dict[str, Any],
    loop: Any,
) -> Any:
    """退化告警卡的点击处理：重试 / 换模型 / 知道了。

    返回冻结 CallBack 卡（done / failed）。点击即冻结，双击不会重发 ——
    真正的 /retry 与模型选择卡经适配器循环异步送达。
    """
    action = str((action_value or {}).get("hermes_action") or "")
    source_dict = (action_value or {}).get("source_dict") or {}
    model = str((action_value or {}).get("model") or "")
    if not isinstance(source_dict, dict) or not source_dict.get("chat_id"):
        logger.warning(
            "[Feishu] degenerate card callback missing source_dict, dropping (value=%r)",
            action_value,
        )
        return adapter._card_response(build_failed_card("missing_source", model=model))

    try:
        from gateway.session import SessionSource

        source = SessionSource.from_dict(source_dict)
    except Exception as exc:
        logger.warning("[Feishu] degenerate card failed to rebuild SessionSource: %s", exc)
        return adapter._card_response(
            build_failed_card("missing_source", model=model, detail=f"无法还原会话来源：{exc}")
        )

    # [owner] IDOR 防护：重试会回绕会话状态，clicker 必须是卡片归属者（兼容 v3 三层飞书 ID）
    from owner.feishu.sender_name_helpers import event_operator_ids, source_owner_ids

    operator = getattr(event, "operator", None)
    operator_id = str(getattr(operator, "open_id", "") or "")
    operator_ids = event_operator_ids(event)
    owner_ids = source_owner_ids(source, source_dict.get("user_id"), source_dict.get("user_id_alt"))
    if operator_ids and (not owner_ids or not (operator_ids & owner_ids)):
        logger.warning(
            "[owner] degenerate card action rejected: operator %s not in source owner %s",
            sorted(operator_ids),
            sorted(owner_ids),
        )
        return adapter._card_response(build_failed_card("unauthorized", model=model))

    try:
        from owner.feishu.sender_name_helpers import operator_display_name

        user_name = operator_display_name(adapter, operator_id)
    except Exception:
        user_name = operator_id or "用户"

    if action == "degenerate_dismiss":
        return adapter._card_response(build_done_card(action, model=model, user_name=user_name))

    if not adapter._loop_accepts_callbacks(loop):
        logger.warning("[Feishu] degenerate card callback: loop not accepting work")
        return adapter._card_response(build_failed_card("loop_closed", model=model))

    if action == "degenerate_retry":
        return _submit_retry(adapter, loop, source, model=model, user_name=user_name)
    if action == "degenerate_switch_model":
        return _submit_switch_model(adapter, loop, source, model=model, user_name=user_name)
    # 未知动作：按提交失败处理，给出 /retry 手动路径
    return adapter._card_response(build_failed_card("submit_failed", model=model))


def _submit_retry(adapter: Any, loop: Any, source: Any, *, model: str, user_name: str) -> Any:
    """合成 ``/retry`` 命令事件（复用 session 级 rewind+admission 原子重发）。"""

    async def _dispatch() -> None:
        try:
            from datetime import datetime
            from gateway.platforms.base import MessageEvent, MessageType

            synthetic_event = MessageEvent(
                text="/retry",
                message_type=MessageType.COMMAND,
                source=source,
                raw_message=None,
                message_id="",  # synthetic, not a real Feishu message
                timestamp=datetime.now(),
            )
            await adapter._handle_message_with_guards(synthetic_event)
        except Exception as exc:
            logger.warning("[Feishu] degenerate card /retry dispatch failed: %s", exc)

    coro = _dispatch()
    if not adapter._submit_on_loop(loop, coro):
        logger.warning("[Feishu] degenerate card retry: _submit_on_loop failed")
        try:
            coro.close()
        except Exception:
            pass
        return adapter._card_response(build_failed_card("submit_failed", model=model))
    return adapter._card_response(build_done_card("degenerate_retry", model=model, user_name=user_name))


def _submit_switch_model(adapter: Any, loop: Any, source: Any, *, model: str, user_name: str) -> Any:
    """拉模型清单并发 model_picker（retry_after=True：会话级切换 + 自动重试）。"""

    async def _dispatch() -> None:
        try:
            from owner.commands.providers import _load_provider_rows

            rows = await asyncio.to_thread(_load_provider_rows)
            if not rows:
                logger.warning("[Feishu] degenerate card switch-model: no providers")
                await adapter.send(
                    chat_id=source.chat_id,
                    content="💡 未获取到可用模型清单，可发送 /providers 查看后 /model <名称> 切换，再 /retry。",
                )
                return
            from owner.feishu.model_picker import send_model_picker_card
            from owner.feishu.sender_name_helpers import pick_feishu_open_id

            metadata = {"chat_type": source.chat_type}
            real_open_id = pick_feishu_open_id(source.user_id, source.user_id_alt)
            if real_open_id:
                metadata["open_id"] = real_open_id
            elif source.user_id:
                metadata["open_id"] = source.user_id
            elif source.user_id_alt:
                metadata["open_id"] = source.user_id_alt
            await send_model_picker_card(
                adapter, chat_id=source.chat_id, providers=rows, source=source,
                metadata=metadata, retry_after=True,
            )
        except Exception as exc:
            logger.warning("[Feishu] degenerate card switch-model dispatch failed: %s", exc)

    coro = _dispatch()
    if not adapter._submit_on_loop(loop, coro):
        logger.warning("[Feishu] degenerate card switch-model: _submit_on_loop failed")
        try:
            coro.close()
        except Exception:
            pass
        return adapter._card_response(build_failed_card("submit_failed", model=model))
    return adapter._card_response(
        build_done_card("degenerate_switch_model", model=model, user_name=user_name)
    )


def dispatch_degenerate_card_action(
    adapter: Any,
    *,
    event: Any,
    action_value: dict[str, Any],
    loop: Any,
) -> Any:
    """Trace then delegate（与 model_picker / resume / queue 卡的 dispatch_* 壳同名同型）。"""
    action = action_value.get("hermes_action") if isinstance(action_value, dict) else None
    logger.info("[Feishu card] degenerate action action=%s", action)
    return handle_degenerate_card_action(
        adapter=adapter,
        event=event,
        action_value=action_value,
        loop=loop,
    )
