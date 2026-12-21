"""[owner] C01: 永久放行（Always）默认关闭，且旧点击不会铸出永久授权。"""

from __future__ import annotations


def test_policy_defaults_off(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from owner.approval.permanent_policy import gate_allow_permanent, get_allow_permanent

    assert get_allow_permanent() is False
    assert gate_allow_permanent(True) is False
    assert gate_allow_permanent(False) is False


def test_policy_can_be_enabled(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from owner.approval import permanent_policy

    monkeypatch.setattr(permanent_policy, "get_allow_permanent", lambda: True)
    assert permanent_policy.gate_allow_permanent(True) is True
    assert permanent_policy.gate_allow_permanent(False) is False


def test_always_degrades_to_session_when_policy_off(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from owner.approval.permanent_policy import sanitize_permanent_choice

    assert sanitize_permanent_choice("always") == "session"
    assert sanitize_permanent_choice("session") == "session"
    assert sanitize_permanent_choice("once") == "once"


def test_always_kept_when_policy_on(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from owner.approval import permanent_policy

    monkeypatch.setattr(permanent_policy, "get_allow_permanent", lambda: True)
    assert permanent_policy.sanitize_permanent_choice("always") == "always"
