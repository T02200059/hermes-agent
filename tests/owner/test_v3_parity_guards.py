"""v2 → v3 全量漏迁核验守卫测试（C02/C04/C10/C12/C13/C15 + D4 实装探针）。"""

from __future__ import annotations

import asyncio
import time
import types
from pathlib import Path

# import before home_io_guard arms per-test
import gateway.run as _gateway_run
import pytest


# ---------------------------------------------------------------------------
# 1. C02: gateway/run.py::_runtime_agent_kwargs 透传 owner_provider_name
# ---------------------------------------------------------------------------

def test_c02_gateway_runtime_agent_kwargs_passes_owner_provider_name():
    rt = {
        "api_key": "k",
        "base_url": "https://example.invalid/v1",
        "provider": "custom",
        "requested_provider": "damodel",
        "owner_provider_name": "damodel",
        "api_mode": "chat_completions",
    }
    kwargs = _gateway_run._runtime_agent_kwargs(rt)
    assert kwargs["owner_provider_name"] == "damodel"


# ---------------------------------------------------------------------------
# 2. C12-upload-guard: OwnerCardsMixin 拦截超限图片/文件并翻译空响应异常
# ---------------------------------------------------------------------------

def test_c12_owner_mixin_image_and_file_upload_guards(tmp_path: Path, monkeypatch):
    from gateway.platforms.base import SendResult
    from owner.feishu import media_guard
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin

    hints: list[str] = []
    super_calls: list[str] = []

    class Base:
        _client = object()

        async def send(self, chat_id, content, reply_to=None, metadata=None):
            hints.append(content)
            return SendResult(success=True)

        async def send_image_file(self, chat_id, image_path, caption=None, reply_to=None, metadata=None, **kw):
            super_calls.append("image")
            return SendResult(success=False, error="Expecting value: line 1 column 1 (char 0)")

        async def _send_uploaded_file_message(
            self, *, chat_id, file_path, reply_to, metadata, caption=None, file_name=None, outbound_message_type="file"
        ):
            super_calls.append("file")
            return SendResult(success=False, error="Expecting value: line 1 column 1 (char 0)")

    class Adapter(OwnerCardsMixin, Base):
        pass

    small = tmp_path / "ok.bin"
    small.write_bytes(b"hello")

    # 1) 图片超限：拦截且不调 super
    monkeypatch.setattr(media_guard, "FEISHU_IMAGE_MAX_BYTES", 3)
    res = asyncio.run(Adapter().send_image_file("oc_1", str(small)))
    assert res.success is False
    assert "10 MB" in (res.error or "")
    assert super_calls == []
    assert any("10 MB" in h for h in hints)

    # 2) 文件超限：拦截且不调 super
    hints.clear()
    monkeypatch.setattr(media_guard, "FEISHU_FILE_MAX_BYTES", 3)
    res2 = asyncio.run(
        Adapter()._send_uploaded_file_message(
            chat_id="oc_1", file_path=str(small), reply_to=None, metadata=None
        )
    )
    assert res2.success is False
    assert "30 MB" in (res2.error or "")
    assert super_calls == []
    assert any("30 MB" in h for h in hints)

    # 3) 未超限但底层返回 JSONDecodeError 文本 → 翻译中文并发提示
    hints.clear()
    monkeypatch.setattr(media_guard, "FEISHU_IMAGE_MAX_BYTES", 1024)
    monkeypatch.setattr(media_guard, "FEISHU_FILE_MAX_BYTES", 1024)
    res3 = asyncio.run(Adapter().send_image_file("oc_1", str(small)))
    assert res3.success is False
    assert "图片上传失败" in (res3.error or "")
    assert super_calls == ["image"]
    assert any("图片上传失败" in h for h in hints)

    hints.clear()
    res4 = asyncio.run(
        Adapter()._send_uploaded_file_message(
            chat_id="oc_1", file_path=str(small), reply_to=None, metadata=None
        )
    )
    assert res4.success is False
    assert "文件上传失败" in (res4.error or "")
    assert super_calls == ["image", "file"]
    assert any("文件上传失败" in h for h in hints)


# ---------------------------------------------------------------------------
# 3. C04: FeishuUserStore 绑定、中文名读写、DM p2p_chat_id 预热、审批回调 toast/脱敏
# ---------------------------------------------------------------------------

