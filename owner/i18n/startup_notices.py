"""Owner display-layer translations for kept startup / migration notices.

Official producers (``hermes_cli/left_core_migration/*``,
``hermes_cli/memory_provider_migration.py``,
``hermes_cli/config_migrations_browser.py``, ``agent/agent_init_plugin_deps.py``)
keep English literals; translate only when rendering to the user. English UI,
unknown strings, and exceptions fail open to the original text.

The leading glyph (``✓`` / ``⚠`` / ``ℹ``), plugin and feature names, config
keys, file paths, commands, counts and raw error details are preserved.
"""

from __future__ import annotations

import re
from typing import Callable, Match, Optional, Pattern, Sequence

from agent.i18n import DEFAULT_LANGUAGE, get_language

_Fmt = Callable[[Match[str]], str]
_Template = tuple[Pattern[str], _Fmt]


def _lang_is_chinese(force_chinese: Optional[bool]) -> bool:
    if force_chinese is not None:
        return bool(force_chinese)
    try:
        return str(get_language() or "").strip().lower().startswith("zh")
    except Exception:
        return False


def _paren(text: str) -> str:
    value = str(text or "").strip()
    return f"（{value}）" if value else ""


def _kept_off_zh(text: str) -> str:
    m = re.fullmatch(
        r"plugins\.disabled lists '(?P<listed>.+)', so it is installed but off: "
        r"run `(?P<cmd>.+)` to turn it on\.",
        text.strip(),
    )
    if not m:
        return text.strip()
    return (
        f"plugins.disabled 列出了 '{m.group('listed')}'，因此插件已安装但处于关闭状态："
        f"运行 `{m.group('cmd')}` 可将其启用。"
    )


def _subject_zh(subject: str) -> str:
    s = subject.strip()
    tail = " is set up in this profile, but its"
    if s.endswith(tail):
        return f"此配置已启用 {s[:-len(tail)]}，但其"
    tail = " moved out of core and its"
    if s.endswith(tail):
        return f"{s[:-len(tail)]} 已从 core 迁出，但其"
    return s


