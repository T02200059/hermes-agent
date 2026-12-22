"""展示层翻译：kept startup / 迁移通知（插件依赖、left-core、memory provider、浏览器配置）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from agent import i18n
from owner.i18n.startup_notices import translate_startup_notice


@pytest.fixture
def use_language(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def _set(lang: str) -> None:
        monkeypatch.setenv("HERMES_LANGUAGE", lang)
        i18n.reset_language_cache()
        assert i18n.get_language() == lang

    yield _set
    i18n.reset_language_cache()


def test_plugin_dependency_warning_keeps_name_deps_and_command(use_language):
    use_language("zh")
    en = (
        "⚠ Plugin 'notes' is enabled but failed to load: its Python dependencies are missing "
        "from the environment Hermes runs in (lark-oapi>=1.7.5). Run `hermes pm repair`, then "
        "restart Hermes."
    )
    assert translate_startup_notice(en) == (
        "⚠ 插件「notes」已启用但加载失败：Hermes 运行环境缺少其 Python 依赖"
        "（lark-oapi>=1.7.5）。请运行 `hermes pm repair`，然后重启 Hermes。"
    )
    en2 = (
        "⚠ Plugin 'notes' is loaded but will fail when used: its Python dependencies are "
        "missing from the environment Hermes runs in (x). Run `hermes pm repair`, then "
        "restart Hermes."
    )
    zh2 = translate_startup_notice(en2)
    assert "已加载但使用时将失败" in zh2 and "`hermes pm repair`" in zh2


def test_left_core_success_keeps_names_and_unchanged_text(use_language):
    use_language("zh")
    unchanged = "your Spotify login, the spotify toolset and the spotify_* tools are unchanged; " \
                "`hermes auth spotify` is now `hermes spotify login`"
    en = (
        "✓ Spotify moved out of core — installed the 'spotify' plugin from the catalog "
        f"({unchanged})."
    )
    zh = translate_startup_notice(en)
    assert zh == (
        "✓ Spotify 已从 core 迁出——已从目录安装 'spotify' 插件"
        "（你的 Spotify 登录、spotify 工具集与 spotify_* 工具保持不变；"
        "`hermes auth spotify` 现在改为 `hermes spotify login`）。"
    )
    default_en = (
        "✓ Installed the 'feishu' plugin from the catalog for Feishu / Lark, which this profile "
        "is set up for (FEISHU_* settings, platforms.feishu, FEISHU_HOME_CHANNEL and the "
        "feishu_doc_read / feishu_drive_* tool names are unchanged)."
    )
    zh_default = translate_startup_notice(default_en)
    assert zh_default.startswith("✓ 已从目录安装 'feishu' 插件，供此配置中已启用的 Feishu / Lark 使用")
    assert "FEISHU_* 设置" in zh_default and "保持不变" in zh_default


def test_left_core_warning_and_failure_lines_keep_commands(use_language):
    use_language("zh")
    kept_off = ("plugins.disabled lists 'weixin', so it is installed but off: "
                "run `hermes plugins enable weixin` to turn it on.")
    en = (
        "⚠ Weixin moved out of core into the 'weixin' plugin, which this profile has, "
        f"but {kept_off}"
    )
    zh = translate_startup_notice(en)
    assert "⚠ Weixin 已从 core 迁出为 'weixin' 插件；此配置已包含该插件，但" in zh
    assert "plugins.disabled 列出了 'weixin'" in zh
    assert "`hermes plugins enable weixin`" in zh

    en = (
        "⚠ Spotify is off: the 'spotify' plugin failed to install 3 times in a row, so Hermes now "
        "waits longer between automatic tries instead of retrying at every gateway start. "
        "`hermes plugins install spotify` installs it now and shows the full error."
    )
    zh = translate_startup_notice(en)
    assert "连续安装失败 3 次" in zh
    assert "`hermes plugins install spotify`" in zh

    en = (
        "⚠ Spotify is set up in this profile, but its 'spotify' plugin could not be installed "
        "automatically: download failed. Hermes retries automatically, waiting longer after each "
        "failure; `hermes plugins install spotify` installs it now."
    )
    zh = translate_startup_notice(en)
    assert zh.startswith("⚠ 此配置已启用 Spotify，但其 'spotify' 插件无法自动安装：download failed。")
    assert "`hermes plugins install spotify`" in zh


def test_left_core_background_and_cancelled_and_restart(use_language):
    use_language("zh")
    en = (
        "ℹ Feishu / Lark: the 'feishu' plugin is being installed in the background now; "
        "a running gateway connects it once it is ready (no restart needed)."
    )
    assert translate_startup_notice(en) == (
        "ℹ Feishu / Lark：'feishu' 插件正在后台安装；运行中的网关会在它就绪后自动连接（无需重启）。"
    )
    en = (
        "⚠ Plugin migration cancelled. Profiles already migrated keep their plugin; "
        "run `hermes plugins install <name>` (with `-p <profile>`) for the rest."
    )
    zh = translate_startup_notice(en)
    assert "插件迁移已取消" in zh and "`hermes plugins install <name>`" in zh and "`-p <profile>`" in zh

    en = "Restart the gateway (`hermes gateway restart`) so it serves Feishu / Lark."
    assert translate_startup_notice(en) == (
        "请重启网关（`hermes gateway restart`），以便它提供 Feishu / Lark 服务。"
    )


def test_labs_and_feature_notices_ride_along(use_language):
    use_language("zh")
    en = (
        "  ⚠ Memory provider 'byterover' moved out of core and could not be installed "
        "automatically: network unreachable. Run `hermes plugins install byterover`. "
        "ByteRover is now a Hermes Labs plugin: built by Nous Research, not supported, and "
        "likely not maintained going forward. Fixes from the community are welcome."
    )
    zh = translate_startup_notice(en)
    assert zh.startswith("⚠ 记忆提供方 'byterover' 已从 core 迁出，但无法自动安装：network unreachable。")
    assert "ByteRover 现在是 Hermes Labs 插件" in zh

    en = (
        "⚠ Feishu / Lark moved out of core into the 'feishu' plugin, which this profile has. "
        "This profile sets plugins.isolation: host, where platform adapters cannot load: "
        "Feishu stays off until the profile loads plugins in-process."
    )
    zh = translate_startup_notice(en)
    assert "此配置已包含该插件。" in zh
    assert "此配置设置了 plugins.isolation: host" in zh


def test_memory_provider_lines(use_language):
    use_language("zh")
    en = (
        "  ✓ Memory provider 'openviking' moved out of core — installed its plugin from the "
        "catalog (memory.provider and your stored memories are unchanged; check its settings "
        "with `hermes memory status`)."
    )
    zh = translate_startup_notice(en)
    assert zh.startswith("✓ 记忆提供方 'openviking' 已从 core 迁出——已从目录安装其插件")
    assert "`hermes memory status`" in zh

    en = (
        "  ⚠ Memory provider 'mem0' is turned off: plugins.disabled lists it, so Hermes did not "
        "install its plugin and external memory is off (built-in memory still works). To use it, "
        "run `hermes plugins install mem0`."
    )
    zh = translate_startup_notice(en)
    assert "已关闭：plugins.disabled 列出了它" in zh
    assert "`hermes plugins install mem0`" in zh

    en = (
        "⚠ Memory provider 'mem0' is not installed, so external memory is off for this session. "
        "security.allow_lazy_installs is off, so Hermes did not fetch it: run "
        "`hermes plugins install mem0`."
    )
    zh = translate_startup_notice(en)
    assert "本次会话的外部记忆已关闭" in zh and "security.allow_lazy_installs 已关闭" in zh

    en = (
        "⚠ Memory provider migration cancelled. Profiles already migrated keep their plugin; "
        "run `hermes plugins install <name>` (with `-p <profile>`) for the rest."
    )
    assert "记忆提供方迁移已取消" in translate_startup_notice(en)


def test_browser_config_notice_lines(use_language):
    use_language("zh")
    en = (
        "Removed browser.backend: off — the built-in browser tools are gone and browser_exec is "
        "the browser now; to turn browsing off, disable the `browser` toolset in `hermes tools`."
    )
    assert translate_startup_notice(en) == (
        "已移除 browser.backend: off——内置浏览器工具已移除，现在由 browser_exec 提供浏览器功能；"
        "如需关闭浏览功能，请在 `hermes tools` 中禁用 `browser` 工具集。"
    )
    en = (
        "Pinned browser.user_data_dir to /home/me/.hermes/browser: AGENT_BROWSER_PROFILE=./data "
        "was relative to the directory Hermes ran in; check that the browser logins are there."
    )
    zh = translate_startup_notice(en)
    assert zh == (
        "已将 browser.user_data_dir 固定为 /home/me/.hermes/browser："
        "AGENT_BROWSER_PROFILE=./data 是相对 Hermes 运行目录的路径；"
        "请确认浏览器登录信息仍在该目录中。"
    )


def test_en_passthrough_and_unknown_fail_open(use_language):
    use_language("en")
    en = "✓ Spotify moved out of core — installed the 'spotify' plugin from the catalog (x)."
    assert translate_startup_notice(en) == en

    use_language("zh")
    unknown = "Some brand new startup notice"
    assert translate_startup_notice(unknown) == unknown
    assert translate_startup_notice("") == ""
    assert translate_startup_notice(None) == ""


def test_startup_warning_hook_translates_migration_notice(use_language):
    use_language("zh")
    from agent.status_output import StatusOutputMixin

    en = "Removed browser.backend: off — the built-in browser tools are gone and browser_exec is the browser now; to turn browsing off, disable the `browser` toolset in `hermes tools`."
    zh = "已移除 browser.backend: off——内置浏览器工具已移除，现在由 browser_exec 提供浏览器功能；如需关闭浏览功能，请在 `hermes tools` 中禁用 `browser` 工具集。"

    class _Cli(StatusOutputMixin):
        platform = "cli"

        def __init__(self):
            self.warnings: list[str] = []

        def _emit_warning(self, message: str) -> None:
            self.warnings.append(message)

    cli = _Cli()
    cli._emit_startup_warning(en)
    assert cli.warnings == [zh]


def test_official_english_sources_unchanged():
    root = Path(__file__).resolve().parents[2]
    migrate = (root / "hermes_cli" / "left_core_migration" / "migrate.py").read_text(encoding="utf-8")
    assert "✓ Installed the '{feature.plugin}' plugin from the catalog for {feature.label}" in migrate
    mem = (root / "hermes_cli" / "memory_provider_migration.py").read_text(encoding="utf-8")
    assert "✓ Memory provider '{name}' moved out of core — installed its plugin from the catalog " in mem
    deps = (root / "agent" / "agent_init_plugin_deps.py").read_text(encoding="utf-8")
    assert "dependencies are missing from the environment Hermes runs in" in deps