def test_c04_owner_mixin_user_store_binding_names_and_p2p_warm(tmp_path: Path):
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin
    from owner.feishu.user_store import FeishuUserStore

    inbound_seen = []
    fake_client = object()

    class Base:
        _connection_mode = "websocket"
        _client = None

        async def connect(self, *args, **kwargs):
            self._client = fake_client
            return True

        def _get_cached_sender_name(self, sender_id):
            return None

        async def _resolve_sender_name_from_api(self, sender_id, *, is_bot=False, aliases=()):
            return "fallback-api"

        async def _process_inbound_message(
            self, *, data, message, sender_id, chat_type, message_id, is_bot=False
        ):
            inbound_seen.append((chat_type, message_id))

    class Adapter(OwnerCardsMixin, Base):
        pass

    adapter = Adapter()
    store = FeishuUserStore(cache_path=tmp_path / "cache.json")
    adapter.__dict__["_owner_user_store"] = store

    # WebSocket connect 后必须自动绑定 _user_store._client
    assert asyncio.run(adapter.connect()) is True
    assert store._client is fake_client

    # _get_cached_sender_name 优先读 FeishuUserStore
    store.seed_cached_name("ou_alice", "爱丽丝", time.time() + 3600)
    assert adapter._get_cached_sender_name("ou_alice") == "爱丽丝"

    # DM 入站消息自动预热 open_id -> p2p_chat_id
    msg = types.SimpleNamespace(chat_id="oc_dm_1")
    sender = types.SimpleNamespace(open_id="ou_alice")
    asyncio.run(
        adapter._process_inbound_message(
            data=None, message=msg, sender_id=sender, chat_type="p2p", message_id="om_1"
        )
    )
    assert store.get_p2p_chat_id("ou_alice") == "oc_dm_1"
    assert inbound_seen == [("p2p", "om_1")]


def test_c04_owner_mixin_approval_callback_toast_and_scrub_open_id():
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin

    toasts: list[str] = []

    class Base:
        _approval_state: dict = {}

        def _card_toast(self, text: str):
            toasts.append(text)
            return {"toast": text}

        def _handle_approval_card_action(self, *, event, action_value, loop):
            return {"super": True}

    class Adapter(OwnerCardsMixin, Base):
        pass

    adapter = Adapter()
    # 重复点击已处理审批卡 → toast 而非空响应
    resp = adapter._handle_approval_card_action(
        event=None, action_value={"approval_id": 999, "hermes_action": "approve_once"}, loop=None
    )
    assert "toast" in resp and len(toasts) == 1

    # _build_resolved_approval_card 不泄漏原始 ou_xxx，且保留正文
    card = adapter._build_resolved_approval_card(
        choice="once", user_name="ou_123456789", body="```bash\nls\n```\n**命令说明**\n列出目录"
    )
    md = card["elements"][0]["content"]
    assert "ou_123456789" not in md
    assert "列出目录" in md


# ---------------------------------------------------------------------------
# 4. C15: openviking_owner_recall_patch 延迟挂接 user memory plugin
# ---------------------------------------------------------------------------

def test_c15_openviking_deferred_dedup_hook_patches_lazy_provider(monkeypatch):
    import plugins.memory as mem_plugins
    from owner.patches import openviking_owner_recall_patch as ov_patch

    class OpenVikingMemoryProvider:
        @classmethod
        def _select_recall_candidates(cls, items, query, *, limit, score_threshold):
            return items

    orig_loader = mem_plugins._load_provider_from_dir
    monkeypatch.setattr(mem_plugins, "_load_provider_from_dir", lambda d, *a, **kw: OpenVikingMemoryProvider())
    prev_applied = dict(ov_patch._applied)
    prev_cls = ov_patch._patched_provider_cls
    prev_origs = dict(ov_patch._originals)
    try:
        ov_patch._applied["dedup"] = False
        ov_patch._patched_provider_cls = None
        assert ov_patch._install_deferred_dedup_hook() is True
        prov = mem_plugins._load_provider_from_dir(Path("/tmp/fake-ov"))
        assert isinstance(prov, OpenVikingMemoryProvider)
        assert ov_patch._applied["dedup"] is True
        # 验证 peer-mirror 去重生效
        deduped = OpenVikingMemoryProvider._select_recall_candidates(
            [
                {"uri": "viking://user/yangtb/memories/a.md"},
                {"uri": "viking://user/yangtb/peers/hermes/memories/a.md"},
                {"uri": "viking://user/yangtb/memories/b.md"},
            ],
            "q",
            limit=10,
            score_threshold=0.0,
        )
        assert len(deduped) == 2
    finally:
        mem_plugins._load_provider_from_dir = orig_loader
        ov_patch._applied.clear()
        ov_patch._applied.update(prev_applied)
        ov_patch._patched_provider_cls = prev_cls
        ov_patch._originals.clear()
        ov_patch._originals.update(prev_origs)


