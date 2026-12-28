"""C13 english explainer — session_key 推导 + session_id 路由兜底（v2→v3 迁移缺口）。

v3 官方 ``pre_gateway_dispatch`` 只传 ``event`` + ``gateway``（不带 session_key），而
``transform_llm_output`` 只带 ``agent.session_id``；缺口导致路由表空 → chat_id 空 → 静默 skip。
"""

from __future__ import annotations

import types

import pytest


def _event():
    src = types.SimpleNamespace(platform="feishu", chat_id="oc_chat", thread_id="", message_id="om_1")
    return types.SimpleNamespace(source=src, message_id="om_1", thread_id="")


def test_pre_dispatch_derives_session_key_from_gateway_and_registers_route():
    from owner.explainers.english import hook

    hook._SESSION_ROUTES.clear()
    hook._GATEWAY_REF = None

    entry = types.SimpleNamespace(session_id="sid-1", session_key="agent:main:feishu:dm:oc_chat")
    store = types.SimpleNamespace(
        lookup_by_session_key=lambda key: entry,
        lookup_by_session_id=lambda sid: entry,
    )
    gw = types.SimpleNamespace(
        adapters={},
        session_store=store,
        _session_key_for_source=lambda source: "agent:main:feishu:dm:oc_chat",
    )
    hook._on_pre_gateway_dispatch(event=_event(), gateway=gw)

    # 路由按推导出的 session_key 登记，且按 session_id 也留了别名
    assert hook._lookup_route("agent:main:feishu:dm:oc_chat", "feishu")[1] == "oc_chat"
    assert hook._lookup_route("sid-1", "feishu")[1] == "oc_chat"


def test_route_for_session_id_resolves_from_session_entry_origin():
    from owner.explainers.english import hook

    hook._SESSION_ROUTES.clear()
    origin = types.SimpleNamespace(platform="feishu", chat_id="oc_chat2", thread_id="", message_id="om_9")
    entry = types.SimpleNamespace(session_id="sid-2", session_key="agent:main:feishu:dm:oc_chat2", origin=origin)
    store = types.SimpleNamespace(lookup_by_session_id=lambda sid: entry if sid == "sid-2" else None)
    hook._GATEWAY_REF = types.SimpleNamespace(session_store=store)

    route = hook._route_for_session_id("sid-2")
    assert route is not None and route[1] == "oc_chat2"
    assert hook._lookup_route("sid-2", "feishu")[1] == "oc_chat2"


def test_transform_falls_back_to_session_store_and_dispatches_a_side_channel(monkeypatch):
    from owner.explainers.english import hook

    hook._SESSION_ROUTES.clear()
    origin = types.SimpleNamespace(platform="feishu", chat_id="oc_after_restart", thread_id="", message_id="om_1")
    entry = types.SimpleNamespace(session_id="sid-3", session_key="a:main:feishu:dm:oc_after_restart", origin=origin)
    store = types.SimpleNamespace(lookup_by_session_id=lambda sid: entry if sid == "sid-3" else None)
    hook._GATEWAY_REF = types.SimpleNamespace(session_store=store)

    captured: dict = {}

    def fake_bg(**kwargs):
        captured.update(kwargs)

    class _Thread:
        def __init__(self, *, target=None, kwargs=None, **rest):
            self.target, self.kwargs = target, kwargs or {}
            captured["thread_kwargs"] = dict(kwargs or {})

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(hook, "display_language_is_chinese", lambda: True)
    monkeypatch.setattr(hook, "looks_like_english_reply", lambda text: {"reason": "stub"})
    monkeypatch.setattr(hook, "resolve_enabled", lambda *a, **kw: True)
    monkeypatch.setattr(hook, "load_kind_config", lambda kind: {"timeout_ms": 30000})
    monkeypatch.setattr(hook, "_should_skip_recent", lambda sid, text: False)
    monkeypatch.setattr(hook, "_bg_translate_and_send", fake_bg)
    monkeypatch.setattr(hook, "threading", types.SimpleNamespace(Thread=_Thread))

    hook._on_transform_llm_output("hello there, this is an english reply", session_id="sid-3", platform="feishu")

    assert captured.get("started") is True
    tk = captured["thread_kwargs"]
    assert tk["chat_id"] == "oc_after_restart"
    assert tk["session_id"] == "sid-3"


def test_session_routes_bounded_and_no_substring_cross_hit(monkeypatch):
    from owner.explainers.english import hook

    hook._SESSION_ROUTES.clear()
    monkeypatch.setattr(hook, "_SESSION_ROUTES_MAX", 3)

    with hook._ROUTE_LOCK:
        for i in range(5):
            hook._remember_route_locked(f"agent:main:feishu:group:oc_g:topic_{i}", ("feishu", f"oc_{i}", f"t_{i}", ""))
    assert len(hook._SESSION_ROUTES) == 3
    assert "agent:main:feishu:group:oc_g:topic_0" not in hook._SESSION_ROUTES
    assert "agent:main:feishu:group:oc_g:topic_4" in hook._SESSION_ROUTES
    # 子串不误命中（避免群聊与话题会话串路由）
    assert hook._lookup_route("oc_g", "feishu")[1] == ""
    assert hook._lookup_route("topic_4", "feishu")[1] == ""
