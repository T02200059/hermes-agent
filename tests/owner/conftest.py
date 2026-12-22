"""Shared pytest bootstrap for ``tests/owner/``.

1. Provides minimal ``lark_oapi`` stubs when the optional Feishu SDK is not
   installed in the core venv (after main extracted Feishu to an external plugin).
2. Registers the pinned ``feishu`` and ``qqbot`` plugin packages under
   ``hermes_plugins.{feishu,qqbot}`` if present locally, registers their
   pseudo-Platform members & platform_registry entries, and applies owner
   runtime patches so owner tests exercise real plugin adapters inside
   ``run_tests.sh``'s isolated HERMES_HOME.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest


def _ensure_lark_oapi_stubs() -> None:
    """Install minimal lark_oapi types only if the real SDK is absent."""
    try:
        import lark_oapi.event.callback.model.p2_card_action_trigger
        from lark_oapi import AccessTokenType, BaseRequest, HttpMethod
        return
    except ImportError:
        pass

    class AccessTokenType:
        TENANT = "tenant_access_token"
        USER = "user_access_token"
        APP = "app_access_token"

    class HttpMethod:
        GET = "GET"
        POST = "POST"
        PUT = "PUT"
        PATCH = "PATCH"
        DELETE = "DELETE"

    class _BaseRequestBuilder:
        def __init__(self):
            self._req = BaseRequest()

        def http_method(self, v):
            self._req.http_method = v
            return self

        def uri(self, v):
            self._req.uri = v
            return self

        def token_types(self, v):
            self._req.token_types = v
            return self

        def paths(self, v):
            self._req.paths = v
            return self

        def queries(self, v):
            self._req.queries = v
            return self

        def headers(self, v):
            self._req.headers = v
            return self

        def body(self, v):
            self._req.body = v
            return self

        def build(self):
            return self._req

    class BaseRequest:
        def __init__(self):
            self.http_method = None
            self.uri = None
            self.token_types = None
            self.paths = None
            self.queries = None
            self.headers = None
            self.body = None

        @classmethod
        def builder(cls):
            return _BaseRequestBuilder()

    class CallBackCard:
        def __init__(self, d=None):
            self.type = None
            self.data = None
            if isinstance(d, dict):
                self.type = d.get("type")
                self.data = d.get("data")

    class CallBackToast:
        def __init__(self, d=None):
            self.type = None
            self.content = None
            if isinstance(d, dict):
                self.type = d.get("type")
                self.content = d.get("content")

    class P2CardActionTriggerResponse:
        def __init__(self, d=None):
            self.toast = None
            self.card = None
            if isinstance(d, dict):
                if "toast" in d:
                    self.toast = CallBackToast(d["toast"])
                if "card" in d:
                    self.card = CallBackCard(d["card"])

    class P2CardActionTrigger:
        pass

    pkg_chain = [
        "lark_oapi",
        "lark_oapi.event",
        "lark_oapi.event.callback",
        "lark_oapi.event.callback.model",
        "lark_oapi.event.callback.model.p2_card_action_trigger",
    ]
    for idx, name in enumerate(pkg_chain):
        mod = sys.modules.get(name)
        if mod is None:
            mod = types.ModuleType(name)
            if idx < len(pkg_chain) - 1:
                mod.__path__ = []  # type: ignore[attr-defined]
            sys.modules[name] = mod
            if idx > 0:
                setattr(sys.modules[pkg_chain[idx - 1]], name.rsplit(".", 1)[-1], mod)

    root = sys.modules["lark_oapi"]
    root.AccessTokenType = AccessTokenType  # type: ignore[attr-defined]
    root.BaseRequest = BaseRequest  # type: ignore[attr-defined]
    root.HttpMethod = HttpMethod  # type: ignore[attr-defined]

    class GetUserRequest:
        def __init__(self):
            self.user_id_type = None
            self.user_id = None

        @classmethod
        def builder(cls):
            req = cls()

            class _B:
                def user_id_type(self, v):
                    req.user_id_type = v
                    return self

                def user_id(self, v):
                    req.user_id = v
                    return self

                def build(self):
                    return req

            return _B()

    core_mod = sys.modules.get("lark_oapi.core")
    if core_mod is None:
        core_mod = types.ModuleType("lark_oapi.core")
        core_mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules["lark_oapi.core"] = core_mod
        root.core = core_mod  # type: ignore[attr-defined]
    core_mod.AccessTokenType = AccessTokenType  # type: ignore[attr-defined]
    core_mod.BaseRequest = BaseRequest  # type: ignore[attr-defined]
    core_mod.HttpMethod = HttpMethod  # type: ignore[attr-defined]

    for sub_name, attrs in (
        ("lark_oapi.core.enum", {"HttpMethod": HttpMethod, "AccessTokenType": AccessTokenType}),
        ("lark_oapi.core.model", {"BaseRequest": BaseRequest}),
        ("lark_oapi.core.model.base_request", {"BaseRequest": BaseRequest}),
        ("lark_oapi.api", {}),
        ("lark_oapi.api.contact", {}),
        ("lark_oapi.api.contact.v3", {"GetUserRequest": GetUserRequest}),
    ):
        m = sys.modules.get(sub_name)
        if m is None:
            m = types.ModuleType(sub_name)
            m.__path__ = []  # type: ignore[attr-defined]
            sys.modules[sub_name] = m
            parent_name, attr_name = sub_name.rsplit(".", 1)
            setattr(sys.modules[parent_name], attr_name, m)
        for k, v in attrs.items():
            setattr(m, k, v)

    target = sys.modules[pkg_chain[-1]]
    target.CallBackCard = CallBackCard  # type: ignore[attr-defined]
    target.CallBackToast = CallBackToast  # type: ignore[attr-defined]
    target.P2CardActionTriggerResponse = P2CardActionTriggerResponse  # type: ignore[attr-defined]
    target.P2CardActionTrigger = P2CardActionTrigger  # type: ignore[attr-defined]


def _find_plugin_dir(slug: str) -> Path | None:
    candidates: list[Path] = []
    env_dir = os.environ.get("HERMES_OWNER_TEST_PLUGINS_DIR")
    if env_dir:
        candidates.append(Path(env_dir) / slug)
    home = Path.home()
    candidates.extend(
        [
            home / "worktrees" / "hermes-integrate-v2-poc-home" / "plugins" / slug,
            home / "worktrees" / "plugin-src" / slug / slug,
            home / ".hermes" / "plugins" / slug,
        ]
    )
    for cand in candidates:
        if (cand / "__init__.py").is_file():
            return cand
    return None


def _register_plugin_package(slug: str) -> bool:
    full_pkg = f"hermes_plugins.{slug}"
    if full_pkg in sys.modules:
        return True
    plugin_dir = _find_plugin_dir(slug)
    if plugin_dir is None:
        return False
    parent = sys.modules.get("hermes_plugins")
    if parent is None:
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    spec = importlib.util.spec_from_file_location(
        full_pkg,
        plugin_dir / "__init__.py",
        submodule_search_locations=[str(plugin_dir)],
    )
    if spec is None or spec.loader is None:
        return False
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_pkg] = mod
    setattr(parent, slug, mod)
    try:
        spec.loader.exec_module(mod)
    except Exception:
        pass
    return True


def _register_platforms_and_patches() -> None:
    from gateway.config import Platform
    from gateway.platform_registry import PlatformEntry, platform_registry

    for slug in ("feishu", "qqbot"):
        try:
            Platform(slug)
        except ValueError:
            Platform._add_pseudo_member(slug)

    if "hermes_plugins.feishu" in sys.modules:
        try:
            from hermes_plugins.feishu import adapter as feishu_adapter_mod

            if platform_registry.get("feishu") is None:
                platform_registry.register(
                    PlatformEntry(
                        name="feishu",
                        label="Feishu / Lark",
                        adapter_factory=feishu_adapter_mod.FeishuAdapter,
                        check_fn=lambda: True,
                    )
                )
            from owner.feishu import adapter_patches

            adapter_patches.apply_all()

            # Register plugin doc/drive tools into tools.registry for thin-wrapper tests.
            from tools.registry import registry as _tool_registry

            class _PluginToolCtx:
                @staticmethod
                def register_tool(**kwargs):
                    _tool_registry.register(**kwargs)

            for _tmod_name in ("feishu_doc_tool", "feishu_drive_tool"):
                try:
                    _tmod = __import__(f"hermes_plugins.feishu.{_tmod_name}", fromlist=["register_tools"])
                    _reg_fn = getattr(_tmod, "register_tools", None)
                    if callable(_reg_fn):
                        _reg_fn(_PluginToolCtx())
                except Exception:
                    pass
        except Exception:
            pass

    if "hermes_plugins.qqbot" in sys.modules:
        try:
            from owner.patches import qqbot_adapter_patches

            qqbot_adapter_patches.apply_all()
        except Exception:
            pass


@pytest.fixture(scope="session", autouse=True)
def _owner_test_plugin_bootstrap():
    _ensure_lark_oapi_stubs()
    _register_plugin_package("feishu")
    _register_plugin_package("qqbot")
    _register_platforms_and_patches()
