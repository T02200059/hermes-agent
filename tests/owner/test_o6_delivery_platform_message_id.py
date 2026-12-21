"""[owner] O6: 投递账本记录平台侧消息 id。"""

from __future__ import annotations
from owner.plugin_bridge import feishu_platform


def _record(oid="ob-1"):
    from gateway import delivery_ledger as dl
    from gateway.platforms.base import Platform

    dl.record_obligation(
        obligation_id=oid, session_key="s", platform=feishu_platform().value,
        chat_id="c", thread_id=None, content="hi",
    )
    return dl


def test_mark_delivered_records_platform_message_id(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    dl = _record()
    assert dl.platform_message_id_for("ob-1") is None
    dl.mark_delivered("ob-1", "om_abc123")
    assert dl.platform_message_id_for("ob-1") == "om_abc123"


def test_a_later_send_without_id_keeps_the_recorded_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    dl = _record()
    dl.mark_delivered("ob-1", "om_abc123")
    dl.mark_delivered("ob-1")          # 重投未带回 id
    dl.mark_delivered("ob-1", "")      # 空串等价于没有
    assert dl.platform_message_id_for("ob-1") == "om_abc123"


def test_a_new_id_replaces_the_old_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    dl = _record()
    dl.mark_delivered("ob-1", "om_first")
    dl.mark_delivered("ob-1", "om_second")
    assert dl.platform_message_id_for("ob-1") == "om_second"


def test_unknown_obligation_has_no_id(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from gateway import delivery_ledger as dl
    assert dl.platform_message_id_for("nope") is None
