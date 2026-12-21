"""[owner] A1-2: 飞书 / QQ 插件模块与平台值的动态解析 helper。

飞书 / QQ 适配器已迁出 core，由目录插件提供：

* 插件模块命名空间是 ``hermes_plugins.<slug>``（``hermes_cli/plugins_loader.py::
  _directory_module_name``）：首个 scope 取裸名，其他 scope 追加 ``__home_<digest>``
  后缀，所以 owner 层不能硬编码导入路径，也不能只认裸名。
* ``Platform.FEISHU`` / ``Platform.QQBOT`` 这类伪成员只有在值查找
  （``Platform("feishu")``）或插件注册之后才有属性入口；直接属性访问会
  ``AttributeError``，owner 层统一走 :func:`feishu_platform` / :func:`platform_value`。

本模块无第三方依赖、无导入副作用；解析失败返回 ``None`` 或抛 ``ImportError`` 由调用方 fail-open。
"""

from __future__ import annotations

import importlib
import sys
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    # 仅供 ``if TYPE_CHECKING:`` 块做注解用；运行时请用 :func:`feishu_adapter_class`。
    FeishuAdapter = Any

_NS = "hermes_plugins"


def plugin_roots(slug: str) -> list[str]:
    """已加载的 ``<slug>`` 插件模块根名（裸名优先，其次按名称排序的 ``__home_<digest>`` 变体）。"""
    prefix = f"{_NS}.{slug}"
    roots = [
        name
        for name in list(sys.modules)
        if name == prefix or name.startswith(prefix + "__home_")
    ]
    roots.sort(key=lambda n: (n != prefix, n))
    return roots


def plugin_module(slug: str, submodule: str = "") -> Optional[Any]:
    """返回插件模块 ``hermes_plugins.<slug>[.submodule]``；未加载且无法导入时返回 ``None``。"""
    suffix = f".{submodule}" if submodule else ""
    candidates = [f"{root}{suffix}" for root in plugin_roots(slug)]
    bare = f"{_NS}.{slug}{suffix}"
    if bare not in candidates:
        candidates.append(bare)
    for name in candidates:
        mod = sys.modules.get(name)
        if mod is not None:
            return mod
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


def require_plugin_module(slug: str, submodule: str = "") -> Any:
    """同 :func:`plugin_module`，但解析失败抛 ``ImportError``（带可读原因）。"""
    mod = plugin_module(slug, submodule)
    if mod is None:
        full = f"{_NS}.{slug}" + (f".{submodule}" if submodule else "")
        raise ImportError(
            f"插件模块 {full} 未加载：确认 {slug} 插件已安装并在 plugins.enabled 中启用"
        )
    return mod


def feishu_module(submodule: str = "") -> Any:
    return require_plugin_module("feishu", submodule)


def qqbot_module(submodule: str = "") -> Any:
    return require_plugin_module("qqbot", submodule)


def feishu_adapter_class() -> Optional[Any]:
    """运行中的飞书适配器类：优先平台注册表 factory（可能是 owner 子类），否则插件原类。"""
    try:
        from gateway.platform_registry import platform_registry

        entry = platform_registry.get("feishu")
        if entry is not None:
            factory = getattr(entry, "adapter_factory", None)
            if factory is not None:
                return factory
    except Exception:
        pass
    mod = plugin_module("feishu", "adapter")
    return getattr(mod, "FeishuAdapter", None) if mod is not None else None


def platform_value(name: str) -> Any:
    """按值取 ``Platform`` 伪成员（``Platform("feishu")``）。

    插件未注册（测试环境 / 未启用插件）时 ``Platform(name)`` 会抛 ``ValueError``；
    这里退回 ``Platform._add_pseudo_member(name)``，只创建用于比较的值成员，
    不触发插件加载。不要用它做属性访问后再依赖属性存在。
    """
    from gateway.config import Platform

    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("platform name is empty")
    try:
        return Platform(key)
    except ValueError:
        return Platform._add_pseudo_member(key)


def feishu_platform() -> Any:
    return platform_value("feishu")


def qqbot_platform() -> Any:
    return platform_value("qqbot")
