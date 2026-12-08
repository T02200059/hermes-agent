"""[owner] C13 recap — hold a notice until the turn's final reply has actually been delivered.

``on_session_end`` fires **inside** the agent turn (``agent/turn_finalizer.py``), i.e. before
the gateway delivers the final reply: the platform layer only sends it once the handler
returns (``gateway/platforms/base.py`` → ``_send_final_text`` / ``_deliver_attachments``).
A recap notice generated from that hook therefore races the reply, and with a fast auxiliary
model it wins — the recap card lands above the answer it is recapping.

The platform layer calls :func:`mark_turn_delivered` once a turn's delivery is finished;
recap blocks on :func:`wait_for_turn_delivery` before sending.

Keyed by ``(platform, chat_id)`` rather than session id on purpose: the platform layer knows
the chat, the hook only knows the session id, and there is no shared key between them. Recap
waits for a mark **newer than its own hook time**, so an earlier turn's mark in the same chat
cannot satisfy the wait. The wait is bounded and fails open — a turn whose delivery never
reports (a recovery lane, an adapter without the glue) delays the notice, never drops it.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from owner.explainers.common import normalize_platform

logger = logging.getLogger("hermes.owner.explainers.recap")

# (platform, chat_id) → epoch seconds of the last completed turn delivery.
_DELIVERED: dict[tuple[str, str], float] = {}
_LOCK = threading.Lock()

# Marks are only meaningful for the wait that follows them; drop anything stale so a long-lived
# gateway cannot grow this dict with one entry per chat it ever served.
_STALE_AFTER_S = 900.0
_MAX_ENTRIES = 512

DEFAULT_WAIT_TIMEOUT_S = 30.0
_POLL_INTERVAL_S = 0.2


def _key(platform: object, chat_id: object) -> Optional[tuple[str, str]]:
    plat = normalize_platform(str(platform or "")) or str(platform or "").strip().lower()
    chat = str(chat_id or "").strip()
    if not chat:
        return None
    return (plat, chat)


def _prune(now: float) -> None:
    if len(_DELIVERED) <= _MAX_ENTRIES:
        stale = [k for k, ts in _DELIVERED.items() if now - ts > _STALE_AFTER_S]
    else:
        # Over the cap: drop the oldest half rather than only the stale ones.
        ordered = sorted(_DELIVERED.items(), key=lambda kv: kv[1])
        stale = [k for k, _ in ordered[: len(ordered) // 2]]
    for k in stale:
        _DELIVERED.pop(k, None)


def mark_turn_delivered(platform: object, chat_id: object) -> None:
    """Record that *chat*'s turn finished delivering. Never raises; a no-op without a chat id."""
    key = _key(platform, chat_id)
    if key is None:
        return
    now = time.time()
    with _LOCK:
        _DELIVERED[key] = now
        _prune(now)


def turn_delivered_at(platform: object, chat_id: object) -> Optional[float]:
    key = _key(platform, chat_id)
    if key is None:
        return None
    with _LOCK:
        return _DELIVERED.get(key)


def wait_for_turn_delivery(
    platform: object,
    chat_id: object,
    *,
    since: float,
    timeout: float = DEFAULT_WAIT_TIMEOUT_S,
) -> bool:
    """Block until a delivery mark newer than *since* exists for *chat*.

    Returns True when the mark arrived, False on timeout (the caller then sends anyway).
    Returns True immediately when there is no chat to key on — nothing to wait for.
    """
    key = _key(platform, chat_id)
    if key is None:
        return True
    budget = max(0.0, float(timeout))
    deadline = time.monotonic() + budget
    waited = 0.0
    while True:
        with _LOCK:
            marked = _DELIVERED.get(key)
        if marked is not None and marked >= since:
            logger.debug("recap delivery mark found platform=%s waited=%.2fs", key[0], waited)
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info(
                "recap delivery mark not seen within %.1fs (platform=%s); sending anyway",
                budget,
                key[0],
            )
            return False
        time.sleep(min(_POLL_INTERVAL_S, remaining))
        waited += _POLL_INTERVAL_S
