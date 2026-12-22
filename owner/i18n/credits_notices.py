"""Owner display-layer translations for credits / usage-window AgentNotice texts.

Official producers (``agent/credits_tracker.py``, ``agent/plan_limits.py``) keep
English literals; translate only when rendering to the user. English UI, unknown
strings, and exceptions fail open to the original text.

The leading glyph (``⚠`` / ``✕`` / ``•`` / ``✓``), amounts, percentages, reset
tokens, and known window names are preserved.
"""

from __future__ import annotations

import re
from typing import Callable, Match, Optional, Pattern, Sequence

from agent.i18n import DEFAULT_LANGUAGE, get_language

_Fmt = Callable[[Match[str]], str]
_Template = tuple[Pattern[str], _Fmt]

_LIMIT_NAMES = {
    "daily": "每日",
    "weekly": "每周",
    "monthly": "每月",
    "monthly large-model": "每月大模型",
}

_ACTIONS = {
    "turn on Keep going in /billing topup": "在 /billing topup 中开启「用额度继续」",
    "/billing topup to add credits": "运行 /billing topup 添加额度",
    "add credits and turn on Keep going in /billing topup": "添加额度并在 /billing topup 中开启「用额度继续」",
}


def _lang_is_chinese(force_chinese: Optional[bool]) -> bool:
    if force_chinese is not None:
        return bool(force_chinese)
    try:
        return str(get_language() or "").strip().lower().startswith("zh")
    except Exception:
        return False


def _limit_name(raw: str) -> str:
    name = (raw or "").strip()
    return _LIMIT_NAMES.get(name, name)


def _reset(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if text.startswith("· resets "):
        text = text[len("· resets "):].strip()
    if text == "the next reset":
        return " · 待下次重置"
    if text == "shortly":
        return " · 即将重置"
    return f" · 将于 {text} 重置"


def _auto(raw: str) -> str:
    return " · 自动充值已开启" if (raw or "").strip() else ""


def _action(raw: str) -> str:
    text = (raw or "").strip()
    return _ACTIONS.get(text, text)


_TEMPLATES: Sequence[_Template] = (
    (
        re.compile(r"^⚠ (?P<pct>\d+)% of your (?P<name>.+?) limit used(?P<reset> · resets .+)?$"),
        lambda m: (
            f"⚠ 已使用{_limit_name(m.group('name'))}限额的 {m.group('pct')}%{_reset(m.group('reset'))}"
        ),
    ),
    (
        re.compile(
            r"^(?P<glyph>⚠|•) You've used \$(?P<used>[^ ]+) of your \$(?P<cap>[^ ]+) cap$"
        ),
        lambda m: f"{m.group('glyph')} 已使用 ${m.group('used')}（上限 ${m.group('cap')}）",
    ),
    (
        re.compile(r"^✕ Credit access paused · run /billing topup to top up$"),
        lambda m: "✕ 额度访问已暂停 · 运行 /billing topup 充值",
    ),
    (
        re.compile(
            r"^✕ Included usage paused · your subscription payment failed · "
            r"update your card, or add credits in /billing topup to keep going$"
        ),
        lambda m: (
            "✕ 包含的用量已暂停 · 你的订阅扣款失败 · "
            "请更新银行卡，或在 /billing topup 中添加额度以继续使用"
        ),
    ),
    (
        re.compile(
            r"^✕ Included usage paused · see Billing in the Portal, or "
            r"add credits in /billing topup to keep going$"
        ),
        lambda m: "✕ 包含的用量已暂停 · 请在门户的 Billing 中查看，或在 /billing topup 中添加额度以继续使用",
    ),
    (
        re.compile(
            r"^✕ You've hit your (?P<name>.+?) limit(?P<reset> · resets .+?)? · "
            r"(?P<action>[^·]+?)(?P<auto> · auto top-up is on)?$"
        ),
        lambda m: (
            f"✕ 已达{_limit_name(m.group('name'))}限额{_reset(m.group('reset'))} · "
            f"{_action(m.group('action'))}{_auto(m.group('auto'))}"
        ),
    ),
    (
        re.compile(
            r"^• You've hit your (?P<name>.+?) limit(?P<reset> · resets .+?)? · "
            r"now using credits(?P<auto> · auto top-up is on)?$"
        ),
        lambda m: (
            f"• 已达{_limit_name(m.group('name'))}限额{_reset(m.group('reset'))} · "
            f"现在使用额度{_auto(m.group('auto'))}"
        ),
    ),
    (
        re.compile(
            r"^• You've hit your (?P<name>.+?) limit(?P<reset> · resets .+?)? · "
            r"large models now use credits(?P<auto> · auto top-up is on)?$"
        ),
        lambda m: (
            f"• 已达{_limit_name(m.group('name'))}限额{_reset(m.group('reset'))} · "
            f"大模型现在使用额度{_auto(m.group('auto'))}"
        ),
    ),
    (
        re.compile(r"^• Now using credits(?P<auto> · auto top-up is on)?$"),
        lambda m: f"• 现在使用额度{_auto(m.group('auto'))}",
    ),
    (
        re.compile(r"^• Grant spent · \$(?P<amount>[^ ]+) top-up left$"),
        lambda m: f"• 赠金额度已用完 · 剩余充值余额 ${m.group('amount')}",
    ),
    (
        re.compile(r"^✓ Credit access restored$"),
        lambda m: "✓ 额度访问已恢复",
    ),
)


def translate_credits_notice(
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
    for pat, fmt in _TEMPLATES:
        m = pat.fullmatch(s)
        if not m:
            continue
        try:
            return fmt(m)
        except Exception:
            return s
    return s


__all__ = ["translate_credits_notice"]
