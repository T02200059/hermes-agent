"""[owner] v3 多 profile + Docker 舰队兼容性回归测试。

覆盖：
1. pm/environments.py::dependency_home_root() 在容器 installs 软链指向宿主 root 时反推宿主 root；
2. pm/install.py::_members_unobservable() 与 venv_is_current() 在容器化子 gateway 下跳过成员集合哈希；
3. OwnerCardsMixin 的 C05 Hub 入站路由（普通消息 + 合成事件）与子容器转发注入（build_forwarded_inbound_event / inject_inbound）；
4. adapter_patches.install_deferred_register_hook() 在 owner-extensions 先于 feishu 注册时自动补挂 OwnerFeishuAdapter。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from gateway.platform_registry import PlatformEntry, PlatformRegistry
from gateway.platforms.base import MessageEvent, MessageType, SessionSource
from owner.feishu.owner_cards_mixin import OwnerCardsMixin


# ── 1. pm/environments.py: 容器化 installs 软链反推宿主 root ─────────────────


def test_dependency_home_root_resolves_host_root_from_installs_symlink(tmp_path, monkeypatch):
    from pm.environments import dependency_home_root

    host_root = tmp_path / "data" / "hermes"
    (host_root / "installs").mkdir(parents=True)
    container_home = tmp_path / "root" / ".hermes"
    container_home.mkdir(parents=True)
    (container_home / "installs").symlink_to(host_root / "installs")

    monkeypatch.setenv("HERMES_HOME", str(container_home))
    assert dependency_home_root().resolve() == host_root.resolve()


def test_dependency_home_root_keeps_real_dir_unchanged(tmp_path, monkeypatch):
    from pm.environments import dependency_home_root

    normal_home = tmp_path / "normal_hermes"
    (normal_home / "installs").mkdir(parents=True)

    monkeypatch.setenv("HERMES_HOME", str(normal_home))
    assert dependency_home_root().resolve() == normal_home.resolve()


# ── 2. pm/install.py: 容器化子 gateway 不可观测成员跳过 ─────────────────────


def test_members_unobservable_requires_supervised_child_and_profile(monkeypatch):
    from pm.install import _members_unobservable

    monkeypatch.delenv("HERMES_SUPERVISED_CHILD", raising=False)
    monkeypatch.delenv("HERMES_PROFILE", raising=False)
    assert _members_unobservable() is False

    monkeypatch.setenv("HERMES_SUPERVISED_CHILD", "1")
    assert _members_unobservable() is False

    monkeypatch.setenv("HERMES_PROFILE", "yangtb")
    assert _members_unobservable() is True

    monkeypatch.setenv("HERMES_SUPERVISED_CHILD", "0")
    assert _members_unobservable() is False


def test_venv_is_current_skips_member_stamp_in_container_child(tmp_path, monkeypatch):
    import pm.install as pm_install

    fake_venv = tmp_path / "venv"
    fake_venv.mkdir()
    (fake_venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")

    fake_fact = {
        "stamp": "host-15-homes-stamp",
        "extras": ["ldap"],
        "environment": str(fake_venv),
    }

    class _FakePackage:
        def project_root(self):
            return tmp_path

        def expected_stamp(self, *args, **kwargs):
            raise AssertionError("expected_stamp should not be called when _members_unobservable() is True")

    monkeypatch.setenv("HERMES_SUPERVISED_CHILD", "1")
    monkeypatch.setenv("HERMES_PROFILE", "yangtb")
    monkeypatch.setattr(pm_install, "nix_package", lambda: None)
    monkeypatch.setattr(pm_install, "get_package", lambda name: _FakePackage())
    monkeypatch.setattr(pm_install, "_carried", lambda pkg, recorded: list(recorded))

    class _FakeFacts:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, name):
            return fake_fact if name == "venv" else None

    monkeypatch.setattr(pm_install, "Facts", _FakeFacts)
    with patch("pm.environments.selected_venv", return_value=fake_venv.resolve()):
        assert pm_install.venv_is_current(extras=["ldap"]) is True
        assert pm_install.venv_is_current(extras=["ldap", "other"]) is False


# ── 3. OwnerCardsMixin: C05 Hub 入站路由 + 子容器转发注入 ────────────────────


class _DummyBaseFeishuAdapter:
    def __init__(self, connection_mode: str = "websocket"):
        self._connection_mode = connection_mode
        self.dispatched: list[MessageEvent] = []
        self.synthetic_dispatched: list[dict] = []

    async def _dispatch_inbound_event(self, event: MessageEvent) -> None:
        self.dispatched.append(event)

    async def _dispatch_synthetic_event(
        self, *, text, message_type, chat_id, sender_id, event_chat_type, raw_message, message_id
    ) -> None:
        self.synthetic_dispatched.append({"text": text, "chat_id": chat_id})

    async def get_chat_info(self, chat_id: str) -> dict:
        return {"name": f"Chat {chat_id}"}

    async def _resolve_sender_profile(self, sender_id, *, is_bot: bool = False) -> dict:
        return {
            "user_id": getattr(sender_id, "open_id", None) or "ou_test",
            "user_name": "测试用户",
            "user_id_alt": getattr(sender_id, "user_id", None),
        }

    def build_source(self, **kwargs):
        from owner.plugin_bridge import feishu_platform

        return SessionSource(
            platform=feishu_platform(),
            chat_id=kwargs["chat_id"],
            chat_name=kwargs.get("chat_name"),
            chat_type=kwargs.get("chat_type", "dm"),
            user_id=kwargs.get("user_id"),
            user_name=kwargs.get("user_name"),
            thread_id=kwargs.get("thread_id"),
            user_id_alt=kwargs.get("user_id_alt"),
        )


class _TestOwnerFeishuAdapter(OwnerCardsMixin, _DummyBaseFeishuAdapter):
    pass


def test_hub_dispatch_inbound_routes_and_skips_local():
    adapter = _TestOwnerFeishuAdapter(connection_mode="websocket")
    raw_data = SimpleNamespace(
        event=SimpleNamespace(
            sender=SimpleNamespace(
                sender_id=SimpleNamespace(open_id="ou_yangtb", user_id="u1", union_id="un1")
            ),
            message=SimpleNamespace(
                chat_id="oc_dm1",
                chat_type="p2p",
                message_type="text",
                content='{"text":"hello"}',
            ),
        )
    )
    event = MessageEvent(
        text="hello",
        message_type=MessageType.TEXT,
        source=adapter.build_source(chat_id="oc_dm1", chat_type="dm", user_id="ou_yangtb"),
        raw_message=raw_data,
        message_id="om_123",
    )

    mock_route = AsyncMock(return_value=True)
    with patch("owner.feishu.profile_routing.try_route_inbound_message", mock_route):
        asyncio.run(adapter._dispatch_inbound_event(event))

    mock_route.assert_awaited_once()
    assert mock_route.await_args.kwargs["open_id"] == "ou_yangtb"
    assert mock_route.await_args.kwargs["chat_id"] == "oc_dm1"
    assert adapter.dispatched == []


def test_hub_dispatch_synthetic_routes_and_skips_local():
    adapter = _TestOwnerFeishuAdapter(connection_mode="websocket")
    sender_id = SimpleNamespace(open_id="ou_yangtb", user_id="u1", union_id="un1")
    mock_route = AsyncMock(return_value=True)

    with patch("owner.feishu.profile_routing.try_route_inbound_message", mock_route):
        asyncio.run(
            adapter._dispatch_synthetic_event(
                text="reaction:added:THUMBSUP",
                message_type=MessageType.TEXT,
                chat_id="oc_dm1",
                sender_id=sender_id,
                event_chat_type="p2p",
                raw_message=object(),
                message_id="om_react",
            )
        )

    mock_route.assert_awaited_once()
    assert adapter.synthetic_dispatched == []


def test_send_only_subcontainer_inject_inbound_does_not_reroute():
    adapter = _TestOwnerFeishuAdapter(connection_mode="send_only")
    mock_route = AsyncMock(return_value=True)

    with patch("owner.feishu.profile_routing.try_route_inbound_message", mock_route):
        asyncio.run(
            adapter.inject_inbound(
                text="ping",
                open_id="ou_yangtb",
                chat_id="oc_dm1",
                chat_type="p2p",
                message_id="om_fwd1",
            )
        )

    mock_route.assert_not_awaited()
    assert len(adapter.dispatched) == 1
    assert adapter.dispatched[0].text == "ping"
    assert adapter.dispatched[0].message_id == "om_fwd1"


def test_build_forwarded_inbound_event_defer_media():
    adapter = _TestOwnerFeishuAdapter(connection_mode="send_only")
    event = asyncio.run(
        adapter.build_forwarded_inbound_event(
            text="",
            open_id="ou_yangtb",
            chat_id="oc_dm1",
            chat_type="p2p",
            message_id="om_img1",
            raw_message_type="image",
            raw_content='{"image_key":"img_1"}',
            media_expected=True,
            defer_media=True,
        )
    )
    assert event is not None
    assert event.message_id == "om_img1"
    assert event.media_urls == []


# ── 4. 插件加载顺序：owner-extensions 先于 feishu 注册时自动补挂 ──────────────


def test_deferred_register_hook_installs_owner_adapter_when_feishu_registers_late():
    from owner.feishu.adapter_patches import install_deferred_register_hook

    assert install_deferred_register_hook() is True

    class _FakePluginFeishuAdapter:
        pass

    reg = PlatformRegistry()
    entry = PlatformEntry(
        name="feishu",
        label="Feishu",
        adapter_factory=_FakePluginFeishuAdapter,
        check_fn=lambda: True,
        source="plugin",
    )
    reg.register(entry)

    assert issubclass(entry.adapter_factory, OwnerCardsMixin)
    assert issubclass(entry.adapter_factory, _FakePluginFeishuAdapter)