_UNCHANGED_ZH: dict[str, str] = {
    "HASS_TOKEN/HASS_URL, platforms.homeassistant and the ha_* tool names are unchanged":
        "HASS_TOKEN/HASS_URL、platforms.homeassistant 与 ha_* 工具名保持不变",
    "your Spotify login, the spotify toolset and the spotify_* tools are unchanged; "
    "`hermes auth spotify` is now `hermes spotify login`":
        "你的 Spotify 登录、spotify 工具集与 spotify_* 工具保持不变；"
        "`hermes auth spotify` 现在改为 `hermes spotify login`",
    "your Langfuse keys and HERMES_LANGFUSE_* settings are unchanged; the plugin is now "
    "`langfuse` (was observability/langfuse)":
        "你的 Langfuse 密钥与 HERMES_LANGFUSE_* 设置保持不变；"
        "插件现在名为 `langfuse`（原为 observability/langfuse）",
    "the meet_* tools, `hermes meet`, HERMES_MEET_* settings and your meeting files are unchanged; "
    "the plugin is now `google-meet` (was google_meet)":
        "meet_* 工具、`hermes meet`、HERMES_MEET_* 设置与你的会议文件保持不变；"
        "插件现在名为 `google-meet`（原为 google_meet）",
    "`hermes teams-pipeline`, MSGRAPH_* settings, platforms.teams.extra.meeting_pipeline and "
    "teams_pipeline_store.json are unchanged; the plugin is now `teams-pipeline` (was teams_pipeline)":
        "`hermes teams-pipeline`、MSGRAPH_* 设置、platforms.teams.extra.meeting_pipeline 与 "
        "teams_pipeline_store.json 保持不变；插件现在名为 `teams-pipeline`（原为 teams_pipeline）",
    "the conversation tools keep their names; MCP clients change their args to [\"mcp-serve\"]":
        "对话工具名称保持不变；MCP 客户端的参数需改为 [\"mcp-serve\"]",
    "CAMOFOX_URL, the browser.camofox settings and the browser_navigate/browser_click/... tool "
    "names are unchanged; they are the `camofox` toolset now, and core's `browser` toolset "
    "(browser_exec) is turned off in this profile":
        "CAMOFOX_URL、browser.camofox 设置与 browser_navigate/browser_click/... 工具名保持不变；"
        "它们现在属于 `camofox` 工具集，且 core 的 `browser` 工具集（browser_exec）已在此配置中关闭",
    "terminal.backend: singularity, terminal.singularity_image (TERMINAL_SINGULARITY_IMAGE) "
    "and the container_* limits are unchanged":
        "terminal.backend: singularity、terminal.singularity_image（TERMINAL_SINGULARITY_IMAGE）"
        "与 container_* 限制保持不变",
    "`hermes import-agent`, its flags and your import-sync.json sync sources are unchanged":
        "`hermes import-agent`、其参数以及你的 import-sync.json 同步源保持不变",
    "your COPILOT_GITHUB_TOKEN / GH_TOKEN / GITHUB_TOKEN and `hermes auth add copilot` logins, model "
    "names and copilot-acp settings are unchanged":
        "你的 COPILOT_GITHUB_TOKEN / GH_TOKEN / GITHUB_TOKEN 与 `hermes auth add copilot` 登录、"
        "模型名及 copilot-acp 设置保持不变",
    "your GOOGLE_API_KEY / GEMINI_API_KEY, Google AI Ultra sign-in and Gemini model settings are unchanged":
        "你的 GOOGLE_API_KEY / GEMINI_API_KEY、Google AI Ultra 登录与 Gemini 模型设置保持不变",
    "YUANBAO_* settings, platforms.yuanbao, YUANBAO_HOME_CHANNEL and the yb_* tool names are unchanged":
        "YUANBAO_* 设置、platforms.yuanbao、YUANBAO_HOME_CHANNEL 与 yb_* 工具名保持不变",
    "DINGTALK_* settings, platforms.dingtalk and DINGTALK_HOME_CHANNEL are unchanged":
        "DINGTALK_* 设置、platforms.dingtalk 与 DINGTALK_HOME_CHANNEL 保持不变",
    "WECOM_* settings, platforms.wecom and WECOM_HOME_CHANNEL are unchanged":
        "WECOM_* 设置、platforms.wecom 与 WECOM_HOME_CHANNEL 保持不变",
    "WECOM_CALLBACK_* settings and platforms.wecom_callback are unchanged":
        "WECOM_CALLBACK_* 设置与 platforms.wecom_callback 保持不变",
    "WEIXIN_* settings, platforms.weixin, WEIXIN_HOME_CHANNEL, the QR-login account files and "
    "`hermes gateway setup` are unchanged":
        "WEIXIN_* 设置、platforms.weixin、WEIXIN_HOME_CHANNEL、扫码登录账户文件与 "
        "`hermes gateway setup` 保持不变",
    "QQ_*/QQBOT_* settings, platforms.qqbot and QQBOT_HOME_CHANNEL are unchanged":
        "QQ_*/QQBOT_* 设置、platforms.qqbot 与 QQBOT_HOME_CHANNEL 保持不变",
    ("FEISHU_* settings, platforms.feishu, FEISHU_HOME_CHANNEL and the feishu_doc_read / "
     "feishu_drive_* tool names are unchanged"):
        "FEISHU_* 设置、platforms.feishu、FEISHU_HOME_CHANNEL 与 feishu_doc_read / "
        "feishu_drive_* 工具名保持不变",
}

_ISOLATION_LOST_ZH = {
    "the meet_* tools work but `hermes meet` is not available":
        "meet_* 工具可用，但 `hermes meet` 不可用",
    "the plugin cannot attach to the msgraph_webhook platform (platform handlers run only "
    "in-process), so Teams meeting notifications are not processed and `hermes teams-pipeline` "
    "is not available":
        "该插件无法接入 msgraph_webhook 平台（平台处理器仅能在进程内运行），"
        "因此 Teams 会议通知不会被处理，且 `hermes teams-pipeline` 不可用",
}

_ISOLATION_REMEDY_ZH = {
    "your administrator pins plugins.isolation: host (managed config), so ask them to allow in_process":
        "你的管理员已锁定 plugins.isolation: host（托管配置），请联系管理员允许 in_process",
    "set plugins.isolation: in_process to keep it":
        "请设置 plugins.isolation: in_process 以保留该功能",
}

