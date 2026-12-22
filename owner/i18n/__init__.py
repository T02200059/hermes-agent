"""Owner i18n helpers (C10 + approval-reason display + diagnostic / cron / plugin / credits / startup notices)."""
from owner.i18n.agent_notices import translate_agent_notice
from owner.i18n.approval_reasons import translate_reason
from owner.i18n.credits_notices import translate_credits_notice
from owner.i18n.cron_notices import translate_cron_delivery
from owner.i18n.diagnostic_notices import translate_diagnostic_notice
from owner.i18n.localized import GUARD_EN_TEXTS, localized
from owner.i18n.plugin_notices import translate_plugin_notice
from owner.i18n.running_tool import format_running_tool
from owner.i18n.startup_notices import translate_startup_notice

__all__ = [
    "GUARD_EN_TEXTS",
    "format_running_tool",
    "localized",
    "translate_agent_notice",
    "translate_credits_notice",
    "translate_cron_delivery",
    "translate_diagnostic_notice",
    "translate_plugin_notice",
    "translate_reason",
    "translate_startup_notice",
]
