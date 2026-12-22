"""展示层翻译：插件自动更新通知（英文原文保留为源/匹配键）。"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from agent import i18n
from hermes_cli import plugins_cadence as cad
from owner.i18n.plugin_notices import translate_plugin_notice


@pytest.fixture
def use_language(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def _set(lang: str) -> None:
        monkeypatch.setenv("HERMES_LANGUAGE", lang)
        i18n.reset_language_cache()
        assert i18n.get_language() == lang

    yield _set
    i18n.reset_language_cache()


UPDATED = (
    "✓ Plugins updated automatically: hermes-mobile-app-connector (49283ed8 → 104633df), "
    "openviking (e855796c → 69cfdc1d). Turn this off with `hermes plugins auto-update off`."
)
UPDATED_ZH = (
    "✓ 插件已自动更新：hermes-mobile-app-connector（49283ed8 → 104633df）、"
    "openviking（e855796c → 69cfdc1d）。如需关闭，请运行 `hermes plugins auto-update off`。"
)


def test_updated_line_zh_keeps_names_revisions_and_command(use_language):
    use_language("zh")
    zh = translate_plugin_notice(UPDATED)
    assert zh == UPDATED_ZH
    assert zh.startswith("✓")
    for token in (
        "hermes-mobile-app-connector", "49283ed8 → 104633df",
        "openviking", "e855796c → 69cfdc1d",
        "`hermes plugins auto-update off`",
    ):
        assert token in zh
    assert "Plugins updated automatically" not in zh


def test_updated_line_without_revisions_zh(use_language):
    use_language("zh")
    en = "✓ Plugins updated automatically: foo, bar. Turn this off with `hermes plugins auto-update off`."
    assert translate_plugin_notice(en) == (
        "✓ 插件已自动更新：foo、bar。如需关闭，请运行 `hermes plugins auto-update off`。"
    )


def test_en_passthrough_and_unknown_fail_open(use_language):
    use_language("en")
    assert translate_plugin_notice(UPDATED) == UPDATED

    use_language("zh")
    other = "Plugin update for demo needs your review; nothing was changed. (detail)"
    assert translate_plugin_notice(other) == other
    assert translate_plugin_notice("") == ""
    assert translate_plugin_notice(None) == ""


def test_cadence_notice_lines_round_trip(use_language):
    use_language("zh")
    rev_a, rev_b = "e855796c" + "0" * 32, "69cfdc1d" + "0" * 32
    outcome = {"name": "openviking", "status": "updated", "current": rev_a, "latest": rev_b}
    (_, line), = cad._notice_lines([outcome], {})
    assert line == (
        "✓ Plugins updated automatically: openviking (e855796c → 69cfdc1d). "
        "Turn this off with `hermes plugins auto-update off`."
    )
    assert translate_plugin_notice(line) == (
        "✓ 插件已自动更新：openviking（e855796c → 69cfdc1d）。如需关闭，请运行 `hermes plugins auto-update off`。"
    )


def test_told_once_lines_zh_keep_name_command_and_detail(use_language):
    use_language("zh")
    review = (
        "Plugin update for notes needs your review; nothing was changed. "
        "Run `hermes plugins update notes` in a terminal. (New hook)"
    )
    assert translate_plugin_notice(review) == (
        "插件 notes 的更新需要你审核，未做任何更改。"
        "请在终端中运行 `hermes plugins update notes`。（New hook）"
    )
    newer = (
        "Plugin update for demo needs a newer Hermes; nothing was changed. "
        "Run `hermes update`, and it applies on the next check. (requires_hermes: 2.0)"
    )
    assert translate_plugin_notice(newer) == (
        "插件 demo 的更新需要更新版本的 Hermes，未做任何更改。"
        "请运行 `hermes update`，它会在下次检查时应用。（requires_hermes: 2.0）"
    )
    failed = (
        "Plugin update for demo could not be applied automatically. "
        "Run `hermes plugins update demo` in a terminal to see why. (RuntimeError: boom)"
    )
    assert translate_plugin_notice(failed) == (
        "插件 demo 的更新无法自动应用。"
        "请在终端中运行 `hermes plugins update demo` 查看原因。（RuntimeError: boom）"
    )


def test_startup_warning_hook_translates_cli_and_notice_paths(use_language):
    use_language("zh")
    from agent.status_output import StatusOutputMixin

    class _Cli(StatusOutputMixin):
        platform = "cli"

        def __init__(self):
            self.warnings: list[str] = []

        def _emit_warning(self, message: str) -> None:
            self.warnings.append(message)

    cli = _Cli()
    cli._emit_startup_warning(UPDATED)
    assert cli.warnings == [UPDATED_ZH]

    class _Driver(StatusOutputMixin):
        platform = "desktop"
        notice_callback = object()

        def __init__(self):
            self.notices: list[Any] = []

        def _emit_notice(self, notice: Any) -> None:
            self.notices.append(notice)

    driver = _Driver()
    driver._emit_startup_warning(UPDATED)
    assert [n.text for n in driver.notices] == [UPDATED_ZH]
    assert driver.notices[0].level == "success"


def test_config_set_live_note_translates_kept_notice(use_language, monkeypatch, tmp_path):
    use_language("zh")
    import hermes_constants
    from hermes_cli import gateway, gateway_platform_live as live, left_core_migration

    monkeypatch.setattr(live, "_can_change_a_platform", lambda _key: True)
    monkeypatch.setattr(
        live, "reconcile_running_gateway_platforms",
        lambda *_a, **_k: {"reason": "config_unreadable", "error": "boom"},
    )
    monkeypatch.setattr(left_core_migration, "claim_kept_notices", lambda: [UPDATED])
    monkeypatch.setattr(gateway, "_current_profile_name", lambda: "default")
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)

    note = live.config_set_live_note("platforms.feishu.enabled")
    assert note is not None
    assert f"  {UPDATED_ZH}" in note
    assert "Plugins updated automatically" not in note


def test_official_english_source_unchanged():
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "hermes_cli" / "plugins_cadence.py"
    text = src.read_text(encoding="utf-8")
    assert "✓ Plugins updated automatically: {names}. " in text
    assert "Turn this off with `hermes plugins auto-update off`." in text
