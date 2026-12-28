"""C13 approval explainer — 审批卡「命令说明」注入（v2 in-tree adapter 挂点的 v3 替代）。"""

from __future__ import annotations

import asyncio
import types

import pytest


def _prompt():
    from gateway.platforms.base import ExecApprovalPrompt

    return ExecApprovalPrompt(
        chat_id="oc_chat",
        session_key="sk-1",
        text="header\n```bash\nrm -rf /tmp/x\n```\nreason line",
        actions=[("✅", "once", "primary"), ("❌", "deny", "danger")],
        command="rm -rf /tmp/x",
        description="deletes temp dir",
        smart_denied=False,
    )


def test_with_command_explanation_appends_appendix_and_keeps_original(monkeypatch):
    from owner.feishu import approval as feishu_approval
    from owner.explainers import approval as explainers_approval

    async def fake_explain(command, **kwargs):
        assert command == "rm -rf /tmp/x"
        assert kwargs.get("chat_id") == "oc_chat"
        return "删除 /tmp/x 下的临时目录"

    monkeypatch.setattr(explainers_approval, "explain_command", fake_explain)
    prompt = _prompt()
    new = asyncio.run(feishu_approval.with_command_explanation(prompt))

    assert new is not prompt
    assert new.text.startswith(prompt.text)
    assert "删除 /tmp/x 下的临时目录" in new.text
    assert "**命令说明**" in new.text or "**What this does**" in new.text
    # 原对象不变
    assert prompt.text == "header\n```bash\nrm -rf /tmp/x\n```\nreason line"


def test_with_command_explanation_fail_open(monkeypatch):
    from owner.feishu import approval as feishu_approval
    from owner.explainers import approval as explainers_approval

    async def boom(*a, **kw):
        raise RuntimeError("llm down")

    monkeypatch.setattr(explainers_approval, "explain_command", boom)
    prompt = _prompt()
    assert asyncio.run(feishu_approval.with_command_explanation(prompt)) is prompt


def test_owner_mixin_overrides_send_exec_approval_prompt(monkeypatch):
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin
    from owner.feishu import approval as feishu_approval

    seen = {}

    class Base:
        _client = object()

        async def _send_exec_approval_prompt(self, prompt):
            seen["text"] = prompt.text
            return "sent"

    class Adapter(OwnerCardsMixin, Base):
        pass

    async def fake_explain(command, **kwargs):
        return "意图说明"

    pre_warmed = []
    monkeypatch.setattr(
        feishu_approval,
        "pre_warm_sender_from_metadata",
        lambda adapter, meta: pre_warmed.append((adapter, meta)),
    )

    from owner.explainers import approval as explainers_approval

    monkeypatch.setattr(explainers_approval, "explain_command", fake_explain)
    adapter = Adapter()
    out = asyncio.run(adapter._send_exec_approval_prompt(_prompt()))
    assert out == "sent"
    assert "意图说明" in seen["text"]
    assert len(pre_warmed) == 1 and pre_warmed[0][0] is adapter


def test_owner_mixin_skips_explainer_when_client_disconnected(monkeypatch):
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin
    import owner.feishu.approval as feishu_approval

    called = {"explain": False}

    class Base:
        _client = None

        async def _send_exec_approval_prompt(self, prompt):
            return "not-connected"

    class Adapter(OwnerCardsMixin, Base):
        pass

    async def should_not_run(prompt):
        called["explain"] = True
        return prompt

    monkeypatch.setattr(feishu_approval, "with_command_explanation", should_not_run)
    out = asyncio.run(Adapter()._send_exec_approval_prompt(_prompt()))
    assert out == "not-connected"
    assert called["explain"] is False


def test_owner_mixin_swallows_explainer_errors(monkeypatch):
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin

    seen = {}

    class Base:
        _client = object()

        async def _send_exec_approval_prompt(self, prompt):
            seen["text"] = prompt.text
            return "sent"

    class Adapter(OwnerCardsMixin, Base):
        pass

    import owner.feishu.approval as feishu_approval

    async def boom(prompt):
        raise RuntimeError("explainer exploded")

    monkeypatch.setattr(feishu_approval, "with_command_explanation", boom)
    prompt = _prompt()
    out = asyncio.run(Adapter()._send_exec_approval_prompt(prompt))
    assert out == "sent"
    assert seen["text"] == prompt.text
