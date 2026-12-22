"""[owner] A1-3: 飞书插件的结构性运行期补丁（不改插件文件）。

覆盖 v2 在 in-tree 适配器里的三处结构性定制：

1. **merge_forward（C12）**：把插件 ``adapter_merge_forward.fetch_merge_forward_text``
   换成 owner 版（``owner/feishu/merge_forward.py`` 的 ``render_merge_forward_entries``，
   保留 100 条 / 40000 字符截断与分页续读提示）；并在适配器类上补回 v2 的
   ``_expand_merge_forward_text`` 方法（旧测试 / 调用方仍可按该名调用）。
2. **WS 重连守卫**：把插件的 WS 客户端启动入口包一层，持续应用
   ``owner/feishu/ws_reconnect_guard.apply_ws_client_overrides``（有限 SDK 重连 +
   conn-url 超时）；把 ``_supervise_websocket_thread`` 换成 owner 的
   ``supervise_websocket_thread``（约 10 分钟间隔、单飞重建、失败上限后停自动重试）。
3. **note_link_up / note_retrying / drop_state**：包装 ``_ws_link_up``、
   ``_ws_link_retrying`` 与 ``_disable_websocket_auto_reconnect``，在链路恢复 /
   SDK 重连启动 / 断连清理时维护守卫状态。
4. **OwnerFeishuAdapter（A1-4）**：``install_owner_adapter()`` 构造
   ``OwnerCardsMixin + FeishuAdapter`` 动态子类并替换注册表 ``adapter_factory``。

所有函数幂等、fail-open；插件未加载时返回 False，由调用方决定何时重试。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_MERGE_ATTR = "_owner_merge_forward_patched"
_WS_ENTRY_ATTR = "_owner_ws_run_patched"
_SUPERVISE_ATTR = "_owner_supervise_patched"
_LINK_UP_ATTR = "_owner_link_up_patched"
_LINK_RETRY_ATTR = "_owner_link_retrying_patched"
_DROP_ATTR = "_owner_drop_state_patched"


async def _owner_fetch_merge_forward_text(adapter, message_id: str):
    """owner 版 merge_forward 展开（与 v2 ``_expand_merge_forward_text`` 等价）。"""
    client = getattr(adapter, "_client", None)
    if not client or not message_id:
        return None
    try:
        request = adapter._build_get_message_request(message_id)
        response = await adapter._run_blocking(client.im.v1.message.get, request)
        if not response or getattr(response, "success", lambda: False)() is False:
            code = getattr(response, "code", "unknown")
            msg = getattr(response, "msg", "message lookup failed")
            logger.warning(
                "[Feishu] Failed to expand merge_forward %s: [%s] %s", message_id, code, msg
            )
            return None
        items = getattr(getattr(response, "data", None), "items", None) or []
        children = [
            item
            for item in items
            if str(getattr(item, "upper_message_id", "") or "") == message_id
        ]
        if not children:
            return None
        from owner.feishu.merge_forward import render_merge_forward_entries

        return render_merge_forward_entries(message_id, children)
    except Exception:
        logger.warning("[Feishu] Failed to expand merge_forward %s", message_id, exc_info=True)
        return None


def apply_merge_forward_patch() -> bool:
    """把插件的 merge_forward 展开替换为 owner 版，并在适配器类上补回
    ``_expand_merge_forward_text``（幂等、fail-open）。"""
    try:
        from owner.plugin_bridge import feishu_adapter_class, plugin_module

        mod = plugin_module("feishu", "adapter_merge_forward")
        adapter_cls = feishu_adapter_class()
        if mod is None or adapter_cls is None:
            return False
        if not getattr(mod, _MERGE_ATTR, False):
            mod.fetch_merge_forward_text = _owner_fetch_merge_forward_text
            setattr(mod, _MERGE_ATTR, True)
            logger.debug("owner: feishu plugin merge_forward renderer replaced")
        if not hasattr(adapter_cls, "_expand_merge_forward_text"):
            adapter_cls._expand_merge_forward_text = _owner_fetch_merge_forward_text
        return True
    except Exception:
        logger.debug("owner: feishu merge_forward patch skipped (fail-open)", exc_info=True)
        return False


def apply_ws_reconnect_patch() -> bool:
    """给插件适配器挂上 owner WS 重连守卫（幂等、fail-open）。"""
    try:
        from owner.plugin_bridge import feishu_adapter_class, plugin_module

        adapter_mod = plugin_module("feishu", "adapter")
        adapter_cls = feishu_adapter_class()
        if adapter_mod is None or adapter_cls is None:
            return False

        # 1) WS 客户端启动入口：先包 _configure 再在启动前应用 owner overrides
        original_run = getattr(adapter_mod, "_run_official_feishu_ws_client", None)
        if callable(original_run) and not getattr(adapter_mod, _WS_ENTRY_ATTR, False):
            from owner.feishu.ws_reconnect_guard import apply_ws_client_overrides

            def _owner_run_ws_client(ws_client, adapter, _orig=original_run):
                try:
                    orig_configure = getattr(ws_client, "_configure", None)
                    if callable(orig_configure) and not getattr(
                        ws_client, "_owner_configure_wrapped", False
                    ):
                        def _configure_and_apply(conf, _orig_conf=orig_configure, _adapter=adapter,
                                                 _client=ws_client):
                            result = _orig_conf(conf)
                            try:
                                apply_ws_client_overrides(_client, _adapter)
                            except Exception:
                                logger.debug(
                                    "[Feishu] owner apply_ws_client_overrides on configure failed",
                                    exc_info=True,
                                )
                            return result

                        ws_client._configure = _configure_and_apply
                        ws_client._owner_configure_wrapped = True
                    apply_ws_client_overrides(ws_client, adapter)
                except Exception:
                    logger.debug("[Feishu] owner ws overrides apply failed", exc_info=True)
                return _orig(ws_client, adapter)

            adapter_mod._run_official_feishu_ws_client = _owner_run_ws_client
            setattr(adapter_mod, _WS_ENTRY_ATTR, True)
            logger.debug("owner: feishu plugin ws client entry wrapped with owner overrides")

        # 2) supervisor → owner 版
        from owner.feishu.ws_reconnect_guard import (
            note_link_up,
            note_retrying,
            supervise_websocket_thread,
        )

        if not getattr(adapter_cls, _SUPERVISE_ATTR, False):
            async def _owner_supervise(self):
                await supervise_websocket_thread(self)

            adapter_cls._supervise_websocket_thread = _owner_supervise
            setattr(adapter_cls, _SUPERVISE_ATTR, True)

        # 3) _ws_link_up / _ws_link_retrying 记账
        if not getattr(adapter_cls, _LINK_UP_ATTR, False):
            original_link_up = getattr(adapter_cls, "_ws_link_up", None)
            if callable(original_link_up):
                def _owner_ws_link_up(self, ws_client, _orig=original_link_up):
                    if getattr(self, "_running", False) and getattr(self, "_ws_client", None) is ws_client:
                        try:
                            note_link_up(self)
                        except Exception:
                            logger.debug("[Feishu] note_link_up failed", exc_info=True)
                    return _orig(self, ws_client)

                adapter_cls._ws_link_up = _owner_ws_link_up
                setattr(adapter_cls, _LINK_UP_ATTR, True)

        if not getattr(adapter_cls, _LINK_RETRY_ATTR, False):
            original_retrying = getattr(adapter_cls, "_ws_link_retrying", None)
            if callable(original_retrying):
                def _owner_ws_link_retrying(self, ws_client, _orig=original_retrying):
                    if getattr(self, "_running", False) and getattr(self, "_ws_client", None) is ws_client:
                        try:
                            note_retrying(self)
                        except Exception:
                            logger.debug("[Feishu] note_retrying failed", exc_info=True)
                    return _orig(self, ws_client)

                adapter_cls._ws_link_retrying = _owner_ws_link_retrying
                setattr(adapter_cls, _LINK_RETRY_ATTR, True)

        # 4) 断连清理守卫状态
        if not getattr(adapter_cls, _DROP_ATTR, False):
            from owner.feishu.ws_reconnect_guard import drop_state

            original_disable = getattr(adapter_cls, "_disable_websocket_auto_reconnect", None)
            if callable(original_disable):
                def _owner_disable_ws_autoreconnect(self, _orig=original_disable):
                    try:
                        return _orig(self)
                    finally:
                        try:
                            drop_state(self)
                        except Exception:
                            pass

                adapter_cls._disable_websocket_auto_reconnect = _owner_disable_ws_autoreconnect
                setattr(adapter_cls, _DROP_ATTR, True)
        return True
    except Exception:
        logger.debug("owner: feishu ws reconnect patch skipped (fail-open)", exc_info=True)
        return False


def install_owner_adapter(entry=None) -> bool:
    """A1-4 机制 A：``OwnerFeishuAdapter(OwnerCardsMixin, FeishuAdapter)`` 动态子类，
    并替换 ``platform_registry.get("feishu").adapter_factory``（幂等、fail-open）。

    需要插件已 register（registry 有 feishu 条目）；否则返回 False 待重试。
    子类继承插件类此前已挂上的结构性补丁（merge_forward / WS 守卫），
    自身以 ``OwnerCardsMixin`` 为第一基类覆盖卡片分发与发送入口。
    """
    try:
        from gateway.platform_registry import platform_registry
        from owner.feishu.owner_cards_mixin import OwnerCardsMixin
        from owner.plugin_bridge import plugin_module

        if entry is None:
            entry = platform_registry.get("feishu")
        if entry is None:
            return False

        current = getattr(entry, "adapter_factory", None)
        if isinstance(current, type) and issubclass(current, OwnerCardsMixin):
            return True

        plugin_cls = current if isinstance(current, type) else None
        if plugin_cls is None:
            adapter_mod = plugin_module("feishu", "adapter")
            plugin_cls = getattr(adapter_mod, "FeishuAdapter", None) if adapter_mod is not None else None
        if not isinstance(plugin_cls, type):
            return False

        owner_cls = type(
            "OwnerFeishuAdapter",
            (OwnerCardsMixin, plugin_cls),
            {"__module__": __name__, "__doc__": "OwnerCardsMixin + plugin FeishuAdapter"},
        )
        entry.adapter_factory = owner_cls
        logger.debug("owner: feishu platform adapter_factory -> OwnerFeishuAdapter")
        return True
    except Exception:
        logger.debug("owner: install_owner_adapter skipped (fail-open)", exc_info=True)
        return False


_REGISTRY_HOOK_ATTR = "_owner_feishu_register_hook_installed"


def install_deferred_register_hook() -> bool:
    """挂接 ``PlatformRegistry.register``：在 ``feishu`` 插件晚于 ``owner-extensions`` 加载
    （或通过 deferred loader 首次实例化 / 重载）时自动同步补挂全部补丁与 ``OwnerFeishuAdapter``。

    背景：``plugins_discovery`` 先扫 bundled（含 ``plugins/owner-extensions``），再扫 user
    （``$HERMES_HOME/plugins/feishu``）。若仅在 ``owner-extensions.register()`` 调一次
    ``apply_all()``，在 node010 上会因 ``feishu`` 尚未加载而静默跳过。
    """
    try:
        from gateway.platform_registry import PlatformRegistry

        if getattr(PlatformRegistry, _REGISTRY_HOOK_ATTR, False):
            return True

        orig_register = PlatformRegistry.register

        def _owner_feishu_register(self, entry, *, scope=None):
            result = orig_register(self, entry, scope=scope)
            if getattr(entry, "name", None) == "feishu":
                try:
                    apply_all(entry=entry)
                except Exception:
                    logger.debug(
                        "owner: deferred feishu adapter patches failed on register",
                        exc_info=True,
                    )
            return result

        PlatformRegistry.register = _owner_feishu_register  # type: ignore[method-assign]
        setattr(PlatformRegistry, _REGISTRY_HOOK_ATTR, True)
        logger.debug("owner: installed deferred PlatformRegistry.register hook for feishu")
        return True
    except Exception:
        logger.debug("owner: install_deferred_register_hook skipped (fail-open)", exc_info=True)
        return False


def apply_all(*, entry=None) -> bool:
    """应用全部结构性补丁并安装 owner 适配器子类；插件未加载时返回 False（可由 register 钩子补挂）。"""
    ok_mf = apply_merge_forward_patch()
    ok_ws = apply_ws_reconnect_patch()
    ok_owner = install_owner_adapter(entry=entry)
    return ok_mf and ok_ws and ok_owner
