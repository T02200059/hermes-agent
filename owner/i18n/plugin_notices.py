"""Owner display-layer translations for plugin auto-update notices.

Official producers keep English literals (``hermes_cli/plugins_cadence.py``);
translate only when rendering to the user. English UI, unknown strings, and
exceptions fail open to the original text.

The ``✓`` prefix, plugin names, short revisions, and
``hermes plugins auto-update off`` stay verbatim.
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


def _zh_names(names: str) -> str:
    """Localize list punctuation and revision parentheses without touching identifiers."""
    text = re.sub(r"\s*\(([^()]*)\)", r"（\1）", names)
    return text.replace(", ", "、")


_TEMPLATES: Sequence[_Template] = (
    (
        re.compile(
            r"^✓ Plugins updated automatically: (?P<names>.+?)\. "
            r"Turn this off with `(?P<command>hermes plugins auto-update off)`\.$"
        ),
        lambda m: (
            f"✓ 插件已自动更新：{_zh_names(m.group('names'))}。"
            f"如需关闭，请运行 `{m.group('command')}`。"
        ),
    ),
)


def translate_plugin_notice(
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


__all__ = ["translate_plugin_notice"]
