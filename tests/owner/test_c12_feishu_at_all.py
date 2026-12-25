"""C12-at-all（方案 B）守卫测试：飞书群聊忽略 @所有人（@_all），支持 overlay.yaml 热开关。

覆盖：
1. 普通群（require_mention=True）：纯 @_all（text 与 post）拒绝；@_all + 显式 @机器人 放行；纯 @机器人 放行。
2. 免 @ 群（require_mention=False）：普通消息放行；纯 @_all 拒绝（at_all_ignored）；@_all + 显式 @机器人 放行。
3. 私聊（p2p）：内容含 @_all 字面量不受影响。
4. overlay.yaml 热开关：feishu.ignore_at_all=false 恢复上游行为（@_all 放行）；缺省或 true 时默认拦截。
5. 通过真实的 OwnerFeishuAdapter（由 install_owner_adapter 构造的动态子类）验证。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gateway.config import PlatformConfig
from owner.plugin_bridge import feishu_adapter_class


def _make_adapter(*, require_mention: bool = True, group_policy: str = "open"):
    adapter_cls = feishu_adapter_class()
    assert adapter_cls is not None, "feishu plugin adapter must be registered in tests/owner"
    cfg = PlatformConfig(
        extra={
            "default_group_policy": group_policy,
            "require_mention": require_mention,
        }
    )
    adapter = adapter_cls(cfg)
    adapter._bot_open_id = "ou_bot"
    adapter._bot_user_id = "u_bot"
    adapter._bot_name = "Hermes"
    return adapter


def _user_sender(open_id: str = "ou_alice"):
    return SimpleNamespace(
        sender_type="user",
        sender_id=SimpleNamespace(open_id=open_id, user_id="", union_id=""),
    )


def _bot_mention(key: str = "@_user_1", open_id: str = "ou_bot", name: str = "Hermes"):
    return SimpleNamespace(
        key=key,
        id=SimpleNamespace(open_id=open_id, user_id=""),
        name=name,
    )


def _all_mention():
    return SimpleNamespace(
        key="@_all",
        id=SimpleNamespace(open_id="", user_id=""),
        name="所有人",
    )


@pytest.fixture
def patch_overlay(monkeypatch):
    state: dict = {}
    monkeypatch.setattr("owner.patch_config.load_owner_config", lambda *a, **kw: state)
    return state


def test_group_require_mention_rejects_at_all_text_and_post(patch_overlay):
    adapter = _make_adapter(require_mention=True)
    sender = _user_sender()

    # text 纯 @_all（mentions 为空与含 @_all 两种 SDK 形态）
    msg_text_bare = SimpleNamespace(
        chat_type="group",
        chat_id="oc_g1",
        message_type="text",
        content=json.dumps({"text": "@_all 明天下午三点开会"}),
        mentions=[],
    )
    assert adapter._mentions_self(msg_text_bare) is False
    assert adapter._admit(sender, msg_text_bare) == "group_policy_rejected"

    msg_text_with_mention = SimpleNamespace(
        chat_type="group",
        chat_id="oc_g1",
        message_type="text",
        content=json.dumps({"text": "@_all 明天下午三点开会"}),
        mentions=[_all_mention()],
    )
    assert adapter._mentions_self(msg_text_with_mention) is False
    assert adapter._admit(sender, msg_text_with_mention) == "group_policy_rejected"

    # post 富文本纯 @_all
    post_payload = {
        "zh_cn": {
            "title": "通知",
            "content": [[{"tag": "at", "user_id": "@_all"}, {"tag": "text", "text": " 放假通知"}]],
        }
    }
    msg_post_all = SimpleNamespace(
        chat_type="group",
        chat_id="oc_g1",
        message_type="post",
        content=json.dumps(post_payload),
        mentions=[],
    )
    assert adapter._mentions_self(msg_post_all) is False
    assert adapter._admit(sender, msg_post_all) == "group_policy_rejected"


def test_group_require_mention_allows_explicit_bot_with_or_without_at_all(patch_overlay):
    adapter = _make_adapter(require_mention=True)
    sender = _user_sender()

    # @_all + 显式 @机器人
    msg_both = SimpleNamespace(
        chat_type="group",
        chat_id="oc_g1",
        message_type="text",
        content=json.dumps({"text": "@_all @_user_1 帮我记一下会议纪要"}),
        mentions=[_all_mention(), _bot_mention()],
    )
    assert adapter._mentions_self(msg_both) is True
    assert adapter._admit(sender, msg_both) is None

    # 纯显式 @机器人
    msg_bot_only = SimpleNamespace(
        chat_type="group",
        chat_id="oc_g1",
        message_type="text",
        content=json.dumps({"text": "@_user_1 查一下状态"}),
        mentions=[_bot_mention()],
    )
    assert adapter._mentions_self(msg_bot_only) is True
    assert adapter._admit(sender, msg_bot_only) is None


def test_free_response_group_blocks_at_all_but_allows_normal_and_explicit_bot(patch_overlay):
    """方案 B 核心契约：require_mention=False（免 @ 群）下，普通消息照常放行，
    但纯 @_all 公告被拒，@_all + 显式 @机器人 仍放行。"""
    adapter = _make_adapter(require_mention=False)
    sender = _user_sender()

    # 普通消息：放行
    msg_plain = SimpleNamespace(
        chat_type="group",
        chat_id="oc_free",
        message_type="text",
        content=json.dumps({"text": "帮我看下最新日志"}),
        mentions=[],
    )
    assert adapter._admit(sender, msg_plain) is None

    # 纯 @_all：拒绝
    msg_at_all = SimpleNamespace(
        chat_type="group",
        chat_id="oc_free",
        message_type="text",
        content=json.dumps({"text": "@_all 本周五封版"}),
        mentions=[_all_mention()],
    )
    assert adapter._admit(sender, msg_at_all) == "at_all_ignored"

    # post 纯 @_all：拒绝
    msg_post_all = SimpleNamespace(
        chat_type="group",
        chat_id="oc_free",
        message_type="post",
        content=json.dumps({"zh_cn": {"content": [[{"tag": "at", "user_id": "@_all"}]]}}),
        mentions=[],
    )
    assert adapter._admit(sender, msg_post_all) == "at_all_ignored"

    # @_all + 显式 @机器人：放行
    msg_both = SimpleNamespace(
        chat_type="group",
        chat_id="oc_free",
        message_type="text",
        content=json.dumps({"text": "@_all @_user_1 顺便发个通知"}),
        mentions=[_all_mention(), _bot_mention()],
    )
    assert adapter._admit(sender, msg_both) is None


def test_dm_not_affected_by_at_all_literal(patch_overlay):
    adapter = _make_adapter(require_mention=True)
    sender = _user_sender()
    dm_msg = SimpleNamespace(
        chat_type="p2p",
        chat_id="oc_dm",
        message_type="text",
        content=json.dumps({"text": "测试字面量 @_all 不会被误杀"}),
        mentions=[],
    )
    assert adapter._admit(sender, dm_msg) is None


def test_overlay_switch_can_disable_ignore_at_all(patch_overlay):
    adapter_gated = _make_adapter(require_mention=True)
    adapter_free = _make_adapter(require_mention=False)
    sender = _user_sender()
    msg_at_all = SimpleNamespace(
        chat_type="group",
        chat_id="oc_g1",
        message_type="text",
        content=json.dumps({"text": "@_all 全体同步"}),
        mentions=[_all_mention()],
    )

    # 缺省为 True → 拦截
    assert adapter_gated._admit(sender, msg_at_all) is not None
    assert adapter_free._admit(sender, msg_at_all) == "at_all_ignored"

    # 热切换为 False → 恢复上游行为（两类群均放行）
    patch_overlay["feishu"] = {"ignore_at_all": False}
    assert adapter_gated._mentions_self(msg_at_all) is True
    assert adapter_gated._admit(sender, msg_at_all) is None
    assert adapter_free._admit(sender, msg_at_all) is None

    # 字符串 "false" / "true" 兼容
    patch_overlay["feishu"] = {"ignore_at_all": "true"}
    assert adapter_gated._mentions_self(msg_at_all) is False
    assert adapter_free._admit(sender, msg_at_all) == "at_all_ignored"
