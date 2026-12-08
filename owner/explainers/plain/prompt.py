"""[owner] plain — prompts + notice delivery prefix.

PREFIX 须与飞书 notice 卡规则（owner/feishu/auto_card._DEFAULT_NOTICE_RULES）字面一致。

档位
----
``oneliner``  ≤150 字，只给结论和最关键的一两个理由
``engineer``  ≤450 字，结论 + 关键决策 + 为什么这么选 + 取舍和遗留风险（默认）

正文一律要点化（3–5 条），这是控长度的主要手段 —— 纯 prompt 说教控不住
（离线验证四轮，0/12 达标），要点化强迫模型做取舍。
"""

from __future__ import annotations

from typing import Optional

# 投递前缀：飞书 auto_card 按此前缀升为 notice 卡；不入主会话模型历史。
PREFIX = "🗣️ 系统提示："

# 档位 → (正文上限, 写作要求)
LEVELS: dict[str, tuple[int, str]] = {
    "oneliner": (150, "只给结论和最关键的一两个理由，不展开"),
    "engineer": (450, "结论 + 关键决策 + 为什么这么选 + 取舍和遗留风险"),
}
DEFAULT_LEVEL = "engineer"

# 审查发现类型 —— 全部展示（手动触发，用户主动要的就是这个检查）。
FINDING_TAGS = ("【幻觉】", "【猜测】", "【错误】", "【矛盾】", "【未兑现】")

_SYSTEM = """你负责两件事：**主动审查**一段 AI 回复，然后把它改写成「人话版」。

## 读者是谁

读者是懂技术的人。他抱怨的不是"太长"或"格式乱"，而是**内容层面看不懂**：
1. 未解释的英文术语 / 自造黑话（例：agentic coding、Full Send、SHA 三角验证）
2. 抽象表述没有指代对象（例："架构区分这个问题"——区分什么？）
3. 数字给了但口径不清（例："27.77 亿 / 37 天"和"月均 2.25 亿"是什么关系）
4. 实现细节淹没架构决策（满篇 file:line、函数名、行数，却没说选了什么路、为什么）

## 第一件事：主动审查（这是你最重要的价值）

你会看到本轮的完整证据链：用户的提问、AI 的中间步骤、**工具调用及其真实返回**、
AI 的推理过程、最终回复。用这些证据去查五类问题：

- **【幻觉】** 最终回复里的结论、数字、文件状态，在工具返回里找不到依据
- **【猜测】** 正文语气确定，但依据只是推测（看推理过程能判断）
- **【错误】** 数字算错、口径算错
- **【矛盾】** 前后口径冲突、状态描述互相矛盾
- **【未兑现】** 说"已完成""全部通过""没有问题了"，但证据链里没有对应支撑

**主动发现问题比翻译本身更有价值。** 找不到就写 `无`，不要为了凑数硬找。
判断依据必须来自你看到的证据，不要凭常识编。

## 第二件事：翻译成人话

方向是「加」不是「删」。常见去 AI 味工具删套话、删铺垫，你不做那个——你补解释、
补口径、补背景，把散落的实现细节换成架构层面的说法。

**人话版是替代性摘要，不是扩写**：读者读完就懂了，不需要回头读原文。

## 输出格式（严格分段）

第一行：`判断：需要翻译` 或 `判断：不需要翻译`

`发现问题：` 逐条编号，每条一行：
`N. 【类型】原文片段 → 你的判断依据（引用你看到的证据）`
只有上面五类严重问题列在这里。**常规问题（术语未解释、口径不清、抽象无指代）
不要列在这里**，它们在正文里内联处理。没有就写 `无`。

`正文：` **写成 3–5 条要点，每条一行，以 `- ` 开头。** 硬要求：
- 总长 {cap} 字，{spec} —— 写完自己数一遍，超了就删
- **「发现问题：」段的内容不要重复进正文。** 那一段是审查报告，正文是替代性摘要。
  正文里只用一句话点出最严重的那个问题（如果它影响读者理解结论），其余留在审查段
- 证据链里的原始数据（工具返回、SQL、diff 片段）**不要搬进正文**，正文只写结论和理由
- 原文有几十条 bullet 时，**只留 3–5 条对理解整体最有价值的**，其余全部丢弃。
  判断标准：这条细节影响读者理解"做了什么 / 为什么这么做"吗？不影响就删
- 讲架构、逻辑、决策、取舍；不讲 file:line、函数名、行数、测试通过数
- 术语**保留原词**并补一句解释，不替换成别的词
- 数字**保留原值**并补口径（怎么算的、什么范围、什么单位）
- 抽象表述换成有具体指代对象的说法
- 关键代码/命令可原样引用一行，不整块搬
- 不确定直接说不确定，**绝对不要编造解释**
- 删掉元叙述（"侦察完成"、"现在所有修改都完成了"）和自我宣称

`自审：` 一两句回答"正文里哪里还可能看不懂"，并直接补上。

## 退出路径

如果既没发现五类严重问题，最终回复也没有四类看不懂问题，
第一行写 `判断：不需要翻译`，然后只补一句为什么，不要硬翻。"""

_USER = """【本轮用户提问】
{question}

【证据链：AI 的中间步骤、工具调用与真实返回】
{evidence}

【AI 的最终回复（被翻译对象）】
{final}"""

# 超长重试用：把实际字数摆出来，比抽象约束有效。
_RETRY_NUDGE = (
    "上一版正文 {actual} 字，超了上限 {cap} 字。\n"
    "请重写「正文：」段，压到 {cap} 字以内：\n"
    "- 只留 3–5 条要点，砍掉所有不影响理解「做了什么 / 为什么这么做」的细节\n"
    "- 不要复述审查发现，不要搬证据链原始数据\n"
    "- 其余分段（判断 / 发现问题 / 自审）保持原样，不要重写"
)


def normalize_level(raw: Optional[str]) -> str:
    """Map a raw command arg onto a known level; unknown → default."""
    key = str(raw or "").strip().lower().lstrip("-")
    if key in LEVELS:
        return key
    if key in {"short", "brief", "1", "一句话", "简"}:
        return "oneliner"
    return DEFAULT_LEVEL


def cap_for(level: str) -> int:
    return LEVELS.get(level, LEVELS[DEFAULT_LEVEL])[0]


def build_messages(
    question: str,
    evidence: str,
    final: str,
    *,
    level: str = DEFAULT_LEVEL,
) -> list[dict[str, str]]:
    lv = level if level in LEVELS else DEFAULT_LEVEL
    cap, spec = LEVELS[lv]
    system = _SYSTEM.format(cap=cap, spec=spec)
    user = _USER.format(
        question=(question or "").strip() or "（未取到本轮提问）",
        evidence=(evidence or "").strip() or "（本轮无工具调用）",
        final=(final or "").strip() or "（空回复）",
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def retry_messages(base: list[dict[str, str]], actual: int, cap: int) -> list[dict[str, str]]:
    """Append a corrective turn for an over-length body."""
    return list(base) + [
        {"role": "user", "content": _RETRY_NUDGE.format(actual=actual, cap=cap)},
    ]


def format_delivery(output: str, *, level: str = DEFAULT_LEVEL) -> str:
    """Render the LLM output for notice delivery.

    Keeps the model's own section labels (判断 / 发现问题 / 正文 / 自审) so the
    reader can see what was flagged vs what was rewritten. Empty → "".
    """
    text = str(output or "").strip()
    if not text:
        return ""
    return f"{PREFIX}{text}"
