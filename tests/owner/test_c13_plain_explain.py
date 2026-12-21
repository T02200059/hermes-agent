"""[owner] C13 plain — budget/timeout plumbing and retry selection.

The auxiliary model is a reasoning model: it burns completion tokens on reasoning_content before
any content appears, and an empty content makes the call return None — the notice disappears
entirely. So the budget must be a ceiling, never a ration. Length is not enforced at all; the
only corrective retry fires on forbidden identifier leaks.
"""

from __future__ import annotations

import importlib
from unittest.mock import patch

# The package re-exports ``explain`` as a function, which shadows the submodule on a plain import.
E = importlib.import_module("owner.explainers.plain.explain")

_CFG = {"max_output_chars": 1500}


def _out(body: str, verdict: str = "需要翻译") -> str:
    return f"判断：{verdict}\n\n发现问题：\n无\n\n正文：\n{body}\n\n自审：\n无"


def _explain(outputs):
    """Run explain() against a scripted sequence of LLM outputs; return (result, calls)."""
    calls: list[dict] = []
    seq = list(outputs)

    def fake(kind, messages, *, cfg=None, max_tokens=0, max_output_chars=0, route_info=None):
        calls.append({"kind": kind, "max_tokens": max_tokens, "cfg": cfg})
        return seq.pop(0) if seq else None

    with patch.object(E.llm_mod, "call_explainer_llm", side_effect=fake):
        result = E.explain("问题", "证据", "最终回复", level="engineer", cfg=dict(_CFG))
    return result, calls


def test_budget_is_a_ceiling_not_a_ration():
    _result, calls = _explain([_out("- 短要点")])
    assert len(calls) == 1
    # Anything tight enough to "limit" starves the body on a large evidence blob.
    assert calls[0]["max_tokens"] == E._MAX_TOKENS
    assert E._MAX_TOKENS >= 16000


def test_timeout_floor_survives_a_long_reasoning_run():
    _result, calls = _explain([_out("- 短要点")])
    assert calls[0]["cfg"]["timeout_ms"] >= E._MIN_TIMEOUT_MS
    # Measured 19.9s / 29.5s on the two largest real turns, with reasoning runs up to 22k chars —
    # the shared explainer default of 30s would cut those off.
    assert E._MIN_TIMEOUT_MS == 180000


def test_timeout_floor_never_lowers_an_explicit_value():
    assert E._with_timeout_floor({"timeout_ms": 600000})["timeout_ms"] == 600000
    assert E._with_timeout_floor({"timeout_ms": 5000})["timeout_ms"] == E._MIN_TIMEOUT_MS
    assert E._with_timeout_floor({"timeout_ms": "junk"})["timeout_ms"] == E._MIN_TIMEOUT_MS
    assert E._with_timeout_floor({})["timeout_ms"] == E._MIN_TIMEOUT_MS


def test_clean_short_body_is_not_retried():
    result, calls = _explain([_out("- 一次 rebase，历史干净")])
    assert len(calls) == 1
    assert result == _out("- 一次 rebase，历史干净")


def test_forbidden_identifier_triggers_a_retry():
    first = _out("- 提交 a3cefd2 修了这个问题")
    second = _out("- 一次提交修了这个问题")
    result, calls = _explain([first, second])
    assert len(calls) == 2
    assert result == second


def test_over_length_body_is_not_retried():
    # 字数不是硬规则：长度跟着内容走，只有禁项泄漏触发 corrective retry。
    long_body = "- " + "字" * 900
    result, calls = _explain([_out(long_body)])
    assert len(calls) == 1
    assert result == _out(long_body)


def test_retry_that_leaks_the_same_or_more_is_rejected():
    # First body leaks one identifier; a rewrite that leaks two is churn — keep the first.
    first = _out("- 提交 a3cefd2 修了这个问题，历史 " + "字" * 500)
    worse = _out("- 提交 a3cefd2 和 5569c9f")
    result, calls = _explain([first, worse])
    assert len(calls) == 2
    assert result == first


def test_no_rewrite_verdict_short_circuits():
    out = _out("", verdict="不需要翻译")
    result, calls = _explain([out])
    assert len(calls) == 1
    assert result == out


def test_empty_call_returns_none_without_a_retry():
    result, calls = _explain([None])
    assert result is None
    assert len(calls) == 1


def test_retry_gets_the_same_generous_budget():
    first = _out("- 提交 a3cefd2 修了这个问题")
    second = _out("- 一次提交修了这个问题")
    _result, calls = _explain([first, second])
    assert calls[1]["max_tokens"] == calls[0]["max_tokens"] == E._MAX_TOKENS


def test_forbidden_hits_detects_concrete_leaks():
    hits = E.forbidden_hits("提交 a3cefd2，跑 `git pull --rebase`，见 owner/explainers/plain/explain.py:42")
    assert "a3cefd2" in hits
    assert any("git pull --rebase" in h for h in hits)
    # File paths / file:line are allowed (2026-12-08) — they help the reader locate things.
    assert not any("explain.py" in h for h in hits)
    assert E.forbidden_hits("改了 `owner/explainers/plain/prompt.py` 的档位表") == []
    assert E.forbidden_hits("一次 rebase，历史干净，代价是标识变了") == []


def test_forbidden_hits_deduplicates_and_keeps_order():
    hits = E.forbidden_hits("a3cefd2 与 a3cefd2")
    assert hits == ["a3cefd2"]


def test_format_delivery_spreads_lines_for_feishu_card():
    # Feishu card markdown collapses single newlines inside a paragraph — without this,
    # the marker-free 正文 sections all run together into one blob (实测).
    # Natural paragraphing: blank lines between plain-text blocks, but list items stay
    # tight and glued to their label line.
    import re as _re

    from owner.explainers.plain.prompt import PREFIX, format_delivery

    out = (
        "判断：需要翻译\n\n发现问题：\n1. 【猜测】x → y\n2. 【错误】a → b\n\n"
        "正文：\n结论：c\n为什么：d\n为什么：e\n\n待你决策：\nA e\nB f\n自审：g"
    )
    text = format_delivery(out)
    assert text.startswith(PREFIX)
    body = text[len(PREFIX):]
    list_item = _re.compile(r"^\s*\d+\.\s")
    for para in body.split("\n\n"):
        non_blank = [ln for ln in para.split("\n") if ln.strip()]
        if len(non_blank) > 1:
            # Only a "发现问题：" style label glued to its list items may share a block.
            assert all(list_item.match(ln) for ln in non_blank[1:]) and non_blank[
                0
            ].rstrip().endswith("："), f"paragraph merged non-list lines: {para!r}"
    # 发现问题 label + its numbered items render as one tight block.
    assert "发现问题：\n1. 【猜测】x → y\n2. 【错误】a → b" in body
    # Plain-text lines each get their own paragraph.
    assert "\n\n结论：c" in body and "\n\n为什么：e" in body and "\n\n自审：g" in body
