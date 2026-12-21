"""[owner] C12-doc-ocr: feishu_drive_* env-fallback client（A1 插件化适配）.

旧线里本 patch 通过改绑 ``tools.feishu_drive_tool.get_client`` 给 drive 工具加
env-fallback 客户端（无评论上下文客户端时用 FEISHU_APP_ID / FEISHU_APP_SECRET
自建 tenant client）。

A1 之后 drive 工具住在官方 feishu 插件里，且插件的 ``lark_client.resolve_client()``
已经内置同样的回退（``get_client() or build_client_from_env()``），因此本 patch
在插件路径下不需要再包装：只做能力核对，确认插件确实带 env-fallback；检查不到时
fail-open 并记 warning。保留 ``apply_patch()`` 入口供 owner-extensions 调用。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def apply_patch() -> bool:
    """核对插件 lark_client 自带 env-fallback；已内置则视为完成（fail-open）。"""
    try:
        from owner.plugin_bridge import feishu_module

        lark = feishu_module("lark_client")
        feishu_module("feishu_drive_tool")
    except Exception:
        logger.warning(
            "owner: feishu plugin drive/lark modules are not loadable; "
            "env-fallback check skipped (fail-open)")
        return False
    if callable(getattr(lark, "resolve_client", None)) and callable(
        getattr(lark, "build_client_from_env", None)
    ):
        logger.debug(
            "owner: feishu drive env fallback is built into plugin lark_client.resolve_client; no patch needed")
        return True
    logger.warning(
        "owner: plugin lark_client lacks resolve_client/build_client_from_env; "
        "feishu drive env fallback is NOT active (fail-open)")
    return False
