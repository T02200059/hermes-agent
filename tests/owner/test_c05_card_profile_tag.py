"""C05 S1: hermes_profile card tagging uses container_profile_identity."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from owner.feishu.card_sender import _maybe_tag_card_profile
from owner.feishu import profile_routing as pr


def _card_with_button() -> dict:
    return {
        "elements": [
            {
                "tag": "action",
                "actions": [
                    {"tag": "button", "value": {"hermes_action": "approve"}}
                ],
            }
        ]
    }


def test_send_only_tags_from_hermes_profile_env(monkeypatch, tmp_path):
    """Target-state HERMES_HOME=.../.hermes must still tag when HERMES_PROFILE set."""
    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv(pr.CONTAINER_PROFILE_ENV, "yangtb")
    monkeypatch.setattr(pr, "_load_routing_config", dict)

    # Old path-shape helper would mis-identify this layout as default/custom;
    # tagging must still use HERMES_PROFILE via container_profile_identity.
    from hermes_cli.profiles import get_active_profile_name

    assert get_active_profile_name() in (None, "default", "custom")

    adapter = SimpleNamespace(_connection_mode="send_only")
    card = _card_with_button()
    _maybe_tag_card_profile(adapter, card)
    value = card["elements"][0]["actions"][0]["value"]
    assert value.get("hermes_profile") == "yangtb"


def test_send_only_without_identity_leaves_untagged(monkeypatch, tmp_path, caplog):
    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.delenv(pr.CONTAINER_PROFILE_ENV, raising=False)
    monkeypatch.setattr(pr, "_load_routing_config", dict)

    adapter = SimpleNamespace(_connection_mode="send_only")
    card = _card_with_button()
    with caplog.at_level("WARNING"):
        _maybe_tag_card_profile(adapter, card)
    assert "hermes_profile" not in card["elements"][0]["actions"][0]["value"]
    assert any("not tagged" in r.message for r in caplog.records)


def test_non_send_only_is_noop(monkeypatch):
    monkeypatch.setenv(pr.CONTAINER_PROFILE_ENV, "yangtb")
    adapter = SimpleNamespace(_connection_mode="websocket")
    card = _card_with_button()
    _maybe_tag_card_profile(adapter, card)
    assert "hermes_profile" not in card["elements"][0]["actions"][0]["value"]


@pytest.mark.asyncio
async def test_owner_send_interactive_card_tags_plugin_approval_in_send_only(monkeypatch, tmp_path):
    """Regression (caocan 2026-12-30): plugin _send_interactive_card must stamp hermes_profile."""
    import json
    from unittest.mock import AsyncMock

    from gateway.config import PlatformConfig
    from gateway.platforms.base import ExecApprovalPrompt
    from owner.feishu.adapter_patches import apply_all
    from owner.plugin_bridge import feishu_adapter_class

    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv(pr.CONTAINER_PROFILE_ENV, "caocan")
    monkeypatch.setattr(pr, "_load_routing_config", dict)

    assert apply_all() is True
    cls = feishu_adapter_class()
    adapter = cls(PlatformConfig(enabled=True, extra={"connection_mode": "send_only"}))
    adapter._connection_mode = "send_only"
    adapter._client = object()

    sent_payloads: list[dict] = []

    async def _fake_send(*, chat_id, msg_type, payload, reply_to, metadata):
        sent_payloads.append(json.loads(payload))
        return SimpleNamespace(
            code=0,
            msg="ok",
            success=lambda: True,
            data=SimpleNamespace(message_id="om_test_card"),
        )

    adapter._feishu_send_with_retry = _fake_send
    monkeypatch.setattr(
        "owner.feishu.approval.with_command_explanation",
        AsyncMock(side_effect=lambda p: p),
    )

    prompt = ExecApprovalPrompt(
        chat_id="oc_dm",
        session_key="agent:main:feishu:dm:oc_dm",
        text="run browser_exec",
        actions=[("Allow once", "once", "primary"), ("Deny", "deny", "danger")],
        command="browser_exec",
        description="browser_exec script execution",
        smart_denied=False,
        request_id="req_123",
    )
    res_ea = await adapter._send_exec_approval_prompt(prompt)
    res_up = await adapter.send_update_prompt("oc_dm", "Update?", default="y", session_key="sk")
    res_sc = await adapter.send_slash_confirm("oc_dm", "Reload?", "Confirm", "sk", "cid_1")
    res_cp = await adapter.send_choice_picker(
        "oc_dm",
        "Pick reasoning",
        [{"value": "medium", "label": "Medium", "is_current": True}],
        "sk",
        lambda *_a: None,
    )
    assert all(r.success for r in (res_ea, res_up, res_sc, res_cp))
    assert len(sent_payloads) == 4
    for card in sent_payloads:
        buttons = [
            a
            for el in card.get("elements", [])
            if el.get("tag") == "action"
            for a in el.get("actions", [])
            if a.get("tag") == "button"
        ]
        assert buttons, f"expected buttons in {card}"
        for btn in buttons:
            assert btn["value"]["hermes_profile"] == "caocan"


def test_card_action_forward_relays_toast_union_id_and_open_message_id(monkeypatch):
    """Hub <-> sub-profile card-actions doorway preserves toast, union_id, and open_message_id."""
    import io
    import json

    captured_req: dict = {}

    def _fake_urlopen(req, timeout=2.5):
        captured_req["url"] = req.full_url
        captured_req["body"] = json.loads(req.data.decode("utf-8"))

        class _Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"card": None, "toast": {"type": "warning", "content": "已处理"}}
                ).encode("utf-8")

        return _Resp()

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    event = SimpleNamespace(
        operator=SimpleNamespace(open_id="ou_1", user_id="ce8666a5", union_id="on_u1"),
        context=SimpleNamespace(open_chat_id="oc_dm", open_message_id="om_card_1"),
    )
    resp = pr._forward_card_action_sync(
        ("caocan", "http://127.0.0.1:26040", "secret"),
        event,
        {"hermes_action": "approve_once", "approval_id": 42, "hermes_profile": "caocan"},
    )
    assert captured_req["body"]["union_id"] == "on_u1"
    assert captured_req["body"]["open_message_id"] == "om_card_1"
    assert "hermes_profile" not in captured_req["body"]["action_value"]
    assert resp is not None
    assert getattr(resp, "card", None) is None
    assert resp.toast is not None
    assert resp.toast.type == "warning"
    assert resp.toast.content == "已处理"

    # Sub-container side: handle_card_action_payload extracts toast + context fields
    seen_events: list = []

    def _fake_dispatch(ev, av, loop, *, data=None, allow_profile_routing=True):
        seen_events.append((ev, allow_profile_routing))
        return SimpleNamespace(
            card=None,
            toast=SimpleNamespace(type="info", content="只有发起人可操作"),
        )

    sub_adapter = SimpleNamespace(
        _connection_mode="send_only",
        _loop=None,
        _dispatch_card_action=_fake_dispatch,
    )
    out = pr.handle_card_action_payload(sub_adapter, captured_req["body"])
    assert out == {"card": None, "toast": {"type": "info", "content": "只有发起人可操作"}}
    replayed_ev, allow_routing = seen_events[0]
    assert allow_routing is False
    assert replayed_ev.operator.union_id == "on_u1"
    assert replayed_ev.context.open_message_id == "om_card_1"


@pytest.mark.asyncio
async def test_dm_forwarded_inbound_warms_chat_info_cache():
    """Sub-profile DM inject_inbound warms _chat_info_cache as p2p so card authz sees 'dm'."""
    from gateway.config import PlatformConfig
    from owner.feishu.adapter_patches import apply_all
    from owner.plugin_bridge import feishu_adapter_class, plugin_module

    assert apply_all() is True
    cls = feishu_adapter_class()
    adapter = cls(PlatformConfig(enabled=True, extra={"connection_mode": "send_only"}))
    adapter._connection_mode = "send_only"
    adapter._resolve_sender_profile = lambda *_a, **_k: None

    async def _fake_profile(sender_id, *, is_bot=False):
        return {"user_id": "ce8666a5", "user_name": "曹灿", "user_id_alt": "on_caocan"}

    adapter._resolve_sender_profile = _fake_profile
    ev = await adapter.build_forwarded_inbound_event(
        text="hello",
        open_id="ou_caocan",
        user_id="ce8666a5",
        union_id="on_caocan",
        chat_id="oc_fca00502835ac05f8c6e2a6cef05ad2c",
        chat_type="p2p",
        message_id="om_1",
    )
    assert ev is not None
    cards_mod = plugin_module("feishu", "cards")
    assert cards_mod.cached_chat_type(adapter._chat_info_cache, "oc_fca00502835ac05f8c6e2a6cef05ad2c") == "dm"


def test_v3_three_tier_ids_accepted_in_resume_queue_and_degenerate_cards(monkeypatch):
    """Regression: v3 stores tenant user_id (e.g. ce8666a5) + union_id in SessionSource,
    while card callbacks carry open_id + user_id + union_id on event.operator."""
    from unittest.mock import MagicMock

    from owner.feishu import card_sender as cs
    from owner.feishu import degenerate_card as dc
    from owner.feishu import queue_card as qc
    from owner.feishu import resume_card as rc
    from owner.patches import queue_cancel_patch as qcp

    # 1) DM _resolve_receive_target with non-ou_* open_id + oc_* chat_id must use chat_id
    assert cs._resolve_receive_target(
        "oc_fca00502835ac05f8c6e2a6cef05ad2c",
        {"chat_type": "dm", "open_id": "ce8666a5"},
    ) == ("oc_fca00502835ac05f8c6e2a6cef05ad2c", "chat_id")
    assert cs._resolve_receive_target(
        "oc_fca00502835ac05f8c6e2a6cef05ad2c",
        {"chat_type": "dm", "open_id": "ou_real"},
    ) == ("ou_real", "open_id")

    owner_event = SimpleNamespace(
        operator=SimpleNamespace(
            open_id="ou_0ee19dca9f6983a1e197aa1685a54ba3",
            user_id="ce8666a5",
            union_id="on_2a248b55251dd65ec2cb4574afa27d4f",
        )
    )
    foreign_event = SimpleNamespace(
        operator=SimpleNamespace(open_id="ou_other", user_id="99999999", union_id="on_other")
    )
    source_dict = {
        "platform": "feishu",
        "chat_id": "oc_fca00502835ac05f8c6e2a6cef05ad2c",
        "chat_type": "dm",
        "user_id": "ce8666a5",
        "user_id_alt": "on_2a248b55251dd65ec2cb4574afa27d4f",
    }

    # 2) resume_card accepts owner via tenant user_id / union_id, rejects foreign
    adapter = MagicMock()
    adapter._loop_accepts_callbacks = MagicMock(return_value=True)
    adapter._card_response.side_effect = lambda card=None, **kw: SimpleNamespace(card=card)
    submitted: list = []

    def _submit(_loop, coro):
        submitted.append(coro)
        coro.close()
        return True

    adapter._submit_on_loop = _submit
    resp_ok = rc.handle_resume_card_action(
        adapter=adapter,
        event=owner_event,
        action_value={"resume_index": 1, "session_id": "s1", "source_dict": source_dict},
        loop=object(),
    )
    assert resp_ok.card["header"]["template"] == "green"
    assert len(submitted) == 1

    resp_bad = rc.handle_resume_card_action(
        adapter=adapter,
        event=foreign_event,
        action_value={"resume_index": 1, "session_id": "s1", "source_dict": source_dict},
        loop=object(),
    )
    assert resp_bad.card["header"]["template"] == "orange"
    assert len(submitted) == 1

    # 3) degenerate_card accepts owner via tenant user_id / union_id, rejects foreign
    resp_deg_ok = dc.handle_degenerate_card_action(
        adapter=adapter,
        event=owner_event,
        action_value={"hermes_action": "degenerate_dismiss", "source_dict": source_dict},
        loop=object(),
    )
    assert resp_deg_ok.card["header"]["template"] == "green"

    resp_deg_bad = dc.handle_degenerate_card_action(
        adapter=adapter,
        event=foreign_event,
        action_value={"hermes_action": "degenerate_dismiss", "source_dict": source_dict},
        loop=object(),
    )
    assert resp_deg_bad.card["header"]["template"] == "orange"

    # 4) queue_card accepts owner via tenant user_id / union_id, denies foreign fail-closed
    with qcp._token_lock:
        qcp._token_state.clear()
    try:
        qcp.register_scheduled_token(
            "tok_v3",
            text="hi",
            session_key="sk",
            source=SimpleNamespace(
                chat_id="oc_1",
                chat_type="dm",
                user_id="ce8666a5",
                user_id_alt="on_2a248b55251dd65ec2cb4574afa27d4f",
            ),
        )
        assert qc.is_queue_operator_authorized("tok_v3", owner_event) is True
        assert qc.is_queue_operator_authorized("tok_v3", foreign_event) is False
    finally:
        with qcp._token_lock:
            qcp._token_state.clear()


@pytest.mark.asyncio
async def test_bot_menu_feishu_guide_routes_to_subprofile_before_local_card(monkeypatch):
    """Regression: clicking feishu_guide in bot menu for a bound user must forward /feishu-guide
    to the sub-profile container instead of sending an untagged Hub-local guide card."""
    from unittest.mock import AsyncMock, MagicMock

    from owner.feishu import bot_menu

    store = MagicMock()
    store.get_p2p_chat_id.return_value = "oc_fca005"
    monkeypatch.setattr("owner.feishu.user_store.get_user_store", lambda a: store)
    monkeypatch.setattr(bot_menu, "_send_with_timeout", AsyncMock())

    routed_calls: list[dict] = []

    async def _fake_route(adapter, *, chat_id, open_id, synthetic_text):
        routed_calls.append({"chat_id": chat_id, "open_id": open_id, "text": synthetic_text})
        return True

    monkeypatch.setattr("owner.feishu.profile_routing.try_route_bot_menu_command", _fake_route)

    adapter = MagicMock()
    adapter.send_guide_card = AsyncMock()

    await bot_menu._process_bot_menu_click(adapter, MagicMock(), "ou_caocan", "feishu_guide")
    assert routed_calls == [
        {"chat_id": "oc_fca005", "open_id": "ou_caocan", "text": "/feishu-guide"}
    ]
    adapter.send_guide_card.assert_not_awaited()

    # Unrouted (Hub-local) user still gets the direct fast-path guide card
    async def _not_routed(adapter, *, chat_id, open_id, synthetic_text):
        return False

    monkeypatch.setattr("owner.feishu.profile_routing.try_route_bot_menu_command", _not_routed)
    await bot_menu._process_bot_menu_click(adapter, MagicMock(), "ou_hub_admin", "feishu_guide")
    adapter.send_guide_card.assert_awaited_once()


@pytest.mark.asyncio
async def test_forwarded_quoted_reply_media_and_thread_anchor_rehydrate():
    """Regression: forwarded text message quoting a parent image rehydrates via _fetch_reply_media
    and registers _remember_thread_anchor in the sub-profile container."""
    from unittest.mock import AsyncMock

    from gateway.config import PlatformConfig
    from owner.feishu.adapter_patches import apply_all
    from owner.feishu.inbound_context import build_feishu_inbound_context_block
    from owner.plugin_bridge import feishu_adapter_class

    assert apply_all() is True
    cls = feishu_adapter_class()
    adapter = cls(PlatformConfig(enabled=True, extra={"connection_mode": "send_only"}))
    adapter._connection_mode = "send_only"

    async def _fake_profile(sender_id, *, is_bot=False):
        return {"user_id": "ce8666a5", "user_name": "曹灿", "user_id_alt": "on_caocan"}

    from gateway.platforms.base import MessageType

    adapter._resolve_sender_profile = _fake_profile
    adapter.get_chat_info = AsyncMock(return_value={"name": "交付群", "type": "group", "raw_mode": "topic"})
    adapter._extract_message_content = AsyncMock(
        return_value=("看下这张截图", MessageType.TEXT, [], [], [], [])
    )
    adapter._fetch_reply_media = AsyncMock(
        return_value=(["/tmp/quoted.png"], ["image/png"], [False], "")
    )

    ev = await adapter.build_forwarded_inbound_event(
        text="看下这张截图",
        open_id="ou_0ee19dca9f6983a1e197aa1685a54ba3",
        user_id="ce8666a5",
        union_id="on_caocan",
        chat_id="oc_topic_group",
        chat_type="group",
        message_id="om_reply_1",
        thread_id="omt_thread_9",
        reply_to_message_id="om_parent_img",
        raw_message_type="text",
        raw_content='{"text":"看下这张截图"}',
        media_expected=True,
    )
    assert ev is not None
    assert ev.media_urls == ["/tmp/quoted.png"]
    assert ev.media_types == ["image/png"]
    assert adapter._thread_anchor_cache.get("omt_thread_9") == "om_reply_1"

    # Inbound context block must expose both real open_id (ou_*) and tenant user_id (ce8666a5)
    block = build_feishu_inbound_context_block(ev.source, session_id="s1")
    assert block is not None
    assert "open_id: ou_0ee19dca9f6983a1e197aa1685a54ba3" in block
    assert "user_id: ce8666a5" in block
    assert "open_id: ce8666a5" not in block


def test_inbound_context_never_mislabels_tenant_user_id_as_open_id():
    from owner.feishu.inbound_context import _OPEN_ID_LOCK, _OPEN_ID_MAP, build_feishu_inbound_context_block

    with _OPEN_ID_LOCK:
        _OPEN_ID_MAP.pop("cold_uid_99", None)
        _OPEN_ID_MAP.pop("on_cold_99", None)
    source = SimpleNamespace(
        user_id="cold_uid_99",
        user_id_alt="on_cold_99",
        chat_id="oc_1",
        user_name="李四",
        chat_type="dm",
    )
    block = build_feishu_inbound_context_block(source)
    assert block is not None
    assert "open_id:" not in block
    assert "user_id: cold_uid_99" in block
    assert "union_id: on_cold_99" in block


@pytest.mark.asyncio
async def test_meeting_invite_routes_to_subprofile_for_bound_inviter(monkeypatch):
    from unittest.mock import AsyncMock

    from gateway.config import PlatformConfig
    from owner.feishu.adapter_patches import apply_all
    from owner.plugin_bridge import feishu_adapter_class

    assert apply_all() is True
    cls = feishu_adapter_class()
    adapter = cls(PlatformConfig(enabled=True))
    adapter._connection_mode = "websocket"
    adapter._is_duplicate = AsyncMock(return_value=False)

    monkeypatch.setattr(
        "owner.feishu.profile_routing.resolve_profile_route",
        lambda chat_id, open_id, chat_type="p2p": ("caocan", "http://127.0.0.1:26040", "k")
        if open_id == "ou_caocan"
        else None,
    )
    routed: list[dict] = []

    async def _fake_route_inbound(adp, **kwargs):
        routed.append(kwargs)
        return True

    monkeypatch.setattr("owner.feishu.profile_routing.try_route_inbound_message", _fake_route_inbound)

    data = {
        "header": {"event_id": "ev_meet_1"},
        "event": {
            "meeting": {"id": "m1", "topic": "交付评审", "meeting_no": "123456789"},
            "inviter": {
                "id": {"open_id": "ou_caocan", "user_id": "ce8666a5", "union_id": "on_caocan"},
                "user_name": "曹灿",
            },
            "invite_time": 1798600000,
        },
    }
    await adapter._handle_owner_meeting_invited(data)
    assert len(routed) == 1
    assert routed[0]["open_id"] == "ou_caocan"
    assert routed[0]["user_id"] == "ce8666a5"
    assert "123456789" in routed[0]["text"]
