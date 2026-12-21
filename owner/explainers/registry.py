"""[owner] C13 — explainer kind registry (built-ins + future kinds).

Register a new kind::

    from owner.explainers.registry import register_kind
    register_kind("summary", task_name="summary_explainer", defaults={"enabled": False})

Then add ``explainers.summary:`` in overlay.yaml and a package under
``owner/explainers/summary/`` that calls ``call_explainer_llm("summary", ...)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class KindSpec:
    name: str
    task_name: str
    defaults: dict[str, Any] = field(default_factory=dict)


_KINDS: dict[str, KindSpec] = {}


def register_kind(
    name: str,
    *,
    task_name: Optional[str] = None,
    defaults: Optional[dict[str, Any]] = None,
) -> KindSpec:
    """Register or replace a kind. ``task_name`` defaults to ``{name}_explainer``."""
    key = str(name or "").strip()
    if not key:
        raise ValueError("explainer kind name required")
    spec = KindSpec(
        name=key,
        task_name=str(task_name or f"{key}_explainer"),
        defaults=dict(defaults or {}),
    )
    _KINDS[key] = spec
    return spec


def get_kind(name: str) -> Optional[KindSpec]:
    return _KINDS.get(str(name or "").strip())


def known_kinds() -> tuple[str, ...]:
    return tuple(sorted(_KINDS))


def task_name_for(kind: str) -> str:
    spec = get_kind(kind)
    if spec is not None:
        return spec.task_name
    k = str(kind or "").strip()
    return f"{k}_explainer" if k else "explainer"


def _ensure_builtins() -> None:
    """Register built-in kinds; skip ones already present (hot-reload safe)."""
    if "progress" not in _KINDS:
        register_kind(
            "progress",
            defaults={
                "enabled": False,
                "max_output_chars": 900,
                "silence_seconds": 60,
                "stall_seconds": 120,
                "min_interval_seconds": 120,
                "max_per_turn": 5,
                "tick_seconds": 5,
                "events_in_digest": 8,
                "chars_per_event": 200,
                "reasoning_tail_chars": 1500,
                "cleanup_progress": False,
                # 用户输入门（clarify / approval）等待期间暂停旁白：被提问的人不需要被催
                "pause_while_awaiting_user": True,
                "platforms": {},
                "chats": {},
            },
        )
    if "approval" not in _KINDS:
        register_kind(
            "approval",
            defaults={
                "enabled": False,
                "max_output_chars": 800,
                "description_max_chars": 500,
                "cache_ttl_seconds": 600,
                "cache_max_entries": 128,
                "platforms": {},
                "chats": {},
            },
        )
    if "english" not in _KINDS:
        register_kind(
            "english",
            defaults={
                "enabled": False,
                "max_output_chars": 1000,
                "platforms": {},
                "chats": {},
            },
        )
    if "recap" not in _KINDS:
        register_kind(
            "recap",
            defaults={
                "enabled": False,
                "max_output_chars": 350,
                # auto: long turn (>= min_turn_seconds) or long end message
                "auto": {
                    "enabled": True,
                    "min_turn_seconds": 180,
                    "min_assistant_chars": 800,
                },
                "platforms": {},
                "chats": {},
            },
        )
    if "plain" not in _KINDS:
        # Manual only (/plain). No auto block: measured 0 plain-language
        # requests in two months of non-report turns, so auto would be noise.
        register_kind(
            "plain",
            defaults={
                "enabled": False,
                # Whole sectioned output (判断/发现问题/正文/自审), not just the body.
                "max_output_chars": 1500,
                "platforms": {},
                "chats": {},
            },
        )


_ensure_builtins()
