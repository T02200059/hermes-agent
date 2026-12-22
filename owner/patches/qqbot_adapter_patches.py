"""[owner] A1-7: QQ Bot 插件的运行期补丁（不改插件文件）。

仅覆盖 **B15**（重连前重建 ``_http_client`` 并清空缓存 token）：
- 休眠唤醒或网络重置后，旧 ``httpx`` 连接池可能持续失败，需在 ``_reconnect``
  休眠结束、调用 ``_open_gateway_ws`` 之前重建 ``_http_client``。
- O4（WS 假死）已按 DP5 丢弃：锁定版 qqbot 2.0.2 插件已内建 ACK 看门狗与
  ``_force_reconnect`` / ``wall_jump`` 重置，无需重复覆盖。

幂等、fail-open；插件未加载时返回 False，可稍后重试。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

_PATCHED_ATTR = "_owner_b15_http_rebuild_patched"
_IN_RECONNECT_ATTR = "_owner_b15_in_reconnect"
_REBUILT_ATTR = "_owner_b15_rebuilt_this_attempt"


async def _rebuild_http_client(self: Any) -> None:
    """关闭旧 REST 客户端并重建一个新的，同时清空 OAuth token 缓存（幂等）。"""
    old = getattr(self, "_http_client", None)
    self._http_client = None
    if old is not None:
        try:
            await old.aclose()
        except Exception:
            logger.debug("[%s] Closing stale HTTP client failed", getattr(self, "_log_tag", "QQ"), exc_info=True)
    try:
        from owner.plugin_bridge import plugin_module

        adapter_mod = plugin_module("qqbot", "adapter")
        factory = getattr(adapter_mod, "platform_http_client", None) if adapter_mod else None
        if callable(factory):
            self._http_client = factory()
    except Exception:
        logger.debug("[%s] Rebuilding HTTP client failed", getattr(self, "_log_tag", "QQ"), exc_info=True)
    self._access_token = None
    self._token_expires_at = 0.0


def apply_b15_http_rebuild_patch() -> bool:
    """给 qqbot 插件的 ``QQAdapter`` 挂上 B15 重连重建 ``_http_client`` 补丁（幂等、fail-open）。"""
    try:
        from owner.plugin_bridge import plugin_module

        adapter_mod = plugin_module("qqbot", "adapter")
        if adapter_mod is None:
            return False
        adapter_cls = getattr(adapter_mod, "QQAdapter", None)
        if not isinstance(adapter_cls, type):
            return False
        if getattr(adapter_cls, _PATCHED_ATTR, False):
            return True

        orig_reconnect = getattr(adapter_cls, "_reconnect", None)
        orig_open_ws = getattr(adapter_cls, "_open_gateway_ws", None)
        if not (callable(orig_reconnect) and callable(orig_open_ws)):
            return False

        if not hasattr(adapter_cls, "_rebuild_http_client"):
            adapter_cls._rebuild_http_client = _rebuild_http_client

        async def _owner_reconnect(self: Any, backoff_idx: int, _orig=orig_reconnect) -> bool:
            setattr(self, _IN_RECONNECT_ATTR, True)
            setattr(self, _REBUILT_ATTR, False)
            try:
                return await _orig(self, backoff_idx)
            finally:
                setattr(self, _IN_RECONNECT_ATTR, False)
                setattr(self, _REBUILT_ATTR, False)

        async def _owner_open_gateway_ws(
            self: Any, *, log_url: bool = False, _orig=orig_open_ws,
        ) -> None:
            if getattr(self, _IN_RECONNECT_ATTR, False) and not getattr(self, _REBUILT_ATTR, False):
                setattr(self, _REBUILT_ATTR, True)
                await self._rebuild_http_client()
            await _orig(self, log_url=log_url)

        adapter_cls._reconnect = _owner_reconnect
        adapter_cls._open_gateway_ws = _owner_open_gateway_ws
        setattr(adapter_cls, _PATCHED_ATTR, True)
        logger.debug("owner: qqbot plugin B15 _http_client rebuild patch applied")
        return True
    except Exception:
        logger.debug("owner: qqbot B15 patch skipped (fail-open)", exc_info=True)
        return False


_REGISTRY_HOOK_ATTR = "_owner_qqbot_register_hook_installed"


def install_deferred_register_hook() -> bool:
    """挂接 ``PlatformRegistry.register``：在 ``qqbot`` 插件晚于 ``owner-extensions`` 加载时自动补挂 B15。"""
    try:
        from gateway.platform_registry import PlatformRegistry

        if getattr(PlatformRegistry, _REGISTRY_HOOK_ATTR, False):
            return True

        orig_register = PlatformRegistry.register

        def _owner_qqbot_register(self, entry, *, scope=None):
            result = orig_register(self, entry, scope=scope)
            if getattr(entry, "name", None) == "qqbot":
                try:
                    apply_all()
                except Exception:
                    logger.debug(
                        "owner: deferred qqbot B15 patch failed on register",
                        exc_info=True,
                    )
            return result

        PlatformRegistry.register = _owner_qqbot_register  # type: ignore[method-assign]
        setattr(PlatformRegistry, _REGISTRY_HOOK_ATTR, True)
        logger.debug("owner: installed deferred PlatformRegistry.register hook for qqbot")
        return True
    except Exception:
        logger.debug("owner: qqbot install_deferred_register_hook skipped (fail-open)", exc_info=True)
        return False


def apply_all() -> bool:
    """应用全部 QQ 插件运行期补丁。"""
    return apply_b15_http_rebuild_patch()