def test_c15_openviking_prefetch_text_dedup_for_external_plugin(monkeypatch):
    import plugins.memory as mem_plugins
    from owner.patches import openviking_owner_recall_patch as ov_patch

    class OpenVikingMemoryProvider:
        def prefetch(self, query: str, *, session_id: str = "") -> str:
            return (
                "- [viking://user/yangtb/memories/a.md] 用户偏好中文\n"
                "  detail line 1\n"
                "- [viking://user/yangtb/peers/hermes/memories/a.md] 用户偏好中文\n"
                "  detail line dup\n"
                "- [viking://user/yangtb/memories/b.md] 另一条记忆\n"
            )

    orig_loader = mem_plugins._load_provider_from_dir
    monkeypatch.setattr(mem_plugins, "_load_provider_from_dir", lambda d, *a, **kw: OpenVikingMemoryProvider())
    prev_applied = dict(ov_patch._applied)
    prev_cls = ov_patch._patched_provider_cls
    prev_attr = ov_patch._patched_dedup_attr
    prev_origs = dict(ov_patch._originals)
    try:
        ov_patch._applied["dedup"] = False
        ov_patch._patched_provider_cls = None
        ov_patch._patched_dedup_attr = None
        assert ov_patch._install_deferred_dedup_hook() is True
        prov = mem_plugins._load_provider_from_dir(Path("/tmp/fake-ov-v3"))
        assert ov_patch._applied["dedup"] is True
        assert ov_patch._patched_dedup_attr == "prefetch"
        out = prov.prefetch("query")
        assert "viking://user/yangtb/memories/a.md" in out
        assert "viking://user/yangtb/peers/hermes/memories/a.md" not in out
        assert "detail line dup" not in out
        assert "viking://user/yangtb/memories/b.md" in out
    finally:
        mem_plugins._load_provider_from_dir = orig_loader
        ov_patch._applied.clear()
        ov_patch._applied.update(prev_applied)
        ov_patch._patched_provider_cls = prev_cls
        ov_patch._patched_dedup_attr = prev_attr
        ov_patch._originals.clear()
        ov_patch._originals.update(prev_origs)


# ---------------------------------------------------------------------------
# 5. C13 recap: on_session_reset 清理 old_session_id
# ---------------------------------------------------------------------------

def test_c13_recap_on_session_reset_clears_old_session_id(monkeypatch):
    from owner.explainers.recap import auto as recap_auto

    cleared: list[str] = []
    monkeypatch.setattr(recap_auto, "_clear_turn_state", lambda *keys: cleared.extend(keys))
    recap_auto._on_session_reset(
        session_key="agent:main:feishu:dm:oc_1",
        session_id="new-sid-2",
        old_session_id="old-sid-1",
    )
    assert "old-sid-1" in cleared
    assert "new-sid-2" in cleared


# ---------------------------------------------------------------------------
# 6. D4: 关键 P1 补丁与 FeishuAdapter 实装契约探针
# ---------------------------------------------------------------------------

def test_d4_live_patch_contracts_and_owner_feishu_mro():
    from owner.feishu import adapter_patches, doc_tool, drive_tool_patch
    from owner.feishu.owner_cards_mixin import OwnerCardsMixin
    from owner.patches import gateway_turn_hooks, qqbot_adapter_patches
    from tools.registry import registry

    assert gateway_turn_hooks.apply_all() is True
    assert all(gateway_turn_hooks._APPLIED.values())
    assert doc_tool.apply_patch() is True
    assert registry.get_entry("feishu_doc_read").handler is doc_tool.handle_feishu_doc_read
    assert drive_tool_patch.apply_patch() is True
    # 外部插件（由 tests/owner/conftest.py 自举加载）补丁均应成功
    assert adapter_patches.apply_all() is True
    assert qqbot_adapter_patches.apply_all() is True

    from gateway.platform_registry import platform_registry

    entry = platform_registry.get("feishu")
    assert entry is not None
    assert isinstance(entry.adapter_factory, type)
    assert issubclass(entry.adapter_factory, OwnerCardsMixin)
