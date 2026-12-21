"""C14/P3-degenerate-card: Feishu interactive card for degenerate guard notices.

Covers: DegenerateNotice payload str, card builders, the gateway bridge
(_status_callback_sync owner branch), delivery fallback, click handling
(retry / switch-model / dismiss), and the model_picker retry_after chain.
"""

from __future__ import annotations
from owner.plugin_bridge import feishu_platform

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from owner.feishu import degenerate_card as dc
from owner.stream_guard import DegenerateNotice, DEFAULTS, _build_message


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _mock_card_adapter():
    adapter = MagicMock()
    adapter._card_response.side_effect = (
        lambda card_data=None, **kw: SimpleNamespace(card=card_data)
    )
    adapter._loop_accepts_callbacks = MagicMock(return_value=True)
    return adapter


def _notice(**payload_over):
    payload = {
        "session_id": "s1", "turn_id": "t9", "kind": "text", "model": "glm-5.3",
        "action": "interrupt", "interrupted": True, "stopped": True,
        "streaming_chars": 1205,
        "signals": {"s1_marker_rate": 22.407, "s2_signature_multiple": 14.938,
                    "s3_no_progress": 0, "votes": 2, "s3_solo_trip": False},
    }
    payload.update(payload_over)
    return DegenerateNotice("💡 [stream-guard] 检测到生成退化，已中止本轮生成。", payload)


def _feishu_ctx(adapter, platform):
    source = SimpleNamespace(
        platform=platform, chat_id="oc_1", chat_type="dm", user_id="ou_9",
        user_id_alt=None,
        to_dict=lambda: {"platform": "feishu", "chat_id": "oc_1", "user_id": "ou_9"},
    )
    return SimpleNamespace(
        source=source, _status_adapter=adapter, _status_chat_id="oc_1",
        _status_thread_metadata={"thread_id": "tt1"}, session_key="feishu:dm:ou_9",
    )


# ---------------------------------------------------------------------------
# DegenerateNotice
# ---------------------------------------------------------------------------
def test_degenerate_notice_is_str_with_payload():
    notice = _notice()
    assert isinstance(notice, str)
    assert "生成退化" in notice
    assert notice.payload["session_id"] == "s1"
    assert notice.payload["signals"]["votes"] == 2
    # f-string interpolation (CLI print path) yields a plain str, original kept
    assert isinstance(f"{notice}", str)
    assert not isinstance(f"{notice}", DegenerateNotice)


def test_stream_guard_build_message_returns_notice_with_payload():
    sig = {"s1_marker_rate": 22.407, "s2_signature_multiple": 14.938, "s3_no_progress": 0,
           "votes": 2, "trip": True, "s3_solo_trip": False, "window_chars": 4096}
    msg = _build_message(
        sig, DEFAULTS, kind="text", model="glm-5.3", interrupted=True,
        stopped=True, action="interrupt", session_id="sess-1", turn_id="turn-7",
    )
    assert isinstance(msg, DegenerateNotice)
    assert msg.payload["session_id"] == "sess-1"
    assert msg.payload["turn_id"] == "turn-7"
    assert msg.payload["action"] == "interrupt"
    assert "已中止本轮生成" in msg


# ---------------------------------------------------------------------------
# card builders
# ---------------------------------------------------------------------------
def test_build_degenerate_card_schema_and_buttons():
    card = dc.build_degenerate_card(
        "💡 [stream-guard] 检测到生成退化，已中止本轮生成。",
        {"turn_id": "t9", "model": "glm-5.3"},
        session_key="feishu:dm:ou_9",
        source_dict={"platform": "feishu", "chat_id": "oc_1", "user_id": "ou_9"},
    )
    assert card["schema"] == "2.0"
    assert card["header"]["template"] == "orange"
    elements = card["body"]["elements"]
    assert elements[0]["tag"] == "markdown"
    assert "生成退化" in elements[0]["content"]
    rows = [e for e in elements if e.get("tag") == "column_set"]
    assert len(rows) == 1
    buttons = [col["elements"][0] for col in rows[0]["columns"]]
    assert [b["text"]["content"] for b in buttons] == ["重试", "换模型", "知道了"]
    assert buttons[0]["type"] == "primary"
    values = [b["value"] for b in buttons]
    assert [v["hermes_action"] for v in values] == [
        "degenerate_retry", "degenerate_switch_model", "degenerate_dismiss",
    ]
    for v in values:
        assert v["session_key"] == "feishu:dm:ou_9"
        assert v["turn_id"] == "t9"
        assert v["source_dict"]["chat_id"] == "oc_1"


