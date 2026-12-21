"""Feishu Auto-Card: wrap long text in interactive cards when streaming is off.

Core logic extracted from gateway/platforms/feishu.py per二次开发规范:
- P1 import 编排: core in owner/, feishu.py only does import + call
- Owner directory: all custom logic lives under owner/

Usage in feishu.py send():
    from owner.feishu.auto_card import try_auto_card
    result = await try_auto_card(adapter, formatted, metadata, chat_id=chat_id)
    if result is not None:
        return result
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

from owner.patch_config import load_patch_config

if TYPE_CHECKING:
    # [owner] A1-2 飞书适配器已迁出 core，由官方插件提供；运行时经 plugin_bridge 解析。
    from owner.plugin_bridge import FeishuAdapter  # [owner] A1-2 插件适配器（仅类型注解）

try:
    from gateway.platforms.base import SendResult
except ImportError:
    SendResult = None  # type: ignore[misc,assignment]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_AUTO_CARD_THRESHOLD = 20

# P64 — Auto-card split constants (text-content budget, not JSON bytes).
_AUTO_CARD_SPLIT_DEFAULT_MAX_CHARS = 24000
_AUTO_CARD_SPLIT_MIN_MAX_CHARS = 8000
_AUTO_CARD_SPLIT_MAX_MAX_CHARS = 29000
_AUTO_CARD_SPLIT_MD_TABLE_MAX = 4
_AUTO_CARD_SPLIT_MD_TABLE_ROW_MAX = 5  # body rows, excludes the header row
_AUTO_CARD_SPLIT_CODE_BLOCK_MAX = 4000
# Loose GFM table locator: header line + separator line.
_AUTO_CARD_SPLIT_TABLE_HEADER_RE = re.compile(
    r"(?:^|\n)(\|[^\n]+\|\s*\n\|[-:|\s]+\|)([^\n]*(?:\n[^\n]*)*?)(?=\n\s*\n|\n[^\s|]|\Z)",
    re.MULTILINE,
)


# ---------------------------------------------------------------------------
# Data class
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _FeishuCardPlan:
    """Pre-flight result for auto-card dispatch.

    can_use_card=False → skip card path, fall through to plain text.
    needs_split=True (with can_use_card=True) → chunk the body before wrapping.
    risk_reasons is logged at INFO when can_use_card is False.
    estimated_json_bytes is for the largest single chunk; logging only.
    """

    can_use_card: bool
    needs_split: bool
    risk_reasons: tuple[str, ...] = ()
    estimated_json_bytes: int = 0


# ---------------------------------------------------------------------------
# Config readers (fail-open, never block main flow)
# ---------------------------------------------------------------------------

def get_auto_card_threshold() -> int:
    """Read auto-card threshold from overlay.yaml.

    Reads ``owner.feishu_card.auto_card_threshold``.
    Falls back to 20 if overlay.yaml is missing or the key is absent.
    Returns 0 if ``auto_card_threshold`` is explicitly set ≤ 0 (disabled).
    """
    try:
        patch = load_patch_config()
        threshold = patch.get("feishu_card", {}).get(
            "auto_card_threshold", _DEFAULT_AUTO_CARD_THRESHOLD
        )
        return max(0, int(threshold))
    except Exception:
        return _DEFAULT_AUTO_CARD_THRESHOLD


def is_auto_card_enabled() -> bool:
    """auto-card 总开关：overlay ``feishu_card.auto_card_enabled``（默认开）。

    显式写 false 时整条 auto-card 路径关闭，所有回复走普通消息；阈值
    ``auto_card_threshold: 0`` 是同义的旧写法，两者都支持。
    """
    try:
        patch = load_patch_config()
        return bool(patch.get("feishu_card", {}).get("auto_card_enabled", True))
    except Exception:
        return True


def get_auto_card_split_enabled() -> bool:
    """Read auto-card splitting master switch from overlay.yaml.

    Reads ``owner.feishu_card.split_enabled``.
    Defaults to True. When False, the pre-flight check still runs (so we
    can log why the body would have split) but the actual split/loop is
    skipped; the whole body is sent as one card or falls through to text.
    """
    try:
        patch = load_patch_config()
        return bool(patch.get("feishu_card", {}).get("split_enabled", True))
    except Exception:
        return True


def get_auto_card_split_max_chars() -> int:
    """Read per-card text-content budget from overlay.yaml.

    Reads ``owner.feishu_card.split_max_chars``.
    Clamped to [_AUTO_CARD_SPLIT_MIN_MAX_CHARS, _AUTO_CARD_SPLIT_MAX_MAX_CHARS].
    Default 24000 (≈ 6 KB JSON slack under the 30 KB Feishu content cap).
    """
    try:
        patch = load_patch_config()
        raw = patch.get("feishu_card", {}).get(
            "split_max_chars", _AUTO_CARD_SPLIT_DEFAULT_MAX_CHARS
        )
        value = int(raw)
    except Exception:
        value = _AUTO_CARD_SPLIT_DEFAULT_MAX_CHARS
    return max(
        _AUTO_CARD_SPLIT_MIN_MAX_CHARS,
        min(_AUTO_CARD_SPLIT_MAX_MAX_CHARS, value),
    )


def is_feishu_streaming_disabled() -> bool:
    """Check whether streaming is explicitly disabled for feishu platform.

    Reads ``display.platforms.feishu.streaming`` from config.yaml via the
    unified ``load_config_readonly()`` loader (mtime-cached, no raw I/O).
    Auto-card only activates when streaming is off, because streaming mode
    chops the response into short chunks that never reach the length threshold.
    """
    try:
        from hermes_cli.config import load_config_readonly
        cfg = load_config_readonly()
        platforms = cfg.get("display", {}).get("platforms") or {}
        feishu_cfg = platforms.get("feishu") or {}
        return feishu_cfg.get("streaming", True) is False
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Card construction
# ---------------------------------------------------------------------------

def _build_card_elements(markdown_text: str, footer: str = "") -> list[dict[str, Any]]:
    """Build the body elements for an auto-card."""
    elements: list[dict[str, Any]] = [{"tag": "markdown", "content": markdown_text}]
    if footer:
        # [owner] auto-card: render footer after a horizontal divider
        elements.append({"tag": "hr"})
        elements.append({"tag": "markdown", "content": footer})
    return elements


def make_auto_card(markdown_text: str, footer: str = "") -> dict[str, Any]:
    """Build the auto-card JSON envelope around a single markdown body.

    Optional footer is rendered after a horizontal divider.
    """
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "body": {
            "elements": _build_card_elements(markdown_text, footer=footer),
        },
    }


def estimate_auto_card_json_bytes(markdown_text: str, footer: str = "") -> int:
    """Byte length of the serialized auto-card JSON for this body.

    Includes the hr + footer markdown elements when footer is non-empty.
    """
    return len(
        json.dumps(
            {
                "schema": "2.0",
                "config": {"wide_screen_mode": True},
                "body": {"elements": _build_card_elements(markdown_text, footer=footer)},
            },
            ensure_ascii=False,
        ).encode("utf-8")
    )


# ---------------------------------------------------------------------------
# [owner] Notice cards — 状态类告警的「带标题」卡片
# ---------------------------------------------------------------------------
# 背景：状态告警（`agent._emit_warning` → status_callback → adapter.send）会
# 命中下面的 try_auto_card，于是被包成 interactive card。但 make_auto_card 只
# 有 body，没有 header —— 告警和普通长回复长得一样，用户扫一眼分不出来。
#
# 这里按「正文前缀」匹配一组规则，命中的正文改用带 header 的卡片：
#   header.title  = 规则的 title（一眼可辨的告警名）
#   header.template = orange（告警色；飞书模板色 blue/green/red/orange/...）
#   strip_prefix  = 是否把前缀从正文里摘掉（避免标题与正文首行重复）
#
# 规则表可用 overlay.yaml 覆盖：owner.feishu_card.notice_titles
#   notice_titles:
#     - prefix: "💡 [stream-guard]"
#       title: "💡 [stream-guard] 生成退化告警"
#       template: orange
#       strip_prefix: true
# 传空列表即可整体关闭（所有消息退回无标题的 make_auto_card）。
_DEFAULT_NOTICE_RULES: tuple[dict[str, Any], ...] = (
    {
        "prefix": "💡 [stream-guard]",
        "title": "💡 [stream-guard] 生成退化告警",
        "template": "orange",
        "strip_prefix": True,
    },
    {
        # [owner] progress explainer 旁白：prefix 须与
        # owner/explainers/progress 投递 PREFIX 字面一致。
        "prefix": "🧭 系统提示：",
        "title": "🧭 当前进度",
        "template": "blue",
        "strip_prefix": True,
    },
    {
        # [owner] english explainer：PREFIX 须与 owner/explainers/english 一致。
        "prefix": "🔤 系统提示：",
        "title": "🔤 英文解说",
        "template": "blue",
        "strip_prefix": True,
    },
    {
        # [owner] C13 recap：PREFIX 须与 owner/explainers/recap/prompt.py 一致。
        # 进 DEFAULTS 后 overlay 可不再复写整表 notice_titles（替换语义）。
        # 标题色：橘黄（飞书 schema template=orange；yellow 偏浅黄，非橘）。
        "prefix": "📋 系统提示：",
        "title": "📋 会话回顾",
        "template": "orange",
        "strip_prefix": True,
    },
    {
        # [owner] plain：PREFIX 须与 owner/explainers/plain/prompt.py 一致。
        # 绿色：这是辅助解读，不是告警（告警用 orange）。
        "prefix": "🗣️ 系统提示：",
        "title": "🗣️ 人话版",
        "template": "green",
        "strip_prefix": True,
    },
)


def get_notice_rules() -> list[dict[str, Any]]:
    """告警卡规则表：overlay.yaml 的 ``owner.feishu_card.notice_titles`` 覆盖内置。

    缺省 / 非法 / 读取失败 → 内置默认规则（fail-open，绝不阻断发送）。
    """
    try:
        patch = load_patch_config()
        raw = patch.get("feishu_card", {}).get("notice_titles")
    except Exception:
        raw = None
    if not isinstance(raw, list):
        return [dict(rule) for rule in _DEFAULT_NOTICE_RULES]

    rules: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        prefix = str(item.get("prefix") or "")
        if not prefix:
            continue
        rules.append(
            {
                "prefix": prefix,
                "title": str(item.get("title") or prefix),
                "template": str(item.get("template") or "orange"),
                "strip_prefix": bool(item.get("strip_prefix", True)),
            }
        )
    return rules


def match_notice_rule(text: str) -> Optional[dict[str, Any]]:
    """正文（lstrip 后）以某条规则的前缀开头 → 返回该规则；否则 None。"""
    head = (text or "").lstrip()
    if not head:
        return None
    for rule in get_notice_rules():
        if head.startswith(rule["prefix"]):
            return rule
    return None


def _strip_notice_prefix(text: str, prefix: str) -> str:
    """摘掉正文开头的告警前缀及其后的分隔符（``：``/``:``/空白）。"""
    body = (text or "").lstrip()
    if body.startswith(prefix):
        body = body[len(prefix):].lstrip("：: \t")
    return body


def make_notice_card(markdown_text: str, rule: dict[str, Any]) -> dict[str, Any]:
    """带 header 的告警卡：标题取自规则，正文为告警原文。"""
    if rule.get("strip_prefix"):
        body = _strip_notice_prefix(markdown_text, rule["prefix"])
    else:
        body = markdown_text
    if not body.strip():
        # 正文只有前缀本身时不能把 body 掏空（空 markdown 元素渲染成空卡）。
        body = markdown_text
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"content": rule["title"], "tag": "plain_text"},
            "template": rule["template"],
        },
        "body": {"elements": [{"tag": "markdown", "content": body}]},
    }


# ---------------------------------------------------------------------------
# [owner] C11: 卡片 v1 降级形状
# ---------------------------------------------------------------------------
# 2026-11-26 实测：同样内容用 schema 2.0 发出，飞书无论回 code 0 还是 [2200]，聊天里
# 落下的都是占位卡「请升级至最新版本客户端，以查看内容」；换成 v1（config + elements）
# 正文就能正常渲染。所以 v2 失败时先降 v1，v1 也失败才退回纯文本。


def make_auto_card_v1(markdown_text: str, footer: str = "") -> dict[str, Any]:
    """v1 形状的 auto-card：同一段正文，不带 schema 2.0 声明。"""
    return {
        "config": {"wide_screen_mode": True},
        "elements": _build_card_elements(markdown_text, footer=footer),
    }


def make_notice_card_v1(markdown_text: str, rule: dict[str, Any]) -> dict[str, Any]:
    """v1 形状的告警卡：header + 单个 markdown 元素。"""
    if rule.get("strip_prefix"):
        body = _strip_notice_prefix(markdown_text, rule["prefix"])
    else:
        body = markdown_text
    if not body.strip():
        body = markdown_text
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"content": rule["title"], "tag": "plain_text"},
            "template": rule["template"],
        },
        "elements": [{"tag": "markdown", "content": body}],
    }


# ---------------------------------------------------------------------------
# Feasibility pre-check
# ---------------------------------------------------------------------------

def _count_markdown_tables(text: str) -> int:
    """Return the number of GFM tables in ``text`` (header + separator match)."""
    return sum(1 for _ in _AUTO_CARD_SPLIT_TABLE_HEADER_RE.finditer(text))


def _find_md_table_with_too_many_rows(text: str, limit: int) -> list[str]:
    """Return human-readable row counts for tables exceeding ``limit`` body rows."""
    offenders: list[str] = []
    for match in _AUTO_CARD_SPLIT_TABLE_HEADER_RE.finditer(text):
        body = match.group(2) or ""
        row_lines = [ln for ln in body.splitlines() if ln.strip()]
        if len(row_lines) > limit:
            offenders.append(f"table with {len(row_lines)} body rows")
    return offenders


def _find_code_block_over(text: str, limit: int) -> list[str]:
    """Return sizes of fenced code blocks that exceed ``limit`` characters."""
    offenders: list[str] = []
    in_fence = False
    buf: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            if in_fence:
                block = "\n".join(buf)
                if len(block) > limit:
                    offenders.append(f"code block {len(block)} chars")
                in_fence = False
                buf = []
            else:
                in_fence = True
                buf = []
        elif in_fence:
            buf.append(line)
    return offenders


def _evaluate_card_feasibility(text: str, footer: str = "") -> _FeishuCardPlan:
    """Decide whether ``text`` can be auto-carded, and whether to split first.

    The JSON-byte estimate is the final authority on needs_split. The risk
    detectors catch Feishu-specific table/code-block ceilings that are not
    expressible as a single byte count: a 4 KB markdown body with 5 nested
    tables is well under 30 KB but still renders broken in the Feishu client,
    so we must downgrade to plain text.
    """
    risks: list[str] = []

    table_count = _count_markdown_tables(text)
    if table_count > _AUTO_CARD_SPLIT_MD_TABLE_MAX:
        risks.append(
            f"markdown table count {table_count} > {_AUTO_CARD_SPLIT_MD_TABLE_MAX} Feishu limit"
        )

    too_many = _find_md_table_with_too_many_rows(text, _AUTO_CARD_SPLIT_MD_TABLE_ROW_MAX)
    risks.extend(too_many)

    long_code = _find_code_block_over(text, _AUTO_CARD_SPLIT_CODE_BLOCK_MAX)
    risks.extend(long_code)

    if risks:
        return _FeishuCardPlan(
            can_use_card=False,
            needs_split=False,
            risk_reasons=tuple(risks),
            estimated_json_bytes=estimate_auto_card_json_bytes(text, footer=footer),
        )

    budget = get_auto_card_split_max_chars()
    estimated = estimate_auto_card_json_bytes(text, footer=footer)
    if len(text) > budget:
        return _FeishuCardPlan(
            can_use_card=True,
            needs_split=True,
            risk_reasons=(),
            estimated_json_bytes=estimated,
        )
    return _FeishuCardPlan(
        can_use_card=True,
        needs_split=False,
        risk_reasons=(),
        estimated_json_bytes=estimated,
    )


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------

def _line_starts_fence(line: str) -> bool:
    """True for a fenced-code opening line, matching ``_find_code_block_over``.

    Counts as a fence only lines whose first non-space chars are ``\\`\\`\\``.
    Literal ``\\`\\`\\`` substrings inside a code span / inline code do NOT
    flip fence parity (the previous ``text.count("\\`\\`\\`") % 2`` heuristic
    did, which broke on bodies containing backtick-tickled examples).
    """
    return line.lstrip().startswith("```")


def _find_leading_table_end(text: str) -> int:
    """Return the exclusive end index of a GFM table that begins ``text``.

    A table "begins" when the first non-blank line is a header row
    (``| ... |``) immediately followed by a separator row
    (``| --- | ... |``). The table extends through every subsequent line
    that still looks like a table row (``|``-bearing, non-blank). Returns 0
    when ``text`` does not start with a table.

    Used by ``_split_text_for_card`` so a table is never split across two
    cards — table rows are only ``\\n``-separated, so the old paragraph /
    line / space cut priority would land between two rows and shatter the
    rendering.
    """
    lines = text.splitlines()
    if len(lines) < 2:
        return 0
    # Skip nothing — table must start at the very front (the caller already
    # lstrips leading newlines). First two lines must be header + separator.
    if not _AUTO_CARD_SPLIT_TABLE_HEADER_RE.match(text.lstrip("\n")):
        return 0
    header = lines[0]
    sep = lines[1]
    if "|" not in header or "|" not in sep:
        return 0
    if not re.match(r"^\s*\|?[\s:|-]+\|?\s*$", sep) or "-" not in sep:
        return 0
    # Consume contiguous table rows (lines containing a pipe).
    end_line = 2
    while end_line < len(lines):
        ln = lines[end_line]
        if not ln.strip() or "|" not in ln:
            break
        end_line += 1
    # Length of lines[0:end_line] joined with newlines + trailing newline.
    return sum(len(lines[i]) + 1 for i in range(end_line))


def _split_text_for_card(text: str, max_chars: int) -> list[str]:
    """Paragraph-aware splitter that keeps fenced code blocks and GFM tables intact.

    Cut priority (in order): paragraph break ``\\n\\n``, line break ``\\n``,
    space. When a cut lands inside a fenced block the fence is closed on the
    current chunk and reopened (with the original language tag) on the next
    chunk. A GFM table at the start of the remaining text is treated as an
    atomic unit — the whole table is taken in one chunk (or, if larger than
    the budget, hard-cut at a row boundary as the last resort) rather than
    letting the splitter land between two rows. ``INDICATOR_RESERVE = 30``
    leaves room for the ``_(N/M)_`` indicator appended by the caller.
    """
    if len(text) <= max_chars:
        return [text]

    FENCE_CLOSE = "\n```"
    INDICATOR_RESERVE = 30

    chunks: list[str] = []
    remaining = text
    carry_lang: Optional[str] = None

    while remaining:
        prefix = f"```{carry_lang}\n" if carry_lang is not None else ""
        headroom = max_chars - INDICATOR_RESERVE - len(prefix) - len(FENCE_CLOSE)

        # High#3: atomic GFM table at the head. Extend the cut to cover the
        # whole table so we don't land between two rows.
        table_end = _find_leading_table_end(remaining)
        if table_end > 0:
            if table_end >= len(remaining):
                cut = len(remaining)
            elif headroom < 1:
                # Degenerate dense content: hard cut.
                cut = max_chars
            elif table_end <= headroom:
                # Whole table fits in this chunk — take it whole.
                cut = table_end
                while cut < len(remaining) and remaining[cut] == "\n":
                    cut += 1
            else:
                # Table bigger than one chunk. Walk row-by-row to the last
                # row that still fits, rather than splitting mid-row.
                lines = remaining.splitlines()
                acc = len(lines[0]) + 1 + len(lines[1]) + 1  # header + sep
                cut = acc
                for ln in lines[2:]:
                    if acc + len(ln) + 1 > headroom:
                        break
                    acc += len(ln) + 1
                    cut = acc
        elif headroom < 1:
            # Degenerate: content is so dense that no splitter cut can produce
            # anything smaller than the budget. Take a hard cut at max_chars.
            cut = max_chars
        else:
            cut = 0
            for sep in ("\n\n", "\n", " "):
                idx = remaining.rfind(sep, 0, headroom)
                if idx > 0:
                    cut = idx + len(sep)
                    break
            if cut <= 0:
                cut = headroom

        body = prefix + remaining[:cut].rstrip()

        # Medium#4: line-based fence parity instead of substring count. The
        # old ``body.count("```") % 2 == 1`` counted literal backticks inside
        # inline code / prose and falsely flipped parity, leaking the fence.
        last_fence_line = -1
        fence_line_count = 0
        for i, line in enumerate(body.split("\n")):
            if _line_starts_fence(line):
                fence_line_count += 1
                last_fence_line = i
        inside_fence = (fence_line_count % 2) == 1

        if inside_fence and last_fence_line >= 0:
            # Medium#5: when the opening fence has NO info string (bare ```),
            # ``body[last_open+3:]`` would grab the first line of code as the
            # carry language. Detect an empty/whitespace-only info string and
            # explicitly reset carry_lang to "" so the next chunk reopens with
            # a bare ``` rather than smuggling code as a language tag.
            joined = body.split("\n")
            open_line = joined[last_fence_line]
            info = open_line.lstrip()[3:].strip()
            if info == "":
                carry_lang = ""
            else:
                # First token of the info string is the language; ignore any
                # trailing whitespace-only remainder.
                carry_lang = info.split()[0]
            body += FENCE_CLOSE
        else:
            carry_lang = None

        chunks.append(body.strip("\n"))
        remaining = remaining[cut:].lstrip("\n")

    return [c for c in chunks if c]


# ---------------------------------------------------------------------------
# Main entry point: try_auto_card
# ---------------------------------------------------------------------------

# [owner] C11: 卡片只发一次，不做重试。历史上的 3 次重试意味着一次失败会往聊天里多发
# 2 条（[2200] 实测是「消息已创建、正文没渲染」，重试等于重发同样的内容）。格式问题
# 改由 v2 → v1 → 纯文本 的降级链解决，每级各一次，见 try_auto_card。


async def try_auto_card(
    adapter: FeishuAdapter,
    formatted_text: str,
    metadata: Optional[dict[str, Any]] = None,
    chat_id: str = "",
    force: bool = False,  # [owner] agent:end forces card dispatch regardless of streaming
    footer: str = "",  # [owner] auto-card: optional footer rendered after hr divider
) -> Optional[SendResult]:
    """Attempt to send long text as an interactive card.

    chat_id: explicit chat_id from the send context (preferred). If empty,
    falls back to adapter._chat_id for backward compat with direct callers.
    Passing the explicit chat_id from FeishuAdapter.send() eliminates the
    legacy degradation where synthetic/DM paths could have stale or missing
    adapter internal state.

    force: when True (called from agent:end), skips the streaming-disabled
    check so the card always fires for the full final response. The
    FeishuAdapter.send() caller passes force=False to preserve existing
    behaviour (cards only when streaming is off).

    Returns SendResult on success, None if auto-card should be skipped
    (short text, streaming on, switch/threshold disabled, or feasibility risk).
    卡片只发一次：v2 被拒时降级为 v1 再发一次，两级都失败才返回 None，由调用方
    退回普通消息（不做重试 —— 每次重发都会在聊天里多出一条）。
    """
    # Tool-progress bubbles are editable; never convert them to cards.
    if metadata and metadata.get("__hermes_progress_bubble"):
        return None

    if not is_auto_card_enabled():
        return None

    threshold = get_auto_card_threshold()
    if threshold <= 0:
        return None
    if not force and not is_feishu_streaming_disabled():
        return None
    if not force and len(formatted_text) <= threshold:
        return None

    plan = _evaluate_card_feasibility(formatted_text, footer=footer)
    if not plan.can_use_card:
        logger.info(
            "[Feishu] auto-card skipped (%s); falling through to plain text",
            "; ".join(plan.risk_reasons),
        )
        return None

    split_enabled = get_auto_card_split_enabled()
    if plan.needs_split and split_enabled:
        budget = get_auto_card_split_max_chars()
        # [owner] IN-05: the footer + hr divider is appended to the FINAL chunk
        # after splitting, but _split_text_for_card sizes every chunk to
        # `budget` without knowing about it. Reserve the footer's size so a
        # near-budget final chunk + footer cannot exceed the card ceiling.
        # Footers are normally tiny, so the extra headroom is negligible.
        footer_reserve = (len(footer) + len("\n---\n")) if footer else 0
        body_chunks = _split_text_for_card(formatted_text, max(1, budget - footer_reserve))
    else:
        body_chunks = [formatted_text]

    n_chunks = len(body_chunks)
    # Low#10: all-whitespace input can survive feasibility (no risk tables /
    # code blocks) yet produce an empty chunk list once _split_text_for_card
    # filters blanks. Returning a fabricated success here would suppress the
    # plain-text fallback and show the user nothing. Bail to None instead.
    if not body_chunks:
        logger.info(
            "[Feishu] auto-card: splitter produced 0 chunks (text=%d); falling through to plain text",
            len(formatted_text),
        )
        return None
    if n_chunks > 1:
        logger.info(
            "[Feishu] auto-card: sending %d chunks (text=%d, est_json=%d bytes)",
            n_chunks,
            len(formatted_text),
            plan.estimated_json_bytes,
        )

    # [owner] Prefer explicit chat_id passed from send context (gateway has
    # the authoritative value for this turn). Only fall back to adapter
    # internal _chat_id for very old direct uses. This fixes the "chat_id
    # 推导退化" for synthetic DM / auto-card paths.
    chat_id = chat_id or getattr(adapter, "_chat_id", "") or ""
    last_card_result: Optional[SendResult] = None

    # [owner] High#2: hold a per-chat card-send lock across the WHOLE chunk
    # loop so a background-process watcher notification can't slip between
    # two card sends and reorder the message stream. The lock is distinct
    # from the inbound chat_lock (which is already held by the call path
    # into send()→try_auto_card), so re-acquiring it here would deadlock.
    # Fall back to a no-op context manager for adapters that predate this
    # helper (defensive — shouldn't happen on the current plugin adapter).
    send_lock = getattr(adapter, "_get_card_send_lock", None)
    if send_lock is None or n_chunks <= 1:
        import contextlib
        lock_ctx = contextlib.nullcontext()
    else:
        lock_ctx = send_lock(chat_id)

    async with lock_ctx:
        for idx, body in enumerate(body_chunks):
            if n_chunks > 1:
                card_text = f"{body}\n\n_({idx + 1}/{n_chunks})_"
            else:
                card_text = body
            # [owner] auto-card: footer + hr only on the last chunk
            card_footer = footer if idx == n_chunks - 1 else ""
            # [owner] notice card: 整条命中告警前缀的单块正文，改用带 header 的
            # 卡片。多块（正文超预算被拆分）不参与 —— 告警文案本身很短，拆分
            # 只发生在长回复路径上，那里不该冒出告警标题。
            notice_rule = match_notice_rule(card_text) if n_chunks == 1 else None
            if notice_rule is not None:
                cards = (
                    make_notice_card(card_text, notice_rule),
                    make_notice_card_v1(card_text, notice_rule),
                )
            else:
                cards = (
                    make_auto_card(card_text, footer=card_footer),
                    make_auto_card_v1(card_text, footer=card_footer),
                )

            # v2 → v1 → 纯文本，每级各一次。次数固定为 1 是刻意的：任何一次失败再重发
            # 都会在聊天里多出一条（飞书不给 2200 的 message_id，占位卡撤不掉）。
            card_result = await adapter.send_card(chat_id=chat_id, card=cards[0], metadata=metadata)
            if not card_result.success:
                logger.warning(
                    "[Feishu] auto-card chunk %d/%d v2 card rejected (%s); retrying once as v1 card",
                    idx + 1,
                    n_chunks,
                    card_result.error or "unknown",
                )
                card_result = await adapter.send_card(chat_id=chat_id, card=cards[1], metadata=metadata)
            if not card_result.success:
                logger.warning(
                    "[Feishu] auto-card chunk %d/%d failed on v1 too (%s); falling back to plain text",
                    idx + 1,
                    n_chunks,
                    card_result.error or "unknown",
                )
                return None
            last_card_result = card_result

    # All chunks sent successfully.
    if last_card_result is not None and last_card_result.success:
        return last_card_result
    return SendResult(success=True, message_id="")
