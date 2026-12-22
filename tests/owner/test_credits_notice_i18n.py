"""展示层翻译：额度 / 用量窗口 AgentNotice 文案（英文原文保留为源/匹配键）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from agent import i18n
from owner.i18n.credits_notices import translate_credits_notice


@pytest.fixture
def use_language(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def _set(lang: str) -> None:
        monkeypatch.setenv("HERMES_LANGUAGE", lang)
        i18n.reset_language_cache()
        assert i18n.get_language() == lang

    yield _set
    i18n.reset_language_cache()


def test_window_approach_and_reset_tokens(use_language):
    use_language("zh")
    assert translate_credits_notice("⚠ 90% of your weekly limit used · resets Thu 09:00") == (
        "⚠ 已使用每周限额的 90% · 将于 Thu 09:00 重置"
    )
    assert translate_credits_notice("⚠ 50% of your daily limit used · resets 15:56") == (
        "⚠ 已使用每日限额的 50% · 将于 15:56 重置"
    )
    assert translate_credits_notice("⚠ 75% of your monthly limit used · resets Nov 3") == (
        "⚠ 已使用每月限额的 75% · 将于 Nov 3 重置"
    )
    assert translate_credits_notice("⚠ 90% of your weekly limit used") == (
        "⚠ 已使用每周限额的 90%"
    )
    assert translate_credits_notice(
        "⚠ 90% of your weekly limit used · resets shortly"
    ) == "⚠ 已使用每周限额的 90% · 即将重置"
    assert translate_credits_notice(
        "⚠ 90% of your weekly limit used · resets the next reset"
    ) == "⚠ 已使用每周限额的 90% · 待下次重置"


def test_usage_band_and_depleted_paused_lines(use_language):
    use_language("zh")
    assert translate_credits_notice("⚠ You've used $4.50 of your $10.00 cap") == (
        "⚠ 已使用 $4.50（上限 $10.00）"
    )
    assert translate_credits_notice("• You've used $? of your $? cap") == (
        "• 已使用 $?（上限 $?）"
    )
    assert translate_credits_notice("✕ Credit access paused · run /billing topup to top up") == (
        "✕ 额度访问已暂停 · 运行 /billing topup 充值"
    )
    assert translate_credits_notice(
        "✕ Included usage paused · your subscription payment failed · "
        "update your card, or add credits in /billing topup to keep going"
    ) == (
        "✕ 包含的用量已暂停 · 你的订阅扣款失败 · "
        "请更新银行卡，或在 /billing topup 中添加额度以继续使用"
    )
    assert translate_credits_notice(
        "✕ Included usage paused · see Billing in the Portal, or "
        "add credits in /billing topup to keep going"
    ) == "✕ 包含的用量已暂停 · 请在门户的 Billing 中查看，或在 /billing topup 中添加额度以继续使用"


def test_hard_stop_and_payg_lines_keep_limit_names_and_actions(use_language):
    use_language("zh")
    assert translate_credits_notice(
        "✕ You've hit your weekly limit · resets Tue 09:00 · /billing topup to add credits"
    ) == "✕ 已达每周限额 · 将于 Tue 09:00 重置 · 运行 /billing topup 添加额度"
    assert translate_credits_notice(
        "✕ You've hit your monthly large-model limit · resets Nov 3 · "
        "turn on Keep going in /billing topup · auto top-up is on"
    ) == (
        "✕ 已达每月大模型限额 · 将于 Nov 3 重置 · "
        "在 /billing topup 中开启「用额度继续」 · 自动充值已开启"
    )
    assert translate_credits_notice(
        "• You've hit your weekly limit · resets Tue 09:00 · now using credits"
    ) == "• 已达每周限额 · 将于 Tue 09:00 重置 · 现在使用额度"
    assert translate_credits_notice(
        "• You've hit your monthly large-model limit · large models now use credits · auto top-up is on"
    ) == "• 已达每月大模型限额 · 大模型现在使用额度 · 自动充值已开启"
    assert translate_credits_notice("• Now using credits") == "• 现在使用额度"
    assert translate_credits_notice("• Grant spent · $12.00 top-up left") == (
        "• 赠金额度已用完 · 剩余充值余额 $12.00"
    )
    assert translate_credits_notice("✓ Credit access restored") == "✓ 额度访问已恢复"


def test_en_passthrough_and_unknown_fail_open(use_language):
    use_language("en")
    en = "✓ Credit access restored"
    assert translate_credits_notice(en) == en

    use_language("zh")
    unknown = "• Some brand new credits line"
    assert translate_credits_notice(unknown) == unknown
    assert translate_credits_notice("") == ""
    assert translate_credits_notice(None) == ""


def test_emit_notice_hook_translates_credits_toast(use_language):
    use_language("zh")
    from agent.credits_tracker import AgentNotice
    from agent.status_output import StatusOutputMixin

    class _Cli(StatusOutputMixin):
        platform = "cli"

        def __init__(self):
            self.notices: list[Any] = []
            self.notice_callback = self.notices.append

    cli = _Cli()
    cli._emit_notice(AgentNotice(
        text="✓ Credit access restored", level="success", kind="ttl",
        ttl_ms=8000, key="credits.restored", id="credits.restored",
    ))
    assert [n.text for n in cli.notices] == ["✓ 额度访问已恢复"]
    assert cli.notices[0].key == "credits.restored"
    assert cli.notices[0].level == "success"


def test_official_english_source_unchanged():
    src = Path(__file__).resolve().parents[2] / "agent" / "credits_tracker.py"
    text = src.read_text(encoding="utf-8")
    assert 'text="✓ Credit access restored"' in text
    assert "Grant spent" in text
    assert "Credit access paused" in text