def test_build_done_card_variants_freeze():
    retry = dc.build_done_card("degenerate_retry", model="glm-5.3", user_name="小明")
    assert retry["header"]["template"] == "green"
    assert "重试" in retry["header"]["title"]["content"]
    assert "小明" in retry["body"]["elements"][0]["content"]
    switch = dc.build_done_card("degenerate_switch_model", model="glm-5.3", user_name="小明")
    assert "当前会话" in switch["body"]["elements"][0]["content"]
    dismiss = dc.build_done_card("degenerate_dismiss")
    assert "知悉" in dismiss["header"]["title"]["content"]
    for card in (retry, switch, dismiss):
        assert not any(
            e.get("tag") in ("button", "column_set")
            for e in card["body"]["elements"]
        )


def test_build_failed_card_reasons():
    for reason in ("missing_source", "unauthorized", "loop_closed",
                   "submit_failed", "providers_unavailable", "picker_failed"):
        card = dc.build_failed_card(reason)
        assert card["header"]["template"] == "orange"
        assert "💡" in card["header"]["title"]["content"]
        assert "/retry" in card["body"]["elements"][0]["content"]


# ---------------------------------------------------------------------------
# gateway bridge
# ---------------------------------------------------------------------------
def test_bridge_non_feishu_returns_false():
    from gateway.config import Platform

    adapter = _mock_card_adapter()
    ctx = _feishu_ctx(adapter, Platform.TELEGRAM)
    spawned = []
    with patch.object(dc, "_spawn_delivery", side_effect=spawned.append):
        assert dc.try_degenerate_card_bridge(object(), ctx, "warn", _notice()) is False
    assert spawned == []


def test_bridge_plain_string_returns_false():
    from gateway.config import Platform

    adapter = _mock_card_adapter()
    ctx = _feishu_ctx(adapter, feishu_platform())
    assert dc.try_degenerate_card_bridge(object(), ctx, "warn", "plain text") is False


def test_bridge_disabled_returns_false():
    from gateway.config import Platform

    adapter = _mock_card_adapter()
    ctx = _feishu_ctx(adapter, feishu_platform())
    with patch.object(dc, "_config", return_value={"enabled": False}):
        assert dc.try_degenerate_card_bridge(object(), ctx, "warn", _notice()) is False


def test_bridge_feishu_notice_takes_over_and_spawns_delivery():
    from gateway.config import Platform

    adapter = _mock_card_adapter()
    ctx = _feishu_ctx(adapter, feishu_platform())
    spawned = []
    with patch.object(dc, "_spawn_delivery", side_effect=spawned.append):
        taken = dc.try_degenerate_card_bridge(object(), ctx, "warn", _notice())
    assert taken is True
    assert len(spawned) == 1
    # The delivery coroutine is _deliver bound with card + fallback text
    coro = spawned[0]
    assert asyncio.iscoroutine(coro)
    coro.close()


@pytest.mark.asyncio
async def test_deliver_card_success_no_fallback():
    adapter = _mock_card_adapter()
    runner = MagicMock()
    runner._schedule = MagicMock()
    card = dc.build_degenerate_card("text", {}, source_dict={})
    with patch(
        "owner.feishu.card_sender.send_card_via_rest",
        AsyncMock(return_value=SimpleNamespace(success=True, message_id="om_1")),
    ):
        await dc._deliver(adapter, runner, "oc_1", card, {}, "fallback text")
    runner._schedule.assert_not_called()


@pytest.mark.asyncio
async def test_deliver_card_failure_falls_back_to_plain_text():
    adapter = _mock_card_adapter()
    adapter.send = AsyncMock()
    runner = MagicMock()
    scheduled = []

    def _capture(coro, log_message):
        scheduled.append((coro, log_message))

    runner._schedule.side_effect = _capture
    card = dc.build_degenerate_card("fallback text", {}, source_dict={})
    with patch(
        "owner.feishu.card_sender.send_card_via_rest",
        AsyncMock(return_value=SimpleNamespace(success=False, error="code 99992402")),
    ):
        await dc._deliver(adapter, runner, "oc_1", card, {}, "fallback text")
    assert len(scheduled) == 1
    # The scheduled coroutine is adapter.send(...) with the plain notice text
    send_coro = scheduled[0][0]
    assert asyncio.iscoroutine(send_coro)
    await send_coro
    adapter.send.assert_awaited_once_with(
        chat_id="oc_1", content="fallback text", metadata={},
    )


# ---------------------------------------------------------------------------
# click handling
# ---------------------------------------------------------------------------
def test_handle_missing_source_dict_returns_failed_card():
    adapter = _mock_card_adapter()
    resp = dc.handle_degenerate_card_action(
        adapter=adapter, event=SimpleNamespace(),
        action_value={"hermes_action": "degenerate_retry"}, loop=object(),
    )
    assert resp.card["header"]["template"] == "orange"
    assert "失败" in resp.card["header"]["title"]["content"]


