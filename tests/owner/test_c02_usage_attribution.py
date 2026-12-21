"""[owner] C02: token 用量行按自定义供应商归因。"""

from __future__ import annotations

import sqlite3


def _store(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from persistence_assembly import open_persistence, profile_scope
    from persistence.conversation.sessions import NewSession

    store = open_persistence(profile_scope(home=str(tmp_path)))
    store.sessions.create(NewSession(session_id="s1", source="feishu"))
    return store


def _delta(*, owner=None, tokens=3):
    from persistence.conversation.usage import BillingRoute, TokenCounts, UsageDelta

    return UsageDelta(
        tokens=TokenCounts(input_tokens=tokens),
        route=BillingRoute(model="xy-pro", billing_provider="custom"),
        owner_provider_name=owner,
        api_call_count=1,
    )


def _rows(tmp_path):
    con = sqlite3.connect(tmp_path / "state.db")
    con.row_factory = sqlite3.Row
    try:
        return con.execute(
            "SELECT model, input_tokens, owner_provider_name FROM session_model_usage"
        ).fetchall()
    finally:
        con.close()


def test_usage_row_carries_owner_provider_name(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.usage.queue_usage("s1", _delta(owner="xfyun"))
    store.usage.flush_usage()
    store.close()

    rows = _rows(tmp_path)
    assert rows and rows[0]["owner_provider_name"] == "xfyun"
    assert rows[0]["model"] == "xy-pro"


def test_later_delta_without_owner_keeps_the_recorded_one(tmp_path, monkeypatch):
    store = _store(tmp_path, monkeypatch)
    store.usage.queue_usage("s1", _delta(owner="xfyun"))
    store.usage.queue_usage("s1", _delta(owner=None, tokens=2))
    store.usage.flush_usage()
    store.close()

    rows = _rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["owner_provider_name"] == "xfyun"
    assert rows[0]["input_tokens"] == 5
