"""[owner] C13 plain — turn boundary + notice isolation.

``/plain`` is manual and repeatable: a user fires it several times in a row on the same turn, and
explainer notices (plain / recap / progress) pile up in the transcript as ``role=notice`` rows.
None of that may leak into the next run — not as the question, not as the reply being rewritten,
and not as evidence. These tests pin that isolation.
"""

from __future__ import annotations

import importlib

C = importlib.import_module("owner.explainers.plain.context")


def _u(text):
    return {"role": "user", "content": text}


def _a(text, **extra):
    return {"role": "assistant", "content": text, **extra}


def _t(text):
    return {"role": "tool", "content": text, "tool_name": "terminal"}


def _notice(text, kind="plain"):
    return {"role": "notice", "content": text, "display_kind": kind}


def _turn():
    return [
        _u("同步一下 westcloud"),
        _a("", tool_calls=[{"name": "terminal"}]),
        _t('{"output": "already up to date"}'),
        _a("已同步，本地与远端一致。"),
    ]


def test_bounds_anchor_on_the_reply_not_the_tail():
    msgs = _turn()
    assert C.turn_bounds(msgs) == (0, 3)


def test_trailing_notices_do_not_move_the_bounds():
    msgs = _turn()
    base = C.build_turn_context(msgs)
    for kind in ("plain", "recap", "progress"):
        msgs.append(_notice(f"系统提示：{kind} 正文", kind=kind))
    assert C.turn_bounds(msgs) == (0, 3)
    again = C.build_turn_context(msgs)
    assert again["question"] == base["question"]
    assert again["final"] == base["final"]
    assert again["evidence"] == base["evidence"]


def test_repeated_plain_on_the_same_turn_is_idempotent():
    msgs = _turn()
    first = C.build_turn_context(msgs)
    for _ in range(3):
        msgs.append(_notice("🗣️ 系统提示：判断：需要翻译\n正文：\n- 上一条人话版"))
    assert C.build_turn_context(msgs) == first


def test_notice_inside_the_turn_never_becomes_evidence():
    msgs = [
        _u("同步一下 westcloud"),
        _a("", tool_calls=[{"name": "terminal"}]),
        _t('{"output": "already up to date"}'),
        _notice("🧭 系统提示：正在确认目录状态", kind="progress"),
        _notice("📋 系统提示：会话回顾正文", kind="recap"),
        _a("已同步，本地与远端一致。"),
    ]
    ctx = C.build_turn_context(msgs)
    assert ctx["final"] == "已同步，本地与远端一致。"
    for marker in ("系统提示", "会话回顾", "正在确认"):
        assert marker not in ctx["evidence"]
    # Only real tool rows are counted.
    assert ctx["tool_results"] == 1


def test_notice_is_never_taken_as_the_reply():
    msgs = _turn() + [_notice("🗣️ 系统提示：上一条人话版", kind="plain")]
    ctx = C.build_turn_context(msgs)
    assert ctx["final"] == "已同步，本地与远端一致。"


def test_notice_is_never_taken_as_the_question():
    msgs = [_notice("📋 系统提示：会话回顾", kind="recap")] + _turn()
    ctx = C.build_turn_context(msgs)
    assert ctx["question"] == "同步一下 westcloud"


def test_trailing_unanswered_user_message_is_not_the_question():
    msgs = _turn() + [_u("再帮我看看 node010")]
    ctx = C.build_turn_context(msgs)
    assert ctx["question"] == "同步一下 westcloud"
    assert ctx["final"] == "已同步，本地与远端一致。"


def test_trailing_command_line_is_not_the_question():
    msgs = _turn() + [_u("/plain")]
    ctx = C.build_turn_context(msgs)
    assert ctx["question"] == "同步一下 westcloud"


def test_empty_tool_call_assistant_rows_are_skipped_when_anchoring():
    msgs = [
        _u("同步一下 westcloud"),
        _a("", tool_calls=[{"name": "terminal"}]),
        _t('{"output": "ok"}'),
        _a("已同步。"),
        _a("", tool_calls=[{"name": "terminal"}]),
        _t('{"output": "ok"}'),
    ]
    # The last assistant row carries no text, so the reply stays the earlier one.
    assert C.turn_bounds(msgs) == (0, 3)


def test_no_real_user_turn_yields_no_context():
    assert C.turn_bounds([]) is None
    assert C.build_turn_context([_a("只有助手回复")]) is None
    assert C.build_turn_context([_u("只有提问"), _notice("系统提示")]) is None
