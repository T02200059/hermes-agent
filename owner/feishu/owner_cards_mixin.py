"""[owner] A1-4: 飞书插件适配器的 owner 卡片/状态混合类（OwnerCardsMixin）.

按 Gate 2.0 结论的**机制 A** 使用：``OwnerFeishuAdapter(OwnerCardsMixin,
FeishuAdapter)`` 动态子类 + 替换 ``platform_registry`` 的 ``adapter_factory``，
不改插件文件。

覆盖 9 类卡片与路由：
- 审批 / auto-card / notice / clarify：入口仍由插件 mixin 与 owner 模块实现，
  owner 只接管 ``_on_card_action_trigger`` 的分发顺序（JSON 值归一化、form_value
  合并、profile routing、owner 分支表），未命中再回落到插件路由表。
- 队列状态卡（``hermes_queue_card``）、/resume 卡（``hermes_action: resume_select``）、
  /providers 模型选择卡（``hermes_model_picker``）、guide 卡（``hermes_feishu_guide``）：
  发送入口 + 回调 handler 均由本 mixin 暴露（薄委托到 owner.feishu.* 各模块）。
- bot menu：``_on_bot_menu_event`` 入口，并在 ``_build_event_handler`` 里通过
  构建器代理补挂 ``register_p2_application_bot_menu_v6``（SDK 无该 API 时跳过）。
- DP1：``_resolve_channel_prompt`` 恒返回 ``None``，维持频道级 channel_prompts 关闭。
- C12-at-all（方案 B）：覆写 ``_mentions_self`` 与 ``_admit``，受 ``overlay.yaml`` 中
  ``feishu.ignore_at_all``（默认 ``True``，热生效）控制；开启时任何群聊（含
  ``require_mention=False`` 免 @ 群/话题）只要消息包含 ``@_all`` 且未显式 @ 机器人，
  一律拒绝。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime
import json
import logging
import os
import threading
from types import SimpleNamespace
from typing import Any, Optional

logger = logging.getLogger(__name__)


class _OwnerBuilderProxy:
    """代理 SDK EventDispatcherHandler.builder()：链式 register 原样透传，
    ``build()`` 前补挂 owner 的 bot menu 事件；SDK 无对应注册方法则静默跳过。"""

    def __init__(self, builder: Any, adapter: Any) -> None:
        self._builder = builder
        self._adapter = adapter

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._builder, name)
        if not callable(attr):
            return attr

        def _call(*args: Any, **kwargs: Any) -> Any:
            result = attr(*args, **kwargs)
            return self if result is self._builder else result

        return _call

    def build(self) -> Any:
        register = getattr(self._builder, "register_p2_application_bot_menu_v6", None)
        if callable(register):
            try:
                register(self._adapter._on_bot_menu_event)
            except Exception:
                logger.debug("[Feishu] owner: register bot menu event failed", exc_info=True)
        return self._builder.build()


class OwnerCardsMixin:
    """挂在 ``FeishuAdapter`` 之前的 owner 混合类（机制 A 子类的第一基类）。"""

    # ── C13 approval explainer + C04 名称预热 / 审批卡回调（v2 in-tree adapter 挂点的 v3 替代）──
    async def _send_exec_approval_prompt(self, prompt: Any) -> Any:
        if not getattr(self, "_client", None):
            return await super()._send_exec_approval_prompt(prompt)
        try:
            from owner.feishu.approval import (
                pre_warm_sender_from_metadata,
                with_command_explanation,
            )

            pre_warm_sender_from_metadata(self, getattr(prompt, "metadata", None))
            prompt = await with_command_explanation(prompt)
        except Exception:
            logger.debug("[owner] approval explainer hook skipped", exc_info=True)
        return await super()._send_exec_approval_prompt(prompt)

    async def _send_interactive_card(
        self,
        chat_id: str,
        card: dict[str, Any],
        metadata: Optional[dict[str, Any]],
        failure_message: str,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """C05：插件原生交互卡（审批 / update / slash_confirm / multi_select clarify / choice_picker）
        直接走 ``_send_interactive_card -> _feishu_send_with_retry``，不经过 ``owner.send_card``；
        在 ``send_only`` 子容器发送前补打 ``hermes_profile`` 标签，使点击回调能由 Hub 转发回本容器。
        """
        try:
            from owner.feishu.card_sender import _maybe_tag_card_profile

            _maybe_tag_card_profile(self, card)
        except Exception:
            logger.debug("[Feishu] owner _send_interactive_card profile tag skipped", exc_info=True)
        return await super()._send_interactive_card(
            chat_id, card, metadata, failure_message, *args, **kwargs
        )

    def _handle_approval_card_action(
        self, *, event: Any, action_value: dict[str, Any], loop: Any
    ) -> Any:
        """C04/C13：重复点击已处理审批卡给 toast 反馈；其余授权与解析沿用插件基类。"""
        approval_id = action_value.get("approval_id")
        if approval_id is not None and not getattr(self, "_approval_state", {}).get(approval_id):
            try:
                from agent.i18n import t

                return self._card_toast(t("platform.feishu.approval.fail_already_handled_title"))
            except Exception:
                logger.debug("[Feishu] owner approval already-handled toast failed", exc_info=True)
        return super()._handle_approval_card_action(
            event=event, action_value=action_value, loop=loop
        )

    def _build_resolved_approval_card(
        self, *, choice: str, user_name: str, body: Optional[str] = None
    ) -> dict[str, Any]:
        """C04/C13：已解决卡片使用 owner 构建器，过滤原始 ``ou_xxx`` 并保留命令与解说正文。"""
        try:
            from owner.feishu.approval import build_resolved_card

            display = "" if str(user_name or "").startswith("ou_") else str(user_name or "")
            return build_resolved_card(
                decision=choice,
                user_name=display,
                body_text=body or "",
            )
        except Exception:
            logger.debug("[Feishu] owner build_resolved_card fallback to plugin", exc_info=True)
            return super()._build_resolved_approval_card(
                choice=choice, user_name=user_name, body=body
            )

    # ── SDL 事件处理器：bot menu 事件补挂 ────────────────────────────────
    def _build_event_handler(self) -> Any:
        try:
            from owner.plugin_bridge import plugin_module

            adapter_mod = plugin_module("feishu", "adapter")
            real = getattr(adapter_mod, "EventDispatcherHandler", None) if adapter_mod else None
            if real is None:
                return super()._build_event_handler()
            adapter = self

            class _EDHProxy:
                @staticmethod
                def builder(encrypt_key: str, verification_token: str) -> _OwnerBuilderProxy:
                    return _OwnerBuilderProxy(
                        real.builder(encrypt_key, verification_token), adapter
                    )

            adapter_mod.EventDispatcherHandler = _EDHProxy
            try:
                return super()._build_event_handler()
            finally:
                adapter_mod.EventDispatcherHandler = real
        except Exception:
            logger.debug("[Feishu] owner _build_event_handler proxy failed", exc_info=True)
            return super()._build_event_handler()

    def _on_bot_menu_event(self, data: Any) -> None:
        from owner.feishu.bot_menu import handle_bot_menu_event

        loop = getattr(self, "_loop", None)
        if loop is None:
            logger.warning("[Feishu] bot menu event but no event loop")
            return
        self._submit_on_loop(loop, handle_bot_menu_event(self, data))

    def _on_p2p_chat_entered(self, data: Any) -> None:
        """[owner] C11-bot-menu / C04：缓存 open_id → p2p_chat_id 并预热中文名。"""
        try:
            event = getattr(data, "event", None)
            chat_id = str(getattr(event, "chat_id", "") or "")
            operator_id = getattr(event, "operator_id", None)
            open_id = str(getattr(operator_id, "open_id", "") or "")
            if open_id and chat_id:
                store = self._user_store
                if store is not None:
                    if store.cache_p2p_chat_id(open_id, chat_id):
                        logger.debug("[Feishu] Cached p2p_chat_id for %s", open_id)
                    if not store.get_cached_name(open_id):
                        loop = getattr(self, "_loop", None)
                        if self._loop_accepts_callbacks(loop):
                            self._submit_on_loop(loop, self._resolve_sender_name_from_api(open_id))
            logger.debug("[Feishu] User entered P2P chat with bot")
        except Exception:
            logger.debug("[Feishu] owner _on_p2p_chat_entered failed", exc_info=True)
            try:
                return super()._on_p2p_chat_entered(data)
            except Exception:
                return None

    @property
    def _user_store(self):
        store = self.__dict__.get("_owner_user_store")
        if store is None:
            try:
                from hermes_constants import get_hermes_home
                from owner.feishu.user_store import FeishuUserStore

                store = FeishuUserStore(
                    cache_path=get_hermes_home() / "feishu_chat_id_cache.json"
                )
                self.__dict__["_owner_user_store"] = store
            except Exception:
                logger.debug("[Feishu] owner user_store init failed", exc_info=True)
                return None
        client = getattr(self, "_client", None)
        if client is not None and getattr(store, "_client", None) is not client:
            try:
                store.bind_client(client)
            except Exception:
                logger.debug("[Feishu] owner user_store lazy bind_client failed", exc_info=True)
        return store

    # ── C04：飞书中文名 24h 磁盘缓存 + platform_users 双写 ──────────────────
    def _get_cached_sender_name(self, sender_id: Optional[str]) -> Optional[str]:
        try:
            from owner.feishu.sender_name_helpers import get_cached_sender_name

            return get_cached_sender_name(self, sender_id)
        except Exception:
            logger.debug("[Feishu] owner _get_cached_sender_name fallback", exc_info=True)
            return super()._get_cached_sender_name(sender_id)

    async def _resolve_sender_name_from_api(
        self, sender_id: Optional[str], *, is_bot: bool = False, aliases: tuple[str, ...] = ()
    ) -> Optional[str]:
        try:
            _ = self._user_store
            from owner.feishu.sender_name_helpers import resolve_sender_name

            name = await resolve_sender_name(self, sender_id, is_bot=is_bot)
            if name:
                return name
        except Exception:
            logger.debug("[Feishu] owner _resolve_sender_name_from_api fallback", exc_info=True)
        return await super()._resolve_sender_name_from_api(
            sender_id, is_bot=is_bot, aliases=aliases
        )

    async def _process_inbound_message(
        self, *, data: Any, message: Any, sender_id: Any, chat_type: str,
        message_id: str, is_bot: bool = False,
    ) -> None:
        """C11-bot-menu / C04：私聊入站消息同步预热 ``open_id → p2p_chat_id`` 及三层 ID 映射。"""
        try:
            chat_id = str(getattr(message, "chat_id", "") or "").strip()
            open_id = str(getattr(sender_id, "open_id", "") or "").strip()
            user_id = str(getattr(sender_id, "user_id", "") or "").strip()
            union_id = str(getattr(sender_id, "union_id", "") or "").strip()
            if open_id:
                from owner.feishu.inbound_context import remember_feishu_open_id

                remember_feishu_open_id(open_id=open_id, user_id=user_id, union_id=union_id)
            if chat_type == "p2p" and chat_id and open_id:
                store = self._user_store
                if store is not None:
                    store.cache_p2p_chat_id(open_id, chat_id)
        except Exception:
            logger.debug("[Feishu] owner p2p_chat_id inbound warm failed", exc_info=True)
        return await super()._process_inbound_message(
            data=data,
            message=message,
            sender_id=sender_id,
            chat_type=chat_type,
            message_id=message_id,
            is_bot=is_bot,
        )

    @property
    def _bot_menu_dedup(self) -> dict:
        val = self.__dict__.get("_owner_bot_menu_dedup")
        if val is None:
            val = {}
            self.__dict__["_owner_bot_menu_dedup"] = val
        return val

    @_bot_menu_dedup.setter
    def _bot_menu_dedup(self, value: dict) -> None:
        self.__dict__["_owner_bot_menu_dedup"] = value

    @property
    def _bot_menu_event_ids(self) -> dict:
        val = self.__dict__.get("_owner_bot_menu_event_ids")
        if val is None:
            val = {}
            self.__dict__["_owner_bot_menu_event_ids"] = val
        return val

    @_bot_menu_event_ids.setter
    def _bot_menu_event_ids(self, value: dict) -> None:
        self.__dict__["_owner_bot_menu_event_ids"] = value

    @property
    def _bot_menu_dedup_lock(self) -> threading.Lock:
        val = self.__dict__.get("_owner_bot_menu_dedup_lock")
        if val is None:
            val = threading.Lock()
            self.__dict__["_owner_bot_menu_dedup_lock"] = val
        return val

    @_bot_menu_dedup_lock.setter
    def _bot_menu_dedup_lock(self, value: Any) -> None:
        self.__dict__["_owner_bot_menu_dedup_lock"] = value

    @property
    def _card_send_locks(self) -> OrderedDict:
        val = self.__dict__.get("_owner_card_send_locks")
        if val is None:
            val = OrderedDict()
            self.__dict__["_owner_card_send_locks"] = val
        return val

    @_card_send_locks.setter
    def _card_send_locks(self, value: OrderedDict) -> None:
        self.__dict__["_owner_card_send_locks"] = value

    @property
    def _model_picker_state(self) -> dict:
        val = self.__dict__.get("_owner_model_picker_state")
        if val is None:
            val = {}
            self.__dict__["_owner_model_picker_state"] = val
        return val

    @_model_picker_state.setter
    def _model_picker_state(self, value: dict) -> None:
        self.__dict__["_owner_model_picker_state"] = value

    def _resolve_source_chat_type(
        self, *, chat_info: dict[str, Any], event_chat_type: str
    ) -> str:
        """兼容新版飞书插件（已将 resolve_source_chat_type 抽到 cards.authz）。"""
        try:
            from owner.plugin_bridge import plugin_module

            cards_mod = plugin_module("feishu", "cards")
            fn = getattr(cards_mod, "resolve_source_chat_type", None) if cards_mod else None
            if callable(fn):
                return fn(chat_info=chat_info, event_chat_type=event_chat_type)
        except Exception:
            logger.debug("[Feishu] owner _resolve_source_chat_type delegate failed", exc_info=True)
        resolved = str((chat_info or {}).get("type") or "").strip().lower()
        if resolved in {"group", "forum"}:
            return resolved
        return "dm" if event_chat_type == "p2p" else "group"

    # ── DP1：关闭插件自带的 channel_prompts ──────────────────────────────
    def _resolve_channel_prompt(self, chat_id: str, parent_id: Optional[str] = None) -> Optional[str]:
        return None

    # ── C12-at-all（方案 B）：群聊忽略 @所有人（@_all）─────────────────────
    @staticmethod
    def _ignore_at_all_enabled() -> bool:
        """读取 overlay.yaml 中 ``feishu.ignore_at_all``（默认 True，热加载、fail-open）。"""
        try:
            from owner.patch_config import load_owner_config

            feishu_cfg = load_owner_config().get("feishu")
            if isinstance(feishu_cfg, dict) and "ignore_at_all" in feishu_cfg:
                val = feishu_cfg["ignore_at_all"]
                if isinstance(val, bool):
                    return val
                if isinstance(val, str):
                    low = val.strip().lower()
                    if low in {"false", "0", "no", "off"}:
                        return False
                    if low in {"true", "1", "yes", "on"}:
                        return True
                return bool(val)
        except Exception:
            pass
        return True

    @staticmethod
    def _message_has_at_all(message: Any) -> bool:
        """判断飞书入站消息是否包含 @所有人（文本/post 占位符 ``@_all`` 或 mentions key）。"""
        raw_content = getattr(message, "content", "") or ""
        if isinstance(raw_content, str) and "@_all" in raw_content:
            return True
        for mention in getattr(message, "mentions", None) or []:
            if str(getattr(mention, "key", "") or "") == "@_all":
                return True
        return False

    def _mentions_self(self, message: Any) -> bool:
        """C12-at-all：开启 ``ignore_at_all`` 时，不把 ``@_all`` 当作提到机器人。"""
        if not self._ignore_at_all_enabled():
            return super()._mentions_self(message)
        raw_content = getattr(message, "content", "") or ""
        mentions = [
            m
            for m in (getattr(message, "mentions", None) or [])
            if str(getattr(m, "key", "") or "") != "@_all"
        ]
        if mentions and self._message_mentions_bot(mentions):
            return True
        normalized = self._normalize(
            getattr(message, "message_type", "") or "",
            raw_content,
            getattr(message, "mentions", None),
        )
        return self._post_mentions_bot(normalized.mentions)

    def _admit(
        self,
        sender: Any,
        message: Any,
        *,
        require_mention: Optional[bool] = None,
    ) -> Optional[Any]:
        """C12-at-all（方案 B）：任何群聊（含 ``require_mention=False`` 免 @ 群/话题），
        只要消息包含 ``@_all`` 且未显式 @ 机器人，一律拒绝。"""
        reason = super()._admit(sender, message, require_mention=require_mention)
        if reason is not None:
            return reason
        is_group = getattr(message, "chat_type", "p2p") != "p2p"
        if (
            is_group
            and self._ignore_at_all_enabled()
            and self._message_has_at_all(message)
            and not self._mentions_self(message)
        ):
            return "at_all_ignored"
        return None

    # ── 卡片发送入口（薄委托到 owner.feishu.*）───────────────────────────
    async def send_card(
        self, *, chat_id: str, card: dict[str, Any], metadata: Optional[dict[str, Any]] = None,
    ) -> Any:
        from owner.feishu.card_sender import send_card as _owner_send_card

        return await _owner_send_card(self, chat_id=chat_id, card=card, metadata=metadata)

    def _get_card_send_lock(self, chat_id: str) -> asyncio.Lock:
        from owner.feishu.card_sender import get_card_send_lock

        return get_card_send_lock(self, chat_id)

    async def send_model_picker_card(
        self, chat_id: str, providers: list, source: Any,
        metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        from owner.feishu.model_picker import send_model_picker_card as _owner_send

        return await _owner_send(
            self, chat_id=chat_id, providers=providers, source=source, metadata=metadata
        )

    def _handle_model_picker_action(
        self, *, event: Any, action_value: dict[str, Any], loop: Any,
    ) -> Any:
        from owner.feishu.model_picker import dispatch_model_picker_action

        return dispatch_model_picker_action(self, event=event, action_value=action_value, loop=loop)

    async def send_resume_card(
        self, chat_id: str, header_text: str, sessions: list, session_key: str,
        source_dict: Optional[dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        allow_all: bool = False,
    ) -> Any:
        from owner.feishu.resume_card import send_resume_card as _owner_send

        return await _owner_send(
            adapter=self, chat_id=chat_id, header_text=header_text, sessions=sessions,
            session_key=session_key, source_dict=source_dict, metadata=metadata,
            allow_all=allow_all,
        )

    def _handle_resume_card_action(
        self, *, event: Any, action_value: dict[str, Any], loop: Any,
    ) -> Any:
        from owner.feishu.resume_card import dispatch_resume_card_action

        return dispatch_resume_card_action(self, event=event, action_value=action_value, loop=loop)

    async def send_guide_card(
        self, chat_id: str, source: Any, metadata: Optional[dict[str, Any]] = None,
    ) -> None:
        from owner.feishu.steer_card import send_guide_card as _owner_send

        return await _owner_send(self, chat_id=chat_id, source=source, metadata=metadata)

    def _handle_guide_card_action(
        self, *, event: Any, action_value: dict[str, Any], loop: Any,
    ) -> Any:
        from owner.feishu.steer_card import dispatch_guide_card_action

        return dispatch_guide_card_action(self, event=event, action_value=action_value, loop=loop)

    async def send_queue_status_card(
        self, *, chat_id: str, user_input: str, user_name: str, queue_token: str,
        depth: int = 0, source: Any = None, metadata: Optional[dict[str, Any]] = None,
    ) -> Any:
        from owner.feishu.queue_card import send_queue_status_card as _owner_send

        return await _owner_send(
            self, chat_id=chat_id, user_input=user_input, user_name=user_name,
            queue_token=queue_token, depth=depth, source=source, metadata=metadata,
        )

    def _handle_queue_card_action(
        self, *, event: Any, action_value: dict[str, Any], loop: Any,
    ) -> Any:
        from owner.feishu.queue_card import dispatch_queue_card_action

        return dispatch_queue_card_action(self, event=event, action_value=action_value, loop=loop)

    # ── Clarify 三态表单卡（方案 B：单选走 owner 三态，开放式/multi_select 回落插件）──
    async def send_clarify(
        self,
        chat_id: str,
        question: str,
        choices: Optional[list],
        clarify_id: str,
        session_key: str,
        metadata: Optional[dict[str, Any]] = None,
    ) -> Any:
        if not choices:
            return await super().send_clarify(
                chat_id=chat_id,
                question=question,
                choices=choices,
                clarify_id=clarify_id,
                session_key=session_key,
                metadata=metadata,
            )
        try:
            from approval.clarify_gateway import get_pending

            entry = get_pending(clarify_id)
            if entry is not None and getattr(entry, "multi_select", False):
                return await super().send_clarify(
                    chat_id=chat_id,
                    question=question,
                    choices=choices,
                    clarify_id=clarify_id,
                    session_key=session_key,
                    metadata=metadata,
                )
        except Exception:
            logger.debug("[Feishu] owner send_clarify multi_select probe failed", exc_info=True)
        from owner.feishu.clarify_card import send_clarify as _owner_send_clarify

        return await _owner_send_clarify(
            self,
            chat_id=chat_id,
            question=question,
            choices=choices,
            clarify_id=clarify_id,
            session_key=session_key,
            metadata=metadata,
        )

    async def retire_clarify_card(self, clarify_id: str, notice: str) -> None:
        state = getattr(self, "_clarify_state", {}).get(clarify_id)
        if isinstance(state, dict) and "choices" in state:
            from owner.feishu.clarify_card import retire_clarify_card as _owner_retire

            await _owner_retire(self, clarify_id, notice)
            return
        await super().retire_clarify_card(clarify_id, notice)

    def _handle_clarify_card_action(
        self, *, event: Any, action_value: dict[str, Any], loop: Any,
    ) -> Any:
        if isinstance(action_value, dict) and action_value.get("hermes_clarify_action"):
            return super()._handle_clarify_card_action(
                event=event, action_value=action_value, loop=loop,
            )
        from owner.feishu.clarify_card import handle_clarify_card_action as _owner_handle

        return _owner_handle(self, event=event, action_value=action_value, loop=loop)

    # ── 卡片回调分发（覆盖插件版本）─────────────────────────────────────
    def _on_card_action_trigger(self, data: Any) -> Any:
        """同步 SDK 卡片回调：归一化 action.value（含 JSON 串 / form_value）后
        先走 owner 分支表，未命中再回落插件路由表 / 合成事件命令。"""
        loop = getattr(self, "_loop", None)
        if not self._loop_accepts_callbacks(loop):
            logger.warning("[Feishu] Dropping card action before adapter loop is ready")
            return self._card_response()
        event = getattr(data, "event", None)
        action = getattr(event, "action", None)
        action_value_raw = getattr(action, "value", {}) or {}
        try:
            from owner.feishu.card_action import normalise_card_action_value

            action_value = normalise_card_action_value(action_value_raw)
        except Exception:
            action_value = action_value_raw if isinstance(action_value_raw, dict) else {}
        form_value = getattr(action, "form_value", None)
        if isinstance(form_value, str) and form_value.strip():
            try:
                parsed_fv = json.loads(form_value)
                if isinstance(parsed_fv, dict):
                    form_value = parsed_fv
            except Exception:
                pass
        if form_value and isinstance(action_value, dict):
            action_value = dict(action_value)
            action_value["form_value"] = form_value
        if isinstance(action_value, dict):
            return self._dispatch_card_action(
                event, action_value, loop, data=data, allow_profile_routing=True,
            )
        self._submit_on_loop(loop, self._handle_card_action_event(data))
        return self._card_response()

    def _dispatch_card_action(
        self, event: Any, action_value: dict[str, Any], loop: Any, *,
        data: Any = None, allow_profile_routing: bool = True,
    ) -> Any:
        """owner 分支表优先；返回 UNHANDLED 时走插件路由表（choice picker 等），
        最后回落为合成事件命令（与 v2 ``_dispatch_card_action`` 顺序一致）。"""
        try:
            from owner.feishu.card_action import UNHANDLED, dispatch_card_action
        except Exception:  # pragma: no cover
            self._submit_on_loop(loop, self._handle_card_action_event(data))
            return self._card_response()
        result = dispatch_card_action(
            self, event=event, action_value=action_value, loop=loop,
            data=data, allow_profile_routing=allow_profile_routing,
        )
        if result is not UNHANDLED:
            return result
        if isinstance(action_value, dict):
            for key, handler in getattr(self, "_CARD_ACTION_ROUTES", ()) or ():
                if action_value.get(key):
                    return getattr(self, handler)(event=event, action_value=action_value, loop=loop)
        self._submit_on_loop(loop, self._handle_card_action_event(data))
        return self._card_response()

    # ── A1-5：发送链路自动卡升格 + plain fallback 防重入 ──────────────────
    async def send(
        self, chat_id: str, content: str, reply_to: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> Any:
        """插件 send 前先走 owner auto-card（C11）；不适用时回落插件原 send。"""
        if getattr(self, "_client", None):
            try:
                from owner.feishu.auto_card import try_auto_card

                formatted = self.format_message(content)
                auto_card_result = await try_auto_card(
                    self, formatted, metadata, chat_id=chat_id,
                )
                if auto_card_result is not None:
                    return auto_card_result
            except Exception:
                logger.debug("[owner] auto_card failed, falling through to plain text", exc_info=True)
        return await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)

    async def _send_plain_fallback(
        self, chat_id: str, content: str, *, reply_to: Optional[str], metadata: Any,
    ) -> Any:
        """纯文本兜底不重入 auto-card（防重复回复，C11）。"""
        from owner.feishu.plain_fallback import send_plain_fallback

        return await send_plain_fallback(
            self, chat_id, content, reply_to=reply_to, metadata=metadata,
        )

    # ── A1-5：early-typing（per-chat lock 等待期间先贴 Typing 反应）────────
    def _owner_early_typing_tasks(self) -> set:
        tasks = self.__dict__.get("_owner_early_typing_tasks")
        if tasks is None:
            tasks = set()
            self.__dict__["_owner_early_typing_tasks"] = tasks
        return tasks

    async def _handle_message_with_guards(self, event: Any) -> None:
        chat_id = getattr(getattr(event, "source", None), "chat_id", "") or ""
        chat_lock = self._get_chat_lock(chat_id)
        if chat_lock.locked() and self._reactions_enabled():
            tasks = self._owner_early_typing_tasks()
            task = asyncio.create_task(self._early_typing_reaction(event))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        async with chat_lock:
            await self.handle_message(event)

    async def _early_typing_reaction(self, event: Any) -> None:
        message_id = getattr(event, "message_id", "") or ""
        cache = getattr(self, "_pending_processing_reactions", None)
        if not message_id or (cache is not None and message_id in cache):
            return
        try:
            from owner.plugin_bridge import plugin_module

            adapter_mod = plugin_module("feishu", "adapter")
            emoji = getattr(adapter_mod, "_FEISHU_REACTION_IN_PROGRESS", "Typing")
        except Exception:
            emoji = "Typing"
        reaction_id = await self._add_reaction(message_id, emoji)
        if reaction_id and cache is not None:
            cache[message_id] = reaction_id
            cache.move_to_end(message_id)
            while len(cache) > 1024:
                cache.popitem(last=False)

    # ── A1-5：C13 recap 投递门控（本轮最终投递完成后标记）──────────────────
    async def on_processing_complete(self, event: Any, outcome: Any) -> None:
        try:
            source = getattr(event, "source", None)
            platform = getattr(source, "platform", None) if source is not None else None
            chat_id = getattr(source, "chat_id", "") if source is not None else ""
            if platform is not None and chat_id:
                from owner.explainers.recap.delivery_gate import mark_turn_delivered

                mark_turn_delivered(platform, chat_id)
        except Exception:
            logger.debug("[owner] mark_turn_delivered failed", exc_info=True)
        return await super().on_processing_complete(event, outcome)

    # ── C05：飞书 send_only 模式（仅建 client 发消息，不抢 Hub 的 WS 锁）────────
    async def connect(self, *args: Any, **kwargs: Any) -> bool:
        if getattr(self, "_connection_mode", "") == "send_only":
            if not getattr(self, "_app_id", "") or not getattr(self, "_app_secret", ""):
                logger.error("[Feishu] FEISHU_APP_ID or FEISHU_APP_SECRET not set")
                return False
            from owner.plugin_bridge import plugin_module

            adapter_mod = plugin_module("feishu", "adapter")
            load_sdk = getattr(adapter_mod, "_load_lark_oapi", None) if adapter_mod else None
            if callable(load_sdk) and not load_sdk():
                return False
            try:
                self._loop = asyncio.get_running_loop()
                lark_domain = getattr(adapter_mod, "LARK_DOMAIN", "https://open.larksuite.com")
                feishu_domain = getattr(adapter_mod, "FEISHU_DOMAIN", "https://open.feishu.cn")
                domain = lark_domain if getattr(self, "_domain_name", "") == "lark" else feishu_domain
                self._client = self._build_lark_client(domain)
                try:
                    self._user_store.bind_client(self._client)
                except Exception:
                    logger.debug("[Feishu] user_store bind_client failed", exc_info=True)
                await self._hydrate_bot_identity()
                self._mark_connected()
                logger.info("[Feishu] Connected in send_only mode (no websocket, send-only)")
                return True
            except Exception as exc:
                logger.error("[Feishu] send_only connect failed: %s", exc, exc_info=True)
                return False
        ok = await super().connect(*args, **kwargs)
        if ok and getattr(self, "_client", None) is not None:
            try:
                store = self._user_store
                if store is not None:
                    store.bind_client(self._client)
            except Exception:
                logger.debug("[Feishu] user_store bind_client after connect failed", exc_info=True)
        return ok

    # ── C05：多 profile 入站路由（Hub → 子容器）与转发注入（子容器 doorway）────
    async def _dispatch_inbound_event(self, event: Any) -> None:
        """Hub 入站消息先经 C05 profile routing；已路由（或路由失败已通知）则不落 Hub 本地。

        仅在非 ``send_only`` 且携带原始 SDK ``raw_message`` 时触发，避免子容器
        ``inject_inbound`` / ``/v1/feishu/inbound`` 注入事件再次外发死循环。
        """
        raw = getattr(event, "raw_message", None)
        if getattr(self, "_connection_mode", "") != "send_only" and raw is not None:
            try:
                from owner.feishu.profile_routing import try_route_inbound_message
            except Exception:
                try_route_inbound_message = None
            if try_route_inbound_message is not None:
                raw_ev = getattr(raw, "event", None)
                raw_msg = getattr(raw_ev, "message", None) if raw_ev is not None else None
                raw_sender = getattr(raw_ev, "sender", None) if raw_ev is not None else None
                sender_id = getattr(raw_sender, "sender_id", None) if raw_sender is not None else None
                source = getattr(event, "source", None)

                open_id = str(getattr(sender_id, "open_id", None) or "").strip()
                user_id = str(getattr(sender_id, "user_id", None) or "").strip()
                union_id = str(getattr(sender_id, "union_id", None) or "").strip()
                if not open_id and source is not None:
                    # 兜底：从 source.user_id / user_id_alt 中识别 ou_*
                    for cand in (getattr(source, "user_id", None), getattr(source, "user_id_alt", None)):
                        s = str(cand or "").strip()
                        if s.startswith("ou_"):
                            open_id = s
                            break
                chat_id = str(
                    getattr(raw_msg, "chat_id", None)
                    or (getattr(source, "chat_id", None) if source is not None else None)
                    or ""
                ).strip()
                raw_chat_type = str(getattr(raw_msg, "chat_type", None) or "").strip()
                if not raw_chat_type and source is not None:
                    src_ct = str(getattr(source, "chat_type", "") or "").strip().lower()
                    raw_chat_type = "p2p" if src_ct in ("dm", "p2p") else (src_ct or "group")
                msg_type_obj = getattr(event, "message_type", None)
                msg_type_str = (
                    msg_type_obj.value if hasattr(msg_type_obj, "value") else str(msg_type_obj or "text")
                )
                is_bot = bool(getattr(source, "is_bot", False)) if source is not None else False
                thread_id = getattr(source, "thread_id", None) if source is not None else None
                routed = await try_route_inbound_message(
                    self,
                    chat_id=chat_id,
                    open_id=open_id,
                    chat_type=raw_chat_type or "p2p",
                    text=str(getattr(event, "text", "") or ""),
                    message_id=getattr(event, "message_id", None),
                    message_type=msg_type_str,
                    user_id=user_id,
                    union_id=union_id,
                    is_bot=is_bot,
                    thread_id=thread_id,
                    reply_to_message_id=getattr(event, "reply_to_message_id", None),
                    reply_to_text=getattr(event, "reply_to_text", None),
                    raw_message_type=str(getattr(raw_msg, "message_type", None) or ""),
                    raw_content=str(getattr(raw_msg, "content", None) or ""),
                    media_expected=bool(getattr(event, "media_urls", None)),
                )
                if routed:
                    return
        await super()._dispatch_inbound_event(event)

    async def _dispatch_synthetic_event(
        self,
        *,
        text: str,
        message_type: Any,
        chat_id: str,
        sender_id: Any,
        event_chat_type: str,
        raw_message: Any,
        message_id: str,
    ) -> None:
        """Hub 合成事件（reaction / 未被 owner 拦截的卡片点击）同样走 C05 profile routing。"""
        if getattr(self, "_connection_mode", "") != "send_only":
            try:
                from owner.feishu.profile_routing import try_route_inbound_message
            except Exception:
                try_route_inbound_message = None
            if try_route_inbound_message is not None:
                open_id = str(getattr(sender_id, "open_id", None) or "").strip()
                msg_type_str = (
                    message_type.value if hasattr(message_type, "value") else str(message_type or "text")
                )
                routed = await try_route_inbound_message(
                    self,
                    chat_id=chat_id,
                    open_id=open_id,
                    chat_type=event_chat_type,
                    text=text,
                    message_id=message_id or None,
                    message_type=msg_type_str,
                    user_id=str(getattr(sender_id, "user_id", None) or "").strip(),
                    union_id=str(getattr(sender_id, "union_id", None) or "").strip(),
                    is_bot=False,
                    thread_id=None,
                    reply_to_message_id=None,
                    reply_to_text=None,
                )
                if routed:
                    return
        await super()._dispatch_synthetic_event(
            text=text,
            message_type=message_type,
            chat_id=chat_id,
            sender_id=sender_id,
            event_chat_type=event_chat_type,
            raw_message=raw_message,
            message_id=message_id,
        )

    def _on_meeting_invited_event(self, data: Any) -> None:
        """C05：飞书会议邀请（``vc.bot.meeting_invited_v1``）按邀请人 ``open_id`` 路由到子容器。

        插件默认实现直接 ``_handle_message_with_guards`` 落 Hub 本地；此处对绑定到
        子 profile 的邀请人先经 ``try_route_inbound_message`` 转发，未绑定用户回落插件原实现。
        """
        if getattr(self, "_connection_mode", "") == "send_only":
            return super()._on_meeting_invited_event(data)
        loop = getattr(self, "_loop", None)
        if not self._loop_accepts_callbacks(loop):
            logger.warning("[Feishu] Dropping meeting invite event before adapter loop is ready")
            return
        self._submit_on_loop(loop, self._handle_owner_meeting_invited(data))

    async def _handle_owner_meeting_invited(self, data: Any) -> None:
        try:
            from owner.feishu.profile_routing import (
                resolve_profile_route,
                try_route_inbound_message,
            )
            from owner.plugin_bridge import plugin_module

            mod = plugin_module("feishu", "feishu_meeting_invite")
            if mod is not None:
                payload = mod.parse_meeting_invited_event(data)
                inviter = getattr(payload, "inviter", None) if payload is not None else None
                open_id = str(getattr(inviter, "open_id", "") or "").strip()
                if payload is not None and open_id and resolve_profile_route("", open_id, "p2p") is not None:
                    dedup_key = mod._dedup_key(payload)
                    is_dup = getattr(self, "_is_duplicate", None)
                    if callable(is_dup) and await is_dup(dedup_key):
                        logger.debug("[Feishu-MeetingInvite] Dropping duplicate routed event: %s", dedup_key)
                        return
                    routed = await try_route_inbound_message(
                        self,
                        chat_id=open_id,
                        open_id=open_id,
                        chat_type="p2p",
                        text=mod.build_meeting_invite_prompt(payload),
                        message_id=None,
                        user_id=str(getattr(inviter, "user_id", "") or ""),
                        union_id=str(getattr(inviter, "union_id", "") or ""),
                    )
                    if routed:
                        return
                if mod is not None and hasattr(mod, "handle_meeting_invited_event"):
                    await mod.handle_meeting_invited_event(self, data)
                    return
        except Exception:
            logger.warning("[Feishu] owner meeting invite routing failed, falling back", exc_info=True)
            try:
                from owner.plugin_bridge import plugin_module

                mod = plugin_module("feishu", "feishu_meeting_invite")
                if mod is not None and hasattr(mod, "handle_meeting_invited_event"):
                    await mod.handle_meeting_invited_event(self, data)
            except Exception:
                logger.debug("[Feishu] fallback handle_meeting_invited_event failed", exc_info=True)

    async def inject_inbound(
        self,
        *,
        text: str,
        open_id: str,
        chat_id: str = "",
        chat_type: str = "p2p",
        message_id: Optional[str] = None,
        message_type: str = "text",
        user_id: str = "",
        union_id: str = "",
        is_bot: bool = False,
        thread_id: Optional[str] = None,
        reply_to_message_id: Optional[str] = None,
        reply_to_text: Optional[str] = None,
        raw_message_type: str = "",
        raw_content: str = "",
        media_expected: bool = False,
    ) -> None:
        """C05: 将 Hub 转发来的入站消息送入本容器原生入站管线。"""
        event = await self.build_forwarded_inbound_event(
            text=text,
            open_id=open_id,
            chat_id=chat_id,
            chat_type=chat_type,
            message_id=message_id,
            message_type=message_type,
            user_id=user_id,
            union_id=union_id,
            is_bot=is_bot,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
            reply_to_text=reply_to_text,
            raw_message_type=raw_message_type,
            raw_content=raw_content,
            media_expected=media_expected,
        )
        if event is not None:
            await self._dispatch_inbound_event(event)

    async def build_forwarded_inbound_event(
        self,
        *,
        text: str,
        open_id: str,
        chat_id: str = "",
        chat_type: str = "p2p",
        message_id: Optional[str] = None,
        message_type: str = "text",
        user_id: str = "",
        union_id: str = "",
        is_bot: bool = False,
        thread_id: Optional[str] = None,
        reply_to_message_id: Optional[str] = None,
        reply_to_text: Optional[str] = None,
        raw_message_type: str = "",
        raw_content: str = "",
        media_expected: bool = False,
        defer_media: bool = False,
    ) -> Any:
        """C05: 由 ``/v1/feishu/inbound`` RPC 载荷重建 ``MessageEvent``。

        ``defer_media=True`` 仅做信封校验与源信息解析，不下载媒体，以便 HTTP 202 快速返回。
        """
        from gateway.platforms.base import MessageEvent, MessageType

        if (not text or not text.strip()) and not media_expected:
            return None

        is_dm = (chat_type or "").strip().lower() in ("p2p", "dm")
        src_chat_type = "dm" if is_dm else "group"
        src_chat_id = chat_id or (open_id if is_dm else "")
        if not src_chat_id:
            logger.warning(
                "[Feishu] inject_inbound: no chat_id/open_id available; dropping"
            )
            return None

        chat_name = "Feishu DM" if is_dm else src_chat_id
        if open_id:
            try:
                from owner.feishu.inbound_context import remember_feishu_open_id

                remember_feishu_open_id(open_id=open_id, user_id=user_id, union_id=union_id)
            except Exception:
                pass
        if is_dm:
            chat_cache = getattr(self, "_chat_info_cache", None)
            if isinstance(chat_cache, dict) and src_chat_id.startswith("oc_") and src_chat_id not in chat_cache:
                chat_cache[src_chat_id] = {
                    "chat_id": src_chat_id,
                    "name": chat_name,
                    "type": "dm",
                    "raw_type": "private",
                    "raw_mode": "p2p",
                }
            if open_id.startswith("ou_") and src_chat_id.startswith("oc_"):
                try:
                    store = self._user_store
                    if store is not None:
                        store.cache_p2p_chat_id(open_id, src_chat_id)
                except Exception:
                    pass
        else:
            try:
                info = await self.get_chat_info(src_chat_id)
                chat_name = info.get("name") or src_chat_id
            except Exception:
                pass

        if thread_id and message_id and hasattr(self, "_remember_thread_anchor"):
            try:
                self._remember_thread_anchor(thread_id, message_id)
            except Exception:
                pass

        sender_profile = await self._resolve_sender_profile(
            SimpleNamespace(
                open_id=open_id or None,
                user_id=user_id or None,
                union_id=union_id or None,
            ),
            is_bot=is_bot,
        )
        source = self.build_source(
            chat_id=src_chat_id,
            chat_name=chat_name,
            chat_type=src_chat_type,
            user_id=sender_profile["user_id"],
            user_name=sender_profile["user_name"],
            thread_id=thread_id,
            user_id_alt=sender_profile["user_id_alt"],
            is_bot=is_bot,
            message_id=message_id,
        )

        try:
            resolved_message_type = MessageType(str(message_type or "text"))
        except ValueError:
            resolved_message_type = MessageType.TEXT

        media_urls: list[str] = []
        media_types: list[str] = []
        media_text_inlined: list[bool] = []
        if media_expected:
            if (not message_id or not raw_message_type or not raw_content) and not reply_to_message_id:
                raise ValueError(
                    "forwarded Feishu media requires message_id, "
                    "raw_message_type, and raw_content"
                )
            if not defer_media:
                extracted_text = ""
                extracted_type = resolved_message_type
                if message_id and raw_message_type and raw_content:
                    media_message = SimpleNamespace(
                        message_id=message_id,
                        message_type=raw_message_type,
                        content=raw_content,
                        mentions=None,
                    )
                    (
                        extracted_text,
                        extracted_type,
                        media_urls,
                        media_types,
                        media_text_inlined,
                        _mentions,
                    ) = await self._extract_message_content(media_message)
                # [owner] 引用图片/文件回复复水：Hub 因被引用消息含媒体将 media_expected 置 True，
                # 但当前回复消息本身可能是纯文本（raw_message_type="text"）。若直提无媒体且携带
                # reply_to_message_id，补调 _fetch_reply_media 下载被引用资源到本容器缓存。
                is_cmd = resolved_message_type == MessageType.COMMAND or str(text or "").lstrip().startswith("/")
                if not media_urls and reply_to_message_id and not is_cmd and hasattr(self, "_fetch_reply_media"):
                    r_urls, r_types, r_inlined, r_text = await self._fetch_reply_media(
                        reply_to_message_id=reply_to_message_id,
                        chat_id=src_chat_id,
                        is_command=False,
                    )
                    if r_urls:
                        media_urls.extend(r_urls)
                        media_types.extend(r_types)
                        media_text_inlined.extend(r_inlined)
                        if r_text and r_text not in (text or ""):
                            text = f"{text}\n\n{r_text}" if text else r_text
                        if resolved_message_type == MessageType.TEXT and not (text or "").strip():
                            resolve_media_type = getattr(self, "_resolve_media_message_type", None)
                            extracted_type = (
                                resolve_media_type(r_types[0] if r_types else "", default=MessageType.PHOTO)
                                if callable(resolve_media_type)
                                else MessageType.PHOTO
                            )
                if not media_urls:
                    raise RuntimeError(
                        f"failed to rehydrate forwarded Feishu media for {message_id}"
                    )
                resolved_message_type = extracted_type
                if not text or not text.strip():
                    text = extracted_text

        event = MessageEvent(
            text=text,
            message_type=resolved_message_type,
            source=source,
            message_id=message_id,
            media_urls=media_urls,
            media_types=media_types,
            media_text_inlined=media_text_inlined,
            reply_to_message_id=reply_to_message_id,
            reply_to_text=reply_to_text,
            timestamp=datetime.now(),
        )
        logger.info(
            "[Feishu] inject_inbound: dispatching routed message (chat_type=%s, "
            "chat_id=%s, open_id=%s, has_msg_id=%s)",
            src_chat_type, src_chat_id, open_id, bool(message_id),
        )
        return event

    # ── C12-upload-guard：飞书 10MB 图片 / 30MB 文件超限拦截与上传异常中文提示 ──
    async def _send_media_guard_hint(
        self,
        chat_id: str,
        hint_text: Optional[str],
        reply_to: Optional[str],
        metadata: Optional[dict[str, Any]],
    ) -> None:
        try:
            from owner.feishu.media_guard import send_media_guard_hint
        except ImportError:
            return
        await send_media_guard_hint(self, chat_id, hint_text, reply_to, metadata)

    async def send_image_file(
        self,
        chat_id: str,
        image_path: str,
        caption: Optional[str] = None,
        reply_to: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Any:
        if getattr(self, "_client", None) and os.path.exists(image_path):
            try:
                from owner.feishu.media_guard import check_image_size
            except ImportError:
                check_image_size = None
            if check_image_size is not None:
                oversize = check_image_size(image_path)
                if oversize is not None:
                    await self._send_media_guard_hint(chat_id, oversize.error, reply_to, metadata)
                    return oversize
        try:
            result = await super().send_image_file(
                chat_id,
                image_path,
                caption=caption,
                reply_to=reply_to,
                metadata=metadata,
                **kwargs,
            )
        except Exception as exc:
            try:
                from owner.feishu.media_guard import check_image_upload_exception
            except ImportError:
                raise
            warn_res = check_image_upload_exception(exc, image_path=image_path)
            await self._send_media_guard_hint(chat_id, warn_res.error, reply_to, metadata)
            return warn_res
        if (
            result is not None
            and not getattr(result, "success", True)
            and getattr(self, "_client", None)
            and os.path.exists(image_path)
        ):
            err_text = str(getattr(result, "error", "") or "")
            if "Expecting value" in err_text or "No JSON object" in err_text:
                try:
                    from owner.feishu.media_guard import check_image_upload_exception

                    warn_res = check_image_upload_exception(
                        ValueError(err_text), image_path=image_path
                    )
                    await self._send_media_guard_hint(chat_id, warn_res.error, reply_to, metadata)
                    return warn_res
                except Exception:
                    pass
        return result

    async def _send_uploaded_file_message(
        self,
        *,
        chat_id: str,
        file_path: str,
        reply_to: Optional[str],
        metadata: Optional[dict[str, Any]],
        caption: Optional[str] = None,
        file_name: Optional[str] = None,
        outbound_message_type: str = "file",
    ) -> Any:
        display_name = file_name or os.path.basename(file_path)
        if getattr(self, "_client", None) and os.path.exists(file_path):
            try:
                from owner.feishu.media_guard import check_file_size
            except ImportError:
                check_file_size = None
            if check_file_size is not None:
                oversize = check_file_size(file_path, display_name=display_name)
                if oversize is not None:
                    await self._send_media_guard_hint(chat_id, oversize.error, reply_to, metadata)
                    return oversize
        try:
            result = await super()._send_uploaded_file_message(
                chat_id=chat_id,
                file_path=file_path,
                reply_to=reply_to,
                metadata=metadata,
                caption=caption,
                file_name=file_name,
                outbound_message_type=outbound_message_type,
            )
        except Exception as exc:
            try:
                from owner.feishu.media_guard import check_upload_exception
            except ImportError:
                raise
            warn_res = check_upload_exception(
                exc, file_path=file_path, display_name=display_name
            )
            await self._send_media_guard_hint(chat_id, warn_res.error, reply_to, metadata)
            return warn_res
        if (
            result is not None
            and not getattr(result, "success", True)
            and getattr(self, "_client", None)
            and os.path.exists(file_path)
        ):
            err_text = str(getattr(result, "error", "") or "")
            if "Expecting value" in err_text or "No JSON object" in err_text:
                try:
                    from owner.feishu.media_guard import check_upload_exception

                    warn_res = check_upload_exception(
                        ValueError(err_text), file_path=file_path, display_name=display_name
                    )
                    await self._send_media_guard_hint(chat_id, warn_res.error, reply_to, metadata)
                    return warn_res
                except Exception:
                    pass
        return result

    # ── C25：飞书编辑次数上限 (230072 / 230075) 置 rotate=True ─────────────────
    async def edit_message(
        self, chat_id: str, message_id: str, content: str, *, finalize: bool = False, **kwargs: Any
    ) -> Any:
        result = await super().edit_message(chat_id, message_id, content, finalize=finalize, **kwargs)
        if (
            result is not None
            and not getattr(result, "success", True)
            and any(f"[{c}]" in (getattr(result, "error", None) or "") for c in ("230072", "230075"))
        ):
            result.rotate = True
        return result
