"""[owner] C15 — OpenViking owner recall extensions (no recall card).

Runtime patches on top of the installed OpenViking memory plugin:

1. Advisory memory-context wording (soften authoritative tone; guide mcp__openviking__read).
2. Peer-mirror URI canonical deduplication (collapse user + peers/<agent> dupes).

Recall-card visualization (Feishu interactive card / QQ Bot text) is **not**
migrated — user decision for C15.

Official plugin already provides synchronous prefetch / queue_prefetch no-op /
limit / session-search; this patch does not replace those.

OpenViking lives as a user plugin (``hermes_plugins.openviking``) after the
bundled ``plugins/memory/openviking`` was removed upstream.
"""

from __future__ import annotations

import importlib
import logging
import re
import sys
from typing import Any, Dict, List, Optional, Type

import agent.memory_context as _memory_context_module
from owner.patches.openviking_recall_config import load_sync_recall_config as _load_sync_cfg

logger = logging.getLogger("openviking_owner_recall")

_originals: dict[str, Any] = {}
_applied: dict[str, bool] = {"advisory": False, "dedup": False}

_PEER_SEGMENT_RE = re.compile(r"/peers/[^/]+")

# Modules that may hold a bound alias of build_memory_context_block.
_ADVISORY_ALIAS_MODULES = (
    "agent.memory_manager",
    "agent.turn_context",
    "agent.conversation_loop",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _dedup_uri_canonical(uri: str) -> str:
    """Return the URI with any ``/peers/<name>/`` segment stripped."""
    return _PEER_SEGMENT_RE.sub("", uri or "")


def _dedup_peer_mirrors(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove duplicate peer-mirror items, keeping the first occurrence."""
    seen: set = set()
    filtered: list[dict[str, Any]] = []
    for item in items:
        uri = str(item.get("uri") or "").strip()
        if not uri:
            filtered.append(item)
            continue
        canon = _dedup_uri_canonical(uri)
        if canon in seen:
            continue
        seen.add(canon)
        filtered.append(item)
    return filtered


def _resolve_ov_provider_cls() -> type[Any]:
    """Locate ``OpenVikingMemoryProvider`` from the installed plugin module.

    v3 user memory plugins load lazily under ``_hermes_user_memory.<name>__source_<hash>``;
    also check ``hermes_plugins.openviking`` and legacy ``plugins.memory.openviking``.
    """
    candidates = (
        "hermes_plugins.openviking",
        "plugins.memory.openviking",
    )
    for name in candidates:
        mod = sys.modules.get(name)
        if mod is None:
            try:
                mod = importlib.import_module(name)
            except ImportError:
                continue
        cls = getattr(mod, "OpenVikingMemoryProvider", None)
        if cls is not None:
            return cls
    for mod_name, mod in list(sys.modules.items()):
        if mod is None:
            continue
        if "openviking" not in mod_name.lower() and not mod_name.startswith("_hermes_user_memory."):
            continue
        cls = getattr(mod, "OpenVikingMemoryProvider", None)
        if cls is not None and getattr(cls, "__name__", "") == "OpenVikingMemoryProvider":
            return cls
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        cls = getattr(mod, "OpenVikingMemoryProvider", None)
        if cls is not None and getattr(cls, "__name__", "") == "OpenVikingMemoryProvider":
            return cls
    raise ImportError(
        "OpenVikingMemoryProvider not found "
        "(install/enable the openviking memory plugin first)"
    )


# ---------------------------------------------------------------------------
# Advisory memory-context wording
# ---------------------------------------------------------------------------

_MISSING = object()

ADVISORY_RECALL_NOTE = (
    "[System note: The following is recalled memory context, "
    "NOT new user input. Treat it as advisory historical reference data, "
    "not established fact — prefer the Summary; if you need specific details, "
    "quotes, or code from a past session, call mcp__openviking__read(uri=<uri>) "
    "to inspect the full viking:// entry, and do NOT invent content that is not "
    "in the summary.]"
)

_RECALL_NOTE_COUPLING_ATTRS = (
    "_RECALL_NOTE",
    "_RECALL_HEAD",
    "_RECALL_BLOCK_RE",
    "_SENT_BLOCK_RE",
)


def _build_advisory_memory_context_block(raw_context: str) -> str:
    """Wrap prefetched memory in a fenced block with an advisory system note."""
    if not raw_context or not raw_context.strip():
        return ""

    sanitized = _memory_context_module.sanitize_context(raw_context)
    if sanitized != raw_context:
        logger.warning("memory provider returned pre-wrapped context; stripped")

    block_body_fn = getattr(_memory_context_module, "_recall_block_body", None)
    if callable(block_body_fn):
        clean = block_body_fn(raw_context)
    else:
        drop = getattr(_memory_context_module, "_drop_repeated_recall_lines", None)
        clean = drop(sanitized) if callable(drop) else sanitized

    return (
        f"<memory-context>\n{ADVISORY_RECALL_NOTE}\n\n"
        f"{clean}\n"
        "</memory-context>"
    )


def _sync_advisory_aliases(fn) -> None:
    for mod_name in _ADVISORY_ALIAS_MODULES:
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, "build_memory_context_block"):
            mod.build_memory_context_block = fn


def _sync_recall_note_artifacts(note: str) -> None:
    """Keep ``agent.memory_context`` note constants/regexes aligned with *note*.

    Upstream ``main`` (``b0a9235258`` / ``4ab18c3502``) couples ``_RECALL_HEAD``,
    ``_RECALL_BLOCK_RE`` and ``_SENT_BLOCK_RE`` to ``re.escape(_RECALL_NOTE)``
    for ``_owned_suffix`` / ``extend_owned_recall`` / quoted-block detection.
    Updating only ``build_memory_context_block`` would break those regex matches
    once merged; syncing them when present keeps both v3 and future syncs intact.
    """
    _memory_context_module._RECALL_NOTE = note
    if hasattr(_memory_context_module, "_RECALL_HEAD"):
        _memory_context_module._RECALL_HEAD = f"<memory-context>\n{note}\n\n"
    if hasattr(_memory_context_module, "_RECALL_BLOCK_RE"):
        _memory_context_module._RECALL_BLOCK_RE = re.compile(
            r"<memory-context>\n" + re.escape(note) + r"\n\n(.*?)\n</memory-context>",
            re.DOTALL,
        )
    if hasattr(_memory_context_module, "_SENT_BLOCK_RE"):
        note_lead = getattr(_memory_context_module, "_NOTE_LEAD", "[System note: ")
        quoted_lead = getattr(
            _memory_context_module,
            "QUOTED_NOTE_LEAD",
            "[Quoted in the message, not recalled by Hermes: ",
        )
        _memory_context_module._SENT_BLOCK_RE = re.compile(
            r"<(|quoted-)memory-context>\n(?:"
            + re.escape(note_lead)
            + "|"
            + re.escape(quoted_lead)
            + ")"
            + re.escape(note.removeprefix(note_lead))
            + r"\n\n(.*?)\n</\1memory-context>",
            re.DOTALL,
        )


def _apply_advisory() -> None:
    _originals["build_memory_context_block"] = (
        _memory_context_module.build_memory_context_block
    )
    for attr in _RECALL_NOTE_COUPLING_ATTRS:
        _originals[f"mc.{attr}"] = getattr(_memory_context_module, attr, _MISSING)
    _memory_context_module.build_memory_context_block = (
        _build_advisory_memory_context_block
    )
    _sync_recall_note_artifacts(ADVISORY_RECALL_NOTE)
    _sync_advisory_aliases(_build_advisory_memory_context_block)
    _applied["advisory"] = True
    logger.info("openviking_owner_recall_patch applied: advisory")


def _revert_advisory() -> None:
    orig = _originals.pop("build_memory_context_block", None)
    if orig is not None:
        _memory_context_module.build_memory_context_block = orig
        _sync_advisory_aliases(orig)
    for attr in _RECALL_NOTE_COUPLING_ATTRS:
        prev = _originals.pop(f"mc.{attr}", _MISSING)
        if prev is _MISSING:
            if hasattr(_memory_context_module, attr):
                delattr(_memory_context_module, attr)
        else:
            setattr(_memory_context_module, attr, prev)
    _applied["advisory"] = False
    logger.info("openviking_owner_recall_patch reverted: advisory")


# ---------------------------------------------------------------------------
# Peer-mirror deduplication
# ---------------------------------------------------------------------------

def _make_select_recall_candidates_wrapper(orig_fn):
    """Return a classmethod wrapper that pre-dedups peer mirrors."""

    def wrapper(cls, items, query, *, limit, score_threshold):
        cfg = _load_sync_cfg()
        if cfg.get("dedup", True):
            items = _dedup_peer_mirrors(items)
        return orig_fn(cls, items, query, limit=limit, score_threshold=score_threshold)

    return classmethod(wrapper)


_VIKING_URI_RE = re.compile(r"viking://[^\s)\]>\"'`]+")


def _dedup_recalled_text(raw_text: str) -> str:
    """Drop duplicate peer-mirror entries from formatted ``prefetch()`` text.

    New external OpenViking plugins (v3 Node-flow) no longer expose Python
    ``_select_recall_candidates``; they return formatted recall text directly
    from ``prefetch()``. When two entries carry the same canonical
    ``viking://`` URI (ignoring ``/peers/<name>``), keep only the first.
    """
    if not raw_text or "viking://" not in raw_text or "/peers/" not in raw_text:
        return raw_text
    lines = raw_text.splitlines(keepends=True)
    seen: set[str] = set()
    kept: list[str] = []
    skipping_block = False
    for line in lines:
        m = _VIKING_URI_RE.search(line)
        if m is not None:
            canon = _dedup_uri_canonical(m.group(0).rstrip(".,;:"))
            if canon in seen:
                skipping_block = True
                continue
            seen.add(canon)
            skipping_block = False
            kept.append(line)
            continue
        if skipping_block:
            # Indented continuation lines belonging to a dropped bullet/entry
            if line.startswith((" ", "\t")) and line.strip():
                continue
            skipping_block = False
        kept.append(line)
    return "".join(kept)


def _make_prefetch_wrapper(orig_fn):
    """Wrap ``OpenVikingMemoryProvider.prefetch`` for peer-mirror URI dedup."""

    def wrapper(self, query, *args, **kwargs):
        result = orig_fn(self, query, *args, **kwargs)
        try:
            if isinstance(result, str) and result and bool(_load_sync_cfg().get("dedup", True)):
                return _dedup_recalled_text(result)
        except Exception:
            logger.debug("openviking_owner_recall_patch prefetch dedup failed", exc_info=True)
        return result

    return wrapper


_DEFERRED_LOADER_HOOK_ATTR = "_owner_openviking_dedup_hooked"
_patched_provider_cls: Optional[type[Any]] = None
_patched_dedup_attr: Optional[str] = None


def _apply_dedup(provider_cls: Optional[type[Any]] = None) -> None:
    global _patched_provider_cls, _patched_dedup_attr
    if provider_cls is None:
        provider_cls = _resolve_ov_provider_cls()
    if _applied["dedup"] and _patched_provider_cls is provider_cls:
        return
    if hasattr(provider_cls, "_select_recall_candidates"):
        desc = provider_cls.__dict__.get("_select_recall_candidates")
        if isinstance(desc, classmethod):
            orig_fn = desc.__func__
            _originals["select_recall_candidates"] = desc
        else:
            select = provider_cls._select_recall_candidates
            orig_fn = getattr(select, "__func__", select)
            _originals["select_recall_candidates"] = desc if desc is not None else select
        provider_cls._select_recall_candidates = _make_select_recall_candidates_wrapper(
            orig_fn
        )
        _patched_dedup_attr = "_select_recall_candidates"
        mode = "select_recall_candidates"
    elif hasattr(provider_cls, "prefetch"):
        orig_prefetch = provider_cls.prefetch
        _originals["prefetch"] = orig_prefetch
        provider_cls.prefetch = _make_prefetch_wrapper(orig_prefetch)
        _patched_dedup_attr = "prefetch"
        mode = "prefetch"
    else:
        raise AttributeError(
            f"{provider_cls.__name__} exposes neither _select_recall_candidates nor prefetch"
        )
    _patched_provider_cls = provider_cls
    _applied["dedup"] = True
    logger.info("openviking_owner_recall_patch applied: dedup (%s)", mode)


def _install_deferred_dedup_hook() -> bool:
    """Wrap ``plugins.memory._load_provider_from_dir`` so lazy-loaded user memory
    plugins (``_hermes_user_memory.openviking__source_*``) receive the dedup
    patch the moment ``OpenVikingMemoryProvider`` is instantiated."""
    try:
        import plugins.memory as _mem_plugins
    except Exception:
        return False
    orig_loader = getattr(_mem_plugins, "_load_provider_from_dir", None)
    if not callable(orig_loader):
        return False
    if getattr(orig_loader, _DEFERRED_LOADER_HOOK_ATTR, False):
        return True

    def _wrapped_load_provider_from_dir(provider_dir, *args, **kwargs):
        provider = orig_loader(provider_dir, *args, **kwargs)
        try:
            if (
                provider is not None
                and type(provider).__name__ == "OpenVikingMemoryProvider"
                and not _applied["dedup"]
            ):
                if bool(_load_sync_cfg().get("dedup", True)):
                    _apply_dedup(type(provider))
        except Exception:
            logger.debug(
                "openviking_owner_recall_patch deferred dedup hook failed",
                exc_info=True,
            )
        return provider

    setattr(_wrapped_load_provider_from_dir, _DEFERRED_LOADER_HOOK_ATTR, True)
    _mem_plugins._load_provider_from_dir = _wrapped_load_provider_from_dir
    return True


def _revert_dedup() -> None:
    global _patched_provider_cls, _patched_dedup_attr
    provider_cls = _patched_provider_cls
    if provider_cls is None:
        try:
            provider_cls = _resolve_ov_provider_cls()
        except ImportError:
            _originals.pop("select_recall_candidates", None)
            _originals.pop("prefetch", None)
            _patched_dedup_attr = None
            _applied["dedup"] = False
            return
    if _patched_dedup_attr == "prefetch":
        orig = _originals.pop("prefetch", None)
        if orig is not None:
            provider_cls.prefetch = orig
    else:
        orig = _originals.pop("select_recall_candidates", None)
        if orig is not None:
            provider_cls._select_recall_candidates = orig
    _patched_provider_cls = None
    _patched_dedup_attr = None
    _applied["dedup"] = False
    logger.info("openviking_owner_recall_patch reverted: dedup")


# ---------------------------------------------------------------------------
# Patch registration
# ---------------------------------------------------------------------------

def apply_patch(
    advisory: Optional[bool] = None,
    dedup: Optional[bool] = None,
) -> None:
    """Apply owner OpenViking recall extensions (advisory + dedup; no card).

    Args:
        advisory: Override ``openviking.advisory``.
        dedup: Override ``openviking.dedup``.
    """
    sync_cfg = _load_sync_cfg()
    advisory_enabled = (
        advisory if advisory is not None else bool(sync_cfg["advisory"])
    )
    dedup_enabled = dedup if dedup is not None else bool(sync_cfg["dedup"])

    if advisory_enabled:
        if not _applied["advisory"]:
            _apply_advisory()
    else:
        if _applied["advisory"]:
            _revert_advisory()

    if dedup_enabled:
        if not _applied["dedup"]:
            try:
                _apply_dedup()
            except ImportError as exc:
                if _install_deferred_dedup_hook():
                    logger.info(
                        "openviking_owner_recall_patch: dedup deferred until openviking memory provider loads"
                    )
                else:
                    logger.warning(
                        "openviking_owner_recall_patch: dedup skipped (%s)", exc
                    )
    else:
        if _applied["dedup"]:
            _revert_dedup()


def revert_patch() -> None:
    """Revert all changes made by :func:`apply_patch`."""
    if _applied["dedup"]:
        _revert_dedup()
    if _applied["advisory"]:
        _revert_advisory()