_LABS_RE = re.compile(
    r"\s*(?P<name>[A-Za-z][A-Za-z0-9 _-]*?) is now a Hermes Labs plugin: built by Nous Research, "
    r"not supported, and likely not maintained going forward\. Fixes from the community are welcome\.$"
)

_FEISHU_OVERRIDE_EN = (
    "The community 'hermes-tag' plugin in this profile extends the Feishu adapter Hermes core no "
    "longer ships, so its Feishu override cannot load. The replacement is the official 'feishu' "
    "plugin, which uses the same FEISHU_* settings. Update hermes-tag once it supports the feishu "
    "plugin, or remove it (`hermes plugins remove hermes-tag`)."
)
_FEISHU_OVERRIDE_ZH = (
    "此配置中的社区插件 'hermes-tag' 扩展的是 Hermes core 已不再内置的飞书适配器，"
    "因此其飞书覆盖层无法加载。替代方案是官方 'feishu' 插件，它使用相同的 FEISHU_* 设置。"
    "请在 hermes-tag 支持 feishu 插件后更新它，或将其移除（`hermes plugins remove hermes-tag`）。"
)

_COPILOT_RELOGIN_EN = (
    "This profile's Copilot login came from `gh auth token` or the GitHub/Copilot CLI, which the "
    "plugin no longer reads: run `hermes auth add copilot` to sign in."
)
_COPILOT_RELOGIN_ZH = (
    "此配置的 Copilot 登录来自 `gh auth token` 或 GitHub/Copilot CLI，插件不再读取它们："
    "请运行 `hermes auth add copilot` 重新登录。"
)

_ISOLATION_PLATFORM_RE = re.compile(
    r"^This profile sets plugins\.isolation: host, where platform adapters cannot load: "
    r"(?P<name>QQ Bot|Feishu) stays off until the profile loads plugins in-process\.$"
)
_ISOLATION_NOTICE_RE = re.compile(
    r"^This profile runs with plugins\.isolation: host, where (?P<lost>.+); (?P<remedy>.+)\.$"
)

_LABS_ZH_TEMPLATE = (
    "{name} 现在是 Hermes Labs 插件：由 Nous Research 开发，不提供官方支持，"
    "未来很可能不再维护。欢迎社区提交修复。"
)


def _labs_zh(name: str) -> str:
    return _LABS_ZH_TEMPLATE.format(name=name.strip())


def _extra_zh(text: str) -> str:
    t = str(text or "").strip()
    if not t:
        return ""
    m = _LABS_RE.fullmatch(t)
    if m:
        return _labs_zh(m.group("name"))
    m = _ISOLATION_PLATFORM_RE.fullmatch(t)
    if m:
        return (
            "此配置设置了 plugins.isolation: host，平台适配器无法在该模式下加载："
            f"在配置改为进程内加载插件之前，{m.group('name')} 将保持关闭。"
        )
    m = _ISOLATION_NOTICE_RE.fullmatch(t)
    if m:
        lost = _ISOLATION_LOST_ZH.get(m.group("lost").strip(), m.group("lost").strip())
        remedy = _ISOLATION_REMEDY_ZH.get(m.group("remedy").strip(), m.group("remedy").strip())
        return f"此配置以 plugins.isolation: host 运行，因此 {lost}；{remedy}。"
    if t == "plugins.disabled lists 'weixin', which now turns Weixin off; remove it to keep using Weixin.":
        return "plugins.disabled 列出了 'weixin'，这会使 Weixin 关闭；如要继续使用 Weixin，请将其移除。"
    if t == _FEISHU_OVERRIDE_EN:
        return _FEISHU_OVERRIDE_ZH
    if t == _COPILOT_RELOGIN_EN:
        return _COPILOT_RELOGIN_ZH
    return t


def _unchanged_zh(raw: str) -> str:
    value = raw.strip()
    return _UNCHANGED_ZH.get(value, value)


