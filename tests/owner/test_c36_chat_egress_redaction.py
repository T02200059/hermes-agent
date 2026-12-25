"""[owner] C36: Tests for overlay.yaml ``security.redact_chat_egress`` hot switch."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.redact import redact_for_egress
from agent.redact_phone_policy import redact_for_chat_egress
from gateway.platforms.base import BasePlatformAdapter
from gateway.stream_consumer import GatewayStreamConsumer, StreamConsumerConfig
from gateway.stream_consumer_redact import redact_settled
from owner.patch_config import invalidate_owner_config_cache
from owner.security.chat_egress_redaction import chat_egress_redaction_enabled

_SAMPLE_SK = "sk-HpFO0tO2GKpEmkTO4020Cf3454224306B3C11393D22007D9"
_SAMPLE_BEARER = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig1234567890"


def _write_overlay(hermes_home: Path, content: str) -> None:
    (hermes_home / "overlay.yaml").write_text(content, encoding="utf-8")
    invalidate_owner_config_cache()


def test_default_enabled_when_overlay_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    invalidate_owner_config_cache()

    assert chat_egress_redaction_enabled() is True
    assert redact_for_chat_egress(f"key: {_SAMPLE_SK}") == "key: sk-HpF...07D9"


def test_default_enabled_when_key_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_overlay(tmp_path, "security:\n  other_flag: true\n")

    assert chat_egress_redaction_enabled() is True
    assert redact_for_chat_egress(_SAMPLE_SK) == "sk-HpF...07D9"


def test_disabled_skips_chat_egress_but_keeps_core_egress_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_overlay(tmp_path, "security:\n  redact_chat_egress: false\n")

    assert chat_egress_redaction_enabled() is False
    assert redact_for_chat_egress(_SAMPLE_SK) == _SAMPLE_SK
    assert redact_for_chat_egress(_SAMPLE_BEARER) == _SAMPLE_BEARER
    assert redact_for_chat_egress(None) == ""  # type: ignore[arg-type]

    # Non-chat egress (memory / telemetry / A2A) still calls redact_for_egress directly.
    assert redact_for_egress(_SAMPLE_SK) == "sk-HpF...07D9"


@pytest.mark.parametrize(
    ("raw_yaml", "expected"),
    [
        ("security:\n  redact_chat_egress: true\n", True),
        ("security:\n  redact_chat_egress: false\n", False),
        ('security:\n  redact_chat_egress: "off"\n', False),
        ('security:\n  redact_chat_egress: "0"\n', False),
        ('security:\n  redact_chat_egress: "yes"\n', True),
        # Invalid values fail closed (stay redacted).
        ('security:\n  redact_chat_egress: "maybe"\n', True),
        ("security:\n  redact_chat_egress: 123\n", True),
        ("security:\n  redact_chat_egress: []\n", True),
    ],
)
def test_overlay_value_parsing_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_yaml: str, expected: bool
) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_overlay(tmp_path, raw_yaml)

    assert chat_egress_redaction_enabled() is expected
    out = redact_for_chat_egress(_SAMPLE_SK)
    assert out == ("sk-HpF...07D9" if expected else _SAMPLE_SK)


def test_hot_reload_toggle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    _write_overlay(tmp_path, "security:\n  redact_chat_egress: false\n")
    assert redact_for_chat_egress(_SAMPLE_SK) == _SAMPLE_SK

    _write_overlay(tmp_path, "security:\n  redact_chat_egress: true\n")
    assert redact_for_chat_egress(_SAMPLE_SK) == "sk-HpF...07D9"


def test_stream_consumer_passes_full_secret_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_overlay(tmp_path, "security:\n  redact_chat_egress: false\n")

    text, settled = redact_settled(f"key: {_SAMPLE_SK}", "", done=False)
    assert text == f"key: {_SAMPLE_SK}"
    assert settled == len(text)

    cls = type("ChatAdapter", (BasePlatformAdapter,), {"MAX_MESSAGE_LENGTH": 1000})
    cls.__abstractmethods__ = frozenset()
    adapter = cls.__new__(cls)
    adapter._typing_paused = set()
    adapter._fatal_error_message = None
    ids = iter(f"m{i}" for i in range(20))
    adapter.send = AsyncMock(side_effect=lambda **kw: SimpleNamespace(success=True, message_id=next(ids)))
    adapter.edit_message = AsyncMock(
        side_effect=lambda **kw: SimpleNamespace(success=True, message_id=kw["message_id"])
    )

    async def _run() -> None:
        consumer = GatewayStreamConsumer(
            adapter,
            "oc_test",
            StreamConsumerConfig(edit_interval=0.01, buffer_threshold=1, cursor=""),
        )
        task = asyncio.create_task(consumer.run())
        for chunk in ("key: ", _SAMPLE_SK[:12], _SAMPLE_SK[12:30], _SAMPLE_SK[30:]):
            consumer.on_delta(chunk)
            await asyncio.sleep(0.02)
        consumer.finish()
        await task

    asyncio.run(_run())

    delivered = [
        c.kwargs["content"] for c in adapter.send.call_args_list + adapter.edit_message.call_args_list
    ]
    assert delivered
    assert _SAMPLE_SK in delivered[-1]
