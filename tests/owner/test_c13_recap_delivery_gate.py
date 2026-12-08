"""[owner] C13 — recap notice must not overtake the turn's final reply.

``on_session_end`` fires inside the agent turn, before the platform layer delivers the final
reply, so a recap notice generated from that hook races the answer. The platform layer marks
delivery; recap waits for a mark newer than its own hook time.
"""

from __future__ import annotations

import threading
import time

from owner.explainers.recap import delivery_gate as gate


def test_mark_then_wait_returns_immediately():
    since = time.time()
    time.sleep(0.01)
    gate.mark_turn_delivered("feishu", "oc_a")
    started = time.time()
    assert gate.wait_for_turn_delivery("feishu", "oc_a", since=since, timeout=5) is True
    assert time.time() - started < 1.0


def test_stale_mark_does_not_satisfy_the_wait():
    """A mark from an EARLIER turn in the same chat must not release this turn's notice."""
    gate.mark_turn_delivered("feishu", "oc_b")
    started = time.time()
    assert gate.wait_for_turn_delivery("feishu", "oc_b", since=time.time(), timeout=0.5) is False
    assert time.time() - started >= 0.4


def test_mark_arriving_during_the_wait_releases_it():
    def _late() -> None:
        time.sleep(0.3)
        gate.mark_turn_delivered("feishu", "oc_c")

    threading.Thread(target=_late, daemon=True).start()
    started = time.time()
    assert gate.wait_for_turn_delivery("feishu", "oc_c", since=time.time(), timeout=5) is True
    assert time.time() - started < 3.0


def test_no_chat_id_never_waits():
    started = time.time()
    assert gate.wait_for_turn_delivery("feishu", "", since=time.time(), timeout=30) is True
    assert time.time() - started < 0.5


def test_platform_is_normalized():
    gate.mark_turn_delivered("Feishu", "oc_d")
    assert gate.turn_delivered_at("feishu", "oc_d") is not None
    assert gate.turn_delivered_at("FEISHU", "oc_d") is not None


def test_mark_never_raises_on_junk():
    for platform, chat in ((None, None), ("", ""), (object(), object())):
        gate.mark_turn_delivered(platform, chat)  # must not raise