def test_handle_rejects_foreign_operator():
    adapter = _mock_card_adapter()
    submitted = []
    adapter._submit_on_loop = lambda loop, coro: (submitted.append(coro), True)[1]
    event = SimpleNamespace(operator=SimpleNamespace(open_id="ou_other"))
    source_dict = {"platform": "feishu", "chat_id": "oc_1", "user_id": "ou_9", "chat_type": "dm"}
    with patch("gateway.session.SessionSource") as SS:
        SS.from_dict.return_value = SimpleNamespace(user_id="ou_9", chat_id="oc_1")
        resp = dc.handle_degenerate_card_action(
            adapter=adapter, event=event,
            action_value={"hermes_action": "degenerate_retry", "source_dict": source_dict},
            loop=object(),
        )
    assert submitted == []
    assert resp.card["header"]["template"] == "orange"
    assert "无权" in resp.card["header"]["title"]["content"]


def _run_submitted(adapter, submitted):
    """Run all submitted dispatch coroutines to completion on a fresh loop."""
    for coro in list(submitted):
        asyncio.run(_drain(coro))


async def _drain(coro):
    return await coro


def test_handle_retry_dispatches_synthetic_slash_retry_and_freezes():
    adapter = _mock_card_adapter()
    adapter._handle_message_with_guards = AsyncMock()
    submitted = []

    def _submit(loop, coro):
        submitted.append(coro)
        return True

    adapter._submit_on_loop = _submit
    event = SimpleNamespace(operator=SimpleNamespace(open_id="ou_9"))
    source_dict = {"platform": "feishu", "chat_id": "oc_1", "user_id": "ou_9", "chat_type": "dm"}
    fake_source = SimpleNamespace(user_id="ou_9", chat_id="oc_1")
    with patch("gateway.session.SessionSource") as SS:
        SS.from_dict.return_value = fake_source
        with patch(
            "owner.feishu.sender_name_helpers.operator_display_name",
            return_value="小明",
        ):
            resp = dc.handle_degenerate_card_action(
                adapter=adapter, event=event,
                action_value={
                    "hermes_action": "degenerate_retry",
                    "model": "glm-5.3",
                    "source_dict": source_dict,
                },
                loop=object(),
            )
    assert resp.card["header"]["template"] == "green"
    assert "重试" in resp.card["header"]["title"]["content"]
    assert not any(
        e.get("tag") in ("button", "column_set") for e in resp.card["body"]["elements"]
    )
    # The dispatch synthesizes a /retry COMMAND event through the guards path
    assert len(submitted) == 1
    _run_submitted(adapter, submitted)
    adapter._handle_message_with_guards.assert_awaited_once()
    ev = adapter._handle_message_with_guards.await_args.args[0]
    assert ev.text == "/retry"
    assert ev.source is fake_source


def test_handle_switch_model_sends_picker_with_retry_after():
    adapter = _mock_card_adapter()
    submitted = []

    def _submit(loop, coro):
        submitted.append(coro)
        return True

    adapter._submit_on_loop = _submit
    event = SimpleNamespace(operator=SimpleNamespace(open_id="ou_9"))
    source_dict = {"platform": "feishu", "chat_id": "oc_1", "user_id": "ou_9", "chat_type": "dm"}
    fake_source = SimpleNamespace(
        user_id="ou_9", chat_id="oc_1", chat_type="dm", user_id_alt=None,
    )
    rows = [{"slug": "damodel", "name": "Damodel", "models": ["glm-5.3"]}]
    picker_calls = []
    with patch("gateway.session.SessionSource") as SS:
        SS.from_dict.return_value = fake_source
        with patch(
            "owner.feishu.sender_name_helpers.operator_display_name",
            return_value="小明",
        ):
            resp = dc.handle_degenerate_card_action(
                adapter=adapter, event=event,
                action_value={
                    "hermes_action": "degenerate_switch_model",
                    "model": "glm-5.3",
                    "source_dict": source_dict,
                },
                loop=object(),
            )
    assert resp.card["header"]["template"] == "green"
    assert "选择新模型" in resp.card["header"]["title"]["content"]
    assert len(submitted) == 1

    async def fake_picker(adapter_, *, chat_id, providers, source, metadata, retry_after):
        picker_calls.append({"chat_id": chat_id, "retry_after": retry_after})

    with patch(
        "owner.commands.providers._load_provider_rows", return_value=rows
    ):
        with patch(
            "owner.feishu.model_picker.send_model_picker_card", side_effect=fake_picker
        ):
            _run_submitted(adapter, submitted)
    assert picker_calls == [{"chat_id": "oc_1", "retry_after": True}]