_TEMPLATES: Sequence[_Template] = (
    # ── agent/agent_init_plugin_deps.py ──────────────────────────────────────
    (
        re.compile(
            r"^⚠ Plugin '(?P<name>.+?)' "
            r"(?P<state>is enabled but failed to load|is loaded but will fail when used): "
            r"its Python dependencies are missing from the environment Hermes runs in "
            r"\((?P<deps>.*)\)\. Run `hermes pm repair`, then restart Hermes\.$"
        ),
        lambda m: (
            f"⚠ 插件「{m.group('name')}」"
            f"{'已启用但加载失败' if m.group('state').startswith('is enabled') else '已加载但使用时将失败'}："
            f"Hermes 运行环境缺少其 Python 依赖（{m.group('deps')}）。"
            "请运行 `hermes pm repair`，然后重启 Hermes。"
        ),
    ),
    # ── left_core_migration/migrate.py ───────────────────────────────────────
    (
        re.compile(
            r"^⚠ (?P<label>.+?) moved out of core into the '(?P<plugin>[^']+)' plugin: "
            r"its per-platform toolset selection could not be kept \((?P<exc>.*)\)\. "
            r"Check `hermes tools`(?P<tail>.*)$"
        ),
        lambda m: _unscoped_zh(m),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?) moved out of core into the '(?P<plugin>[^']+)' plugin, "
            r"which this profile has, but (?P<rest>.+)$"
        ),
        lambda m: (
            f"⚠ {m.group('label')} 已从 core 迁出为 '{m.group('plugin')}' 插件；"
            f"此配置已包含该插件，但{_kept_off_zh(m.group('rest'))}"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?) moved out of core into the '(?P<plugin>[^']+)' plugin, "
            r"which this profile has\. (?P<extra>.+)$"
        ),
        lambda m: (
            f"⚠ {m.group('label')} 已从 core 迁出为 '{m.group('plugin')}' 插件；"
            f"此配置已包含该插件。{_extra_zh(m.group('extra'))}"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?) moved out of core into the '(?P<plugin>[^']+)' plugin, "
            r"which this Hermes cannot find in the plugin catalog yet\. "
            r"Run `(?P<cmd>.+)` once it is listed\.$"
        ),
        lambda m: (
            f"⚠ {m.group('label')} 已从 core 迁出为 '{m.group('plugin')}' 插件，"
            f"但此版本 Hermes 在插件目录中暂时找不到它。待其上架后运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?) is off: the '(?P<plugin>[^']+)' plugin failed to install "
            r"(?P<count>\d+) times in a row, so Hermes now waits longer between automatic tries "
            r"instead of retrying at every gateway start\. "
            r"`(?P<cmd>.+)` installs it now and shows the full error\.$"
        ),
        lambda m: (
            f"⚠ {m.group('label')} 已关闭：'{m.group('plugin')}' 插件连续安装失败 "
            f"{m.group('count')} 次，因此 Hermes 现在会逐次延长自动重试间隔，"
            f"而不是每次网关启动都重试。运行 `{m.group('cmd')}` 可立即安装并查看完整错误。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?) moved out of core into the '(?P<plugin>[^']+)' plugin, "
            r"which this profile does not have, so it is off\. Run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ {m.group('label')} 已从 core 迁出为 '{m.group('plugin')}' 插件，"
            f"但此配置未安装它，因此该功能已关闭。请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^ℹ (?P<label>.+?): the '(?P<plugin>[^']+)' plugin is being installed in the "
            r"background now; (?P<then>.+)\.$"
        ),
        lambda m: (
            f"ℹ {m.group('label')}：'{m.group('plugin')}' 插件正在后台安装；"
            f"{_then_zh(m.group('then'))}。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?): another Hermes process is still installing plugins, so the "
            r"'(?P<plugin>[^']+)' plugin was not installed now\. "
            r"Hermes retries at the next start; `(?P<cmd>.+)` installs it now\.$"
        ),
        lambda m: (
            f"⚠ {m.group('label')}：另一个 Hermes 进程仍在安装插件，因此 '{m.group('plugin')}' "
            f"插件此次未安装。Hermes 会在下次启动时重试；运行 `{m.group('cmd')}` 可立即安装。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?): installed the '(?P<plugin>[^']+)' plugin from the catalog "
            r"\((?P<unchanged>.*)\), but (?P<rest>.+)$"
        ),
        lambda m: (
            f"⚠ {m.group('label')}：已从目录安装 '{m.group('plugin')}' 插件"
            f"（{_unchanged_zh(m.group('unchanged'))}），但{_kept_off_zh(m.group('rest'))}"
        ),
    ),
    (
        re.compile(
            r"^✓ Installed the '(?P<plugin>[^']+)' plugin from the catalog for (?P<label>.+?), "
            r"which this profile is set up for \((?P<unchanged>.*)\)\.$"
        ),
        lambda m: (
            f"✓ 已从目录安装 '{m.group('plugin')}' 插件，供此配置中已启用的 {m.group('label')} 使用"
            f"（{_unchanged_zh(m.group('unchanged'))}）。"
        ),
    ),
    (
        re.compile(
            r"^✓ (?P<label>.+?) moved out of core — installed the '(?P<plugin>[^']+)' plugin "
            r"from the catalog \((?P<unchanged>.*)\)\.$"
        ),
        lambda m: (
            f"✓ {m.group('label')} 已从 core 迁出——已从目录安装 '{m.group('plugin')}' 插件"
            f"（{_unchanged_zh(m.group('unchanged'))}）。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<subject>.+?) '(?P<plugin>[^']+)' plugin could not be installed "
            r"automatically: (?P<error>.+?)\. Hermes retries automatically, waiting longer after "
            r"each failure; `(?P<cmd>.+)` installs it now\.$"
        ),
        lambda m: (
            f"⚠ {_subject_zh(m.group('subject'))} '{m.group('plugin')}' 插件无法自动安装："
            f"{m.group('error')}。Hermes 会自动重试，并逐次延长等待；"
            f"运行 `{m.group('cmd')}` 可立即安装。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<subject>.+?) '(?P<plugin>[^']+)' plugin could not be installed "
            r"automatically: (?P<error>.+?)\. Run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ {_subject_zh(m.group('subject'))} '{m.group('plugin')}' 插件无法自动安装："
            f"{m.group('error')}。请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<subject>.+?) '(?P<plugin>[^']+)' plugin is not installed, so it is off\. "
            r"security\.allow_lazy_installs is off, so Hermes did not fetch it: "
            r"run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ {_subject_zh(m.group('subject'))} '{m.group('plugin')}' 插件未安装，"
            f"因此该功能处于关闭状态。security.allow_lazy_installs 已关闭，Hermes 没有获取它："
            f"请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?): security\.allow_lazy_installs is off, so Hermes did not fetch "
            r"its '(?P<plugin>[^']+)' plugin: run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ {m.group('label')}：security.allow_lazy_installs 已关闭，"
            f"Hermes 没有获取其 '{m.group('plugin')}' 插件：请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ (?P<label>.+?): could not check on the '(?P<plugin>[^']+)' plugin install "
            r"\((?P<exc>.*)\); sending without it\.$"
        ),
        lambda m: (
            f"⚠ {m.group('label')}：无法检查 '{m.group('plugin')}' 插件的安装状态"
            f"（{m.group('exc')}）；将在没有它的情况下继续发送。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Another Hermes process is installing plugins right now; "
            r"retry in a minute, once it finishes\.$"
        ),
        lambda m: "⚠ 另一个 Hermes 进程正在安装插件；请稍等一分钟后再重试。",
    ),
    (
        re.compile(
            r"^(?P<label>.+?) is used in (?P<count>\d+) profiles \((?P<homes>.+)\); "
            r"your answers to its dependency questions apply to all of them\.$"
        ),
        lambda m: (
            f"{m.group('label')} 正被 {m.group('count')} 个配置（{m.group('homes')}）使用；"
            "你对它依赖问题的回答会同时应用于所有这些配置。"
        ),
    ),
    (
        re.compile(
            r"^⚠ The '(?P<plugin>[^']+)' plugin was not installed for (?P<homes>.+?) either\. "
            r"Run (?P<cmds>.+)\.$"
        ),
        lambda m: (
            f"⚠ '{m.group('plugin')}' 插件也未安装到 {m.group('homes')}。请运行 {m.group('cmds')}。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Plugin migration cancelled\. Profiles already migrated keep their plugin; "
            r"run `hermes plugins install <name>` \(with `-p <profile>`\) for the rest\.$"
        ),
        lambda m: (
            "⚠ 插件迁移已取消。已迁移的配置会保留其插件；"
            "其余配置请运行 `hermes plugins install <name>`（配合 `-p <profile>`）。"
        ),
    ),
    (
        re.compile(
            r"^Restart the gateway \(`hermes gateway restart`\) so it serves (?P<label>.+)\.$"
        ),
        lambda m: f"请重启网关（`hermes gateway restart`），以便它提供 {m.group('label')} 服务。",
    ),
    # ── memory_provider_migration.py ─────────────────────────────────────────
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is turned off: plugins\.disabled lists it, "
            r"so Hermes did not install its plugin and external memory is off "
            r"\(built-in memory still works\)\. To use it, run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 已关闭：plugins.disabled 列出了它，"
            "因此 Hermes 未安装其插件，外部记忆已关闭（内置记忆仍可用）。"
            f"如需使用，请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is configured but not installed and not in the "
            r"plugin catalog\. Install it with `(?P<cmd>.+)` or change memory\.provider\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 已配置但尚未安装，且不在插件目录中。"
            f"请用 `{m.group('cmd')}` 安装，或修改 memory.provider。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' moved out of core — installed its plugin from "
            r"the catalog, but (?P<rest>.+)$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 已从 core 迁出——已从目录安装其插件，"
            f"但{_kept_off_zh(m.group('rest'))}"
        ),
    ),
    (
        re.compile(
            r"^✓ Memory provider '(?P<name>.+?)' moved out of core — installed its plugin from "
            r"the catalog \(memory\.provider and your stored memories are unchanged; "
            r"check its settings with `(?P<cmd>.+)`\)\.$"
        ),
        lambda m: (
            f"✓ 记忆提供方 '{m.group('name')}' 已从 core 迁出——已从目录安装其插件"
            f"（memory.provider 与你的已存记忆保持不变；可用 `{m.group('cmd')}` 查看其设置）。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' moved out of core and could not be installed "
            r"automatically: (?P<error>.+?)\. Run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 已从 core 迁出，但无法自动安装："
            f"{m.group('error')}。请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)': the plugin installer lock could not be taken "
            r"\((?P<exc>.*)\), so its plugin was not installed\. Run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}'：无法获取插件安装器锁（{m.group('exc')}），"
            f"因此其插件未安装。请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is configured but not installed\. "
            r"It never shipped with Hermes, so `hermes update` does not install it: "
            r"run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 已配置但尚未安装。它从未随 Hermes 内置，"
            f"因此 `hermes update` 不会安装它：请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' moved out of core and is not installed\. "
            r"security\.allow_lazy_installs is off, so `hermes update` did not fetch it: "
            r"run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 已从 core 迁出且尚未安装。"
            f"security.allow_lazy_installs 已关闭，因此 `hermes update` 没有获取它："
            f"请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is not installed: "
            r"security\.allow_lazy_installs is off, so Hermes did not fetch it\. "
            r"Run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 未安装：security.allow_lazy_installs 已关闭，"
            f"因此 Hermes 没有获取它。请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)': another Hermes process is still installing "
            r"plugins, so its plugin was not installed now\. Run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}'：另一个 Hermes 进程仍在安装插件，"
            f"因此其插件此次未安装。请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is not installed, so external memory is off "
            r"for this session\. Its automatic install failed recently: run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 未安装，因此本次会话的外部记忆已关闭。"
            f"其自动安装最近失败过：请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is not installed, so external memory is off "
            r"for this session\. security\.allow_lazy_installs is off, so Hermes did not fetch it: "
            r"run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 未安装，因此本次会话的外部记忆已关闭。"
            f"security.allow_lazy_installs 已关闭，Hermes 没有获取它：请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' is not installed, so external memory is off "
            r"for this session\. It never shipped with Hermes, so Hermes installs it only when "
            r"you ask: run `(?P<cmd>.+)`\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 未安装，因此本次会话的外部记忆已关闭。"
            f"它从未随 Hermes 内置，Hermes 只会在你明确要求时安装：请运行 `{m.group('cmd')}`。"
        ),
    ),
    (
        re.compile(
            r"^Memory provider '(?P<name>.+?)' is configured in (?P<count>\d+) profiles "
            r"\((?P<homes>.+)\); your answers to its dependency questions apply to all of them\.$"
        ),
        lambda m: (
            f"记忆提供方 '{m.group('name')}' 在 {m.group('count')} 个配置"
            f"（{m.group('homes')}）中已配置；你对它依赖问题的回答会同时应用于所有这些配置。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider '(?P<name>.+?)' was not installed for (?P<homes>.+?) either\. "
            r"Run (?P<cmds>.+)\.$"
        ),
        lambda m: (
            f"⚠ 记忆提供方 '{m.group('name')}' 也未安装到 {m.group('homes')}。"
            f"请运行 {m.group('cmds')}。"
        ),
    ),
    (
        re.compile(
            r"^⚠ Memory provider migration cancelled\. Profiles already migrated keep their "
            r"plugin; run `hermes plugins install <name>` \(with `-p <profile>`\) for the rest\.$"
        ),
        lambda m: (
            "⚠ 记忆提供方迁移已取消。已迁移的配置会保留其插件；"
            "其余配置请运行 `hermes plugins install <name>`（配合 `-p <profile>`）。"
        ),
    ),
    # ── config_migrations_browser.py kept notices ────────────────────────────
    (
        re.compile(
            r"^Removed browser\.backend: off — the built-in browser tools are gone and "
            r"browser_exec is the browser now; to turn browsing off, disable the `browser` "
            r"toolset in `hermes tools`\.$"
        ),
        lambda m: (
            "已移除 browser.backend: off——内置浏览器工具已移除，现在由 browser_exec 提供浏览器功能；"
            "如需关闭浏览功能，请在 `hermes tools` 中禁用 `browser` 工具集。"
        ),
    ),
    (
        re.compile(
            r"^Pinned browser\.user_data_dir to (?P<new>.+?): (?P<name>[A-Z_]+)=(?P<value>.*?) "
            r"was relative to the directory Hermes ran in; check that the browser logins are there\.$"
        ),
        lambda m: (
            f"已将 browser.user_data_dir 固定为 {m.group('new')}：{m.group('name')}={m.group('value')} "
            "是相对 Hermes 运行目录的路径；请确认浏览器登录信息仍在该目录中。"
        ),
    ),
)


