"""[owner] C13 — explainer notice persist (role=notice) into messages."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def test_notice_kinds_and_role_constants():
    from owner.explainers.persist import NOTICE_KINDS, NOTICE_ROLE

    assert NOTICE_ROLE == "notice"
    assert NOTICE_KINDS == frozenset({"recap", "progress", "english", "plain"})


def test_persist_notice_rejects_bad_args(tmp_path, monkeypatch):
    from owner.explainers import persist as persist_mod

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert persist_mod.persist_notice("", "recap", "📋 系统提示：x") is None
    assert persist_mod.persist_notice("s1", "approval", "x") is None
    assert persist_mod.persist_notice("s1", "recap", "   ") is None


def _home(tmp_path, monkeypatch, name="hermes_home"):
    home = tmp_path / name
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    from persistence_assembly import open_persistence, profile_scope
    from persistence.conversation.sessions import NewSession

    store = open_persistence(profile_scope(home=str(home)))
    return home, store, NewSession


def _rows(home, sql, params=(), *, write=False):
    con = sqlite3.connect(home / "state.db")
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.commit()
        con.close()


def test_persist_notice_writes_row_and_provider(tmp_path, monkeypatch):
    from owner.explainers.persist import persist_notice

    home, store, NewSession = _home(tmp_path, monkeypatch)
    store.sessions.create(NewSession(session_id="sess-notice-1", source="test"))

    row_id = persist_notice(
        "sess-notice-1",
        "recap",
        "📋 系统提示：做到哪了；下一步接回归。",
        provider="custom:Damodel",
        model="xy-pro",
        task="recap_explainer",
        trigger="manual",
        platform_message_id="om_test_1",
        extra_meta={"user_turns": 4},
    )
    assert isinstance(row_id, int) and row_id > 0

    row = _rows(
        home,
        "SELECT role, content, display_kind, display_metadata, owner_provider_name, "
        "platform_message_id, active FROM messages WHERE id = ?",
        (row_id,),
    )[0]
    assert row["role"] == "notice"
    assert row["display_kind"] == "recap"
    assert row["content"].startswith("📋 系统提示：")
    assert row["owner_provider_name"] == "damodel"
    assert row["platform_message_id"] == "om_test_1"
    assert row["active"] == 1
    meta = json.loads(row["display_metadata"])
    assert meta["explainer_kind"] == "recap"
    assert meta["provider"] == "damodel"
    assert meta["model"] == "xy-pro"
    assert meta["task"] == "recap_explainer"
    assert meta["trigger"] == "manual"
    assert meta["user_turns"] == 4


def test_persist_progress_and_english_kinds(tmp_path, monkeypatch):
    from owner.explainers.persist import persist_notice

    home, store, NewSession = _home(tmp_path, monkeypatch)
    store.sessions.create(NewSession(session_id="sess-2", source="test"))
    pid = persist_notice(
        "sess-2", "progress", "🧭 系统提示：正在跑契约测试。",
        provider="damodel", model="flash", trigger="tick",
    )
    eid = persist_notice(
        "sess-2", "english", "🔤 系统提示：部署已完成。",
        provider="damodel", model="flash", trigger="reply",
    )
    assert pid and eid
    kinds = {
        r["display_kind"]
        for r in _rows(
            home,
            "SELECT display_kind FROM messages WHERE session_id = ? AND role = 'notice'",
            ("sess-2",),
        )
    }
    assert kinds == {"progress", "english"}


def test_notice_excluded_from_model_resume():
    """resume 的模型历史投影必须过滤 role=notice（读侧 SQL 层不变量）。

    persistence 的 resume 投影只有 store 内部持有 holder 才能调用，这里守住源头：
    ``get_resume_conversations`` 的模型投影过滤里必须同时排除 session_meta 与 notice。
    """
    import inspect
    from persistence.sqlite.conversation._store import messages as _m

    src = inspect.getsource(_m.get_resume_conversations)
    assert '"session_meta", "notice"' in src or "'session_meta', 'notice'" in src
