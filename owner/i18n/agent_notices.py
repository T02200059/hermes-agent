"""Owner display-layer dispatcher for AgentNotice / kept startup notice texts.

Runs the per-domain translators (plugin / startup-migration / credits). Unknown
texts, English UI and exceptions fail open to the original string.
"""

from __future__ import annotations

from typing import Optional

from owner.i18n.credits_notices import translate_credits_notice
from owner.i18n.plugin_notices import translate_plugin_notice
from owner.i18n.startup_notices import translate_startup_notice

_TRANSLATORS = (
    translate_plugin_notice,
    translate_startup_notice,
    translate_credits_notice,
)


def translate_agent_notice(
    text: str | None,
    *,
    force_chinese: Optional[bool] = None,
) -> str:
    """Return a Simplified Chinese display string, or the original on miss / English UI."""
    if text is None:
        return ""
    original = str(text)
    s = original.strip()
    if not s:
        return original
    for fn in _TRANSLATORS:
        try:
            out = fn(s, force_chinese=force_chinese)
        except Exception:
            continue
        if out and out != s:
            return out
    return original


__all__ = ["translate_agent_notice"]
