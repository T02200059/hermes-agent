"""C02 follow-up: conversation SELECT 必须覆盖 OWNED 快照列。

迁移到 persistence 后，投影常量移到 _store/core.py；这里守两条不变量：
1) 投影里必须有 owner_provider_name（第二个 Feishu 轮次读历史时曾因缺列 IndexError）；
2) 投影必须包含 agent 侧构建历史行时会用到的标识列。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _parse_conversation_columns() -> set[str]:
    text = (ROOT / "persistence/sqlite/conversation/_store/core.py").read_text(encoding="utf-8")
    m = re.search(r"_CONVERSATION_ROW_COLUMNS = \(\n(.*?)\n\)", text, re.DOTALL)
    assert m, "_CONVERSATION_ROW_COLUMNS not found"
    return {
        c.strip()
        for c in "".join(re.findall(r'"([^"]+)"', m.group(1))).split(",")
        if c.strip()
    }


def test_conversation_row_columns_cover_owned_snapshot_columns():
    conv = _parse_conversation_columns()
    # C02 显式要求：归因列必须可读，否则第二轮历史加载会失败
    assert "owner_provider_name" in conv
    for col in ("message_uid", "absorbed_message_uids", "tool_call_uids", "tool_call_uid", "display_kind"):
        assert col in conv
