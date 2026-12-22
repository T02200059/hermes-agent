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
"""

from __future__ import annotations

import asyncio
import json
import logging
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
        return store

    # ── DP1：关闭插件自带的 channel_prompts ──────────────────────────────
    def _resolve_channel_prompt(self, chat_id: str, parent_id: Optional[str] = None) -> Optional[str]:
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
    ) -> Any:
        from owner.feishu.resume_card import send_resume_card as _owner_send

        return await _owner_send(
            adapter=self, chat_id=chat_id, header_text=header_text, sessions=sessions,
            session_key=session_key, source_dict=source_dict, metadata=metadata,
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
        return await super().connect(*args, **kwargs)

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
