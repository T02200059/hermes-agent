"""[owner] C36: Overlay hot-reload switch for chat-egress secret redaction.

Upstream ``agent.redact_phone_policy.redact_for_chat_egress()`` delegates to
``agent.redact.redact_for_egress()`` which hardcodes ``force=True``, ignoring
``config.yaml``'s ``security.redact_secrets: false``.

This module reads ``security.redact_chat_egress`` from ``~/.hermes/overlay.yaml``
via :func:`owner.patch_config.load_owner_config` (hot-reloadable, mtime + 60s TTL):
- Missing / unreadable / invalid value → ``True`` (fail-closed, keeps upstream
  forced chat-egress redaction so default deployments and upstream tests stay
  unchanged).
- Explicit ``false`` → skips chat-egress redaction for chat platforms only;
  memory sync, telemetry, and A2A still call ``agent.redact.redact_for_egress()``
  directly and remain redacted.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)
_WARNED: set[str] = set()


def chat_egress_redaction_enabled() -> bool:
    """Return True when chat-platform egress redaction should run (default True)."""
    try:
        from owner.patch_config import load_owner_config

        security_cfg = load_owner_config().get("security")
        if not isinstance(security_cfg, dict) or "redact_chat_egress" not in security_cfg:
            return True
        raw = security_cfg["redact_chat_egress"]
    except Exception:
        return True

    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in {"false", "0", "no", "off"}:
            return False
        if low in {"true", "1", "yes", "on"}:
            return True

    if repr(raw) not in _WARNED:
        _WARNED.add(repr(raw))
        logger.warning(
            "overlay.yaml security.redact_chat_egress must be true or false, got %r; "
            "chat-egress redaction stays enabled",
            raw,
        )
    return True