def _then_zh(then: str) -> str:
    t = then.strip()
    if t == "a running gateway connects it once it is ready (no restart needed)":
        return "运行中的网关会在它就绪后自动连接（无需重启）"
    if t == "new sessions pick it up once it lands":
        return "安装完成后新会话即可使用"
    return t


def _unscoped_zh(m: Match[str]) -> str:
    tail = m.group("tail")
    if tail.startswith("; "):
        tail_zh = "；" + _kept_off_zh(tail[2:])
    elif tail.strip() == ".":
        tail_zh = "。"
    else:
        tail_zh = re.sub(r"^ and run `(.+)`\.$", r" 并运行 `\1`。", tail)
    return (
        f"⚠ {m.group('label')} 已从 core 迁出为 '{m.group('plugin')}' 插件："
        f"其按平台划分的工具集选择无法保留（{m.group('exc')}）。"
        f"请检查 `hermes tools`{tail_zh}"
    )


def translate_startup_notice(
    text: str | None,
    *,
    force_chinese: Optional[bool] = None,
) -> str:
    """Return a Simplified Chinese display string, or the original on miss / English UI."""
    if text is None:
        return ""
    s = str(text).strip()
    if not s:
        return s
    if not _lang_is_chinese(force_chinese):
        return s
    try:
        if force_chinese is None and get_language() == DEFAULT_LANGUAGE:
            return s
    except Exception:
        if force_chinese is None:
            return s

    labs_zh = ""
    body = s
    m = _LABS_RE.search(body)
    if m:
        labs_zh = _labs_zh(m.group("name"))
        body = body[:m.start()].rstrip()

    translated = body
    for pat, fmt in _TEMPLATES:
        mm = pat.fullmatch(body)
        if not mm:
            continue
        try:
            translated = fmt(mm)
        except Exception:
            translated = body
        break

    if labs_zh:
        if translated:
            return f"{translated} {labs_zh}"
        return labs_zh
    return translated


__all__ = ["translate_startup_notice"]
