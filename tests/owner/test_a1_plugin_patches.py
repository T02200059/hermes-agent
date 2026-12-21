"""A1-8: 飞书 Clarify 方案 B 与 QQ B15 运行期补丁的最小守卫用例。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from owner.feishu.owner_cards_mixin import OwnerCardsMixin
from owner.patches import qqbot_adapter_patches


def test_qqbot_b15_rebuilds_http_client_only_on_reconnect(monkeypatch):
    """B15: _reconnect 期间在 _open_gateway_ws 前重建 _http_client，connect() 不误重建，且幂等。"""
    created = []
    closed = []

    class FakeClient:
        def __init__(self, idx: int):
            self.idx = idx

        async def aclose(self) -> None:
            closed.append(self.idx)

    def fake_factory():
        c = FakeClient(len(created) + 1)
        created.append(c)
        return c

    class FakeQQAdapter:
        def __init__(self):
            self._log_tag = "QQ"
            self._http_client = FakeClient(0)
            self._access_token = "old-token"
            self._token_expires_at = 9999.0
            self.seen_client_in_open = []

        async def _open_gateway_ws(self, *, log_url: bool = False) -> None:
            self.seen_client_in_open.append((self._http_client.idx, self._access_token))

        async def _reconnect(self, backoff_idx: int) -> bool:
            await self._open_gateway_ws()
            return True

    fake_mod = SimpleNamespace(QQAdapter=FakeQQAdapter, platform_http_client=fake_factory)
    monkeypatch.setattr(
        "owner.plugin_bridge.plugin_module",
        lambda slug, sub=None: fake_mod if (slug == "qqbot" and sub == "adapter") else None,
    )

    assert qqbot_adapter_patches.apply_b15_http_rebuild_patch() is True
    # 幂等重入
    assert qqbot_adapter_patches.apply_b15_http_rebuild_patch() is True

    adapter = FakeQQAdapter()

    async def scenario():
        # 初次连接直接调 _open_gateway_ws：不重建
        await adapter._open_gateway_ws(log_url=True)
        # 重连：在 _open_gateway_ws 前关闭旧 client 并重建新 client、清空 token
        ok = await adapter._reconnect(0)
        assert ok is True

    asyncio.run(scenario())
    assert adapter.seen_client_in_open == [(0, "old-token"), (1, None)]
    assert closed == [0]
    assert len(created) == 1


def test_owner_cards_mixin_clarify_routes_multi_select_to_plugin(monkeypatch):
    """Clarify 方案 B: multi_select 回落插件，单选走 owner 三态；回调与退役对称分发。"""
    calls = []

    class FakePluginBase:
        def __init__(self):
            self._clarify_state = {}

        async def send_clarify(self, **kwargs):
            calls.append(("plugin.send_clarify", kwargs["clarify_id"]))
            return SimpleNamespace(success=True, message_id="m_plugin")

        async def retire_clarify_card(self, clarify_id: str, notice: str) -> None:
            calls.append(("plugin.retire", clarify_id))

        def _handle_clarify_card_action(self, *, event, action_value, loop):
            calls.append(("plugin.handle", action_value.get("clarify_id")))
            return "plugin_resp"

    class OwnerSub(OwnerCardsMixin, FakePluginBase):
        pass

    async def fake_owner_send(adapter, chat_id, question, choices, clarify_id, session_key, metadata=None):
        calls.append(("owner.send_clarify", clarify_id))
        adapter._clarify_state[clarify_id] = {"choices": choices, "question": question, "message_id": "m_owner"}
        return SimpleNamespace(success=True, message_id="m_owner")

    async def fake_owner_retire(adapter, clarify_id, notice):
        calls.append(("owner.retire", clarify_id))
        adapter._clarify_state.pop(clarify_id, None)

    def fake_owner_handle(adapter, *, event, action_value, loop):
        calls.append(("owner.handle", action_value.get("clarify_id")))
        return "owner_resp"

    monkeypatch.setattr("owner.feishu.clarify_card.send_clarify", fake_owner_send)
    monkeypatch.setattr("owner.feishu.clarify_card.retire_clarify_card", fake_owner_retire)
    monkeypatch.setattr("owner.feishu.clarify_card.handle_clarify_card_action", fake_owner_handle)
    monkeypatch.setattr(
        "approval.clarify_gateway.get_pending",
        lambda cid: SimpleNamespace(multi_select=(cid == "cid_multi")),
    )

    sub = OwnerSub()

    async def scenario():
        await sub.send_clarify("c1", "q1", ["A", "B"], "cid_single", "sk1")
        await sub.send_clarify("c1", "q2", ["A", "B"], "cid_multi", "sk1")
        assert sub._handle_clarify_card_action(
            event=None, action_value={"clarify_id": "cid_single", "choice": "A"}, loop=None
        ) == "owner_resp"
        assert sub._handle_clarify_card_action(
            event=None, action_value={"clarify_id": "cid_multi", "hermes_clarify_action": "0"}, loop=None
        ) == "plugin_resp"
        await sub.retire_clarify_card("cid_single", "timeout")
        await sub.retire_clarify_card("cid_multi", "timeout")

    asyncio.run(scenario())
    assert calls == [
        ("owner.send_clarify", "cid_single"),
        ("plugin.send_clarify", "cid_multi"),
        ("owner.handle", "cid_single"),
        ("plugin.handle", "cid_multi"),
        ("owner.retire", "cid_single"),
        ("plugin.retire", "cid_multi"),
    ]