def test_handle_dismiss_freezes_without_dispatch():
    adapter = _mock_card_adapter()
    submitted = []
    adapter._submit_on_loop = lambda loop, coro: (submitted.append(coro), True)[1]
    event = SimpleNamespace(operator=SimpleNamespace(open_id="ou_9"))
    source_dict = {"platform": "feishu", "chat_id": "oc_1", "user_id": "ou_9", "chat_type": "dm"}
    with patch("gateway.session.SessionSource") as SS:
        SS.from_dict.return_value = SimpleNamespace(user_id="ou_9", chat_id="oc_1")
        with patch(
            "owner.feishu.sender_name_helpers.operator_display_name",
            return_value="小明",
        ):
            resp = dc.handle_degenerate_card_action(
                adapter=adapter, event=event,
                action_value={
                    "hermes_action": "degenerate_dismiss",
                    "source_dict": source_dict,
                },
                loop=object(),
            )
    assert submitted == []
    assert resp.card["header"]["template"] == "green"
    assert "知悉" in resp.card["header"]["title"]["content"]


def test_card_action_dispatches_degenerate_actions():
    from owner.feishu import card_action as ca

    adapter = _mock_card_adapter()
    with patch.object(
        dc, "dispatch_degenerate_card_action", return_value="ok"
    ) as handle:
        for action in ("degenerate_retry", "degenerate_switch_model", "degenerate_dismiss"):
            out = ca.dispatch_card_action(
                adapter,
                event=SimpleNamespace(),
                action_value={"hermes_action": action, "source_dict": {}},
                loop=object(),
            )
            assert out == "ok"
    assert handle.call_count == 3


# ---------------------------------------------------------------------------
# model_picker retry_after chain
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_send_model_picker_card_stores_retry_after_flag():
    adapter = MagicMock()
    adapter._model_picker_state = {}
    adapter.send_card = AsyncMock(
        return_value=SimpleNamespace(success=True, message_id="mid-1")
    )
    source = SimpleNamespace(chat_id="oc_x")
    rows = [{"slug": "damodel", "name": "Damodel", "models": ["m"]}]
    await __import__("owner.feishu.model_picker", fromlist=["m"]).send_model_picker_card(
        adapter, chat_id="oc_x", providers=rows, source=source, retry_after=True,
    )
    state = next(iter(adapter._model_picker_state.values()))
    assert state["retry_after"] is True


def test_picker_confirm_retry_after_routes_session_model_then_retry():
    from owner.feishu import model_picker as mp

    source = SimpleNamespace(chat_id="oc_x")
    adapter = MagicMock()
    adapter._model_picker_state = {
        "pid": {
            "providers": [{"slug": "damodel", "models": ["m"]}],
            "source": source,
            "retry_after": True,
        },
    }
    adapter._loop = object()
    submitted = []

    def _submit(_loop, coro):
        submitted.append(coro)
        coro.close()
        return True

    adapter._submit_on_loop = _submit
    with patch(
        "owner.feishu.model_picker.operator_display_name", return_value="用户甲"
    ):
        resp = mp.handle_picker_action(
            adapter=adapter,
            action_value={
                "hermes_model_picker": "confirm",
                "picker_id": "pid",
                "provider": "damodel",
                "model": "m",
            },
            event=SimpleNamespace(operator=SimpleNamespace(open_id="ou_1")),
        )
    assert "pid" not in adapter._model_picker_state
    assert len(submitted) == 1
    assert resp is not None
    card = getattr(resp, "card", None)
    assert card is not None and card.data["header"]["template"] == "green"
    assert "自动重试" in card.data["body"]["elements"][0]["content"]


def test_route_picker_command_sequential_for_list():
    from owner.feishu import model_picker as mp
    from gateway.platforms.base import MessageEvent

    adapter = MagicMock()
    seen_events = []

    async def fake_handler(ev):
        seen_events.append(ev)

    adapter._message_handler = fake_handler
    adapter.send = AsyncMock()

    def _submit(_loop, coro):
        asyncio.run(_drain(coro))
        return True

    adapter._submit_on_loop = _submit
    source = SimpleNamespace(chat_id="oc_x")

    mp._route_picker_command(
        adapter, ["/model m --provider damodel", "/retry"], "ou_1",
        {"source": source},
    )
    assert [ev.text for ev in seen_events] == ["/model m --provider damodel", "/retry"]
    assert all(isinstance(ev, MessageEvent) for ev in seen_events)
