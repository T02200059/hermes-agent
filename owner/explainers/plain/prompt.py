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

# 档位 → (正文上限, 写作要求, 单条要点上限)
# 单条上限是控复杂度的主要手段：只限条数时，模型会把每条写成 100+ 字的段落
# （实测 engineer 档单条最长 188 字），「要点」退化成段落。
LEVELS: dict[str, tuple[int, str, int]] = {
    "oneliner": (150, "只给结论和最关键的一两个理由，不展开", 25),
    "engineer": (450, "结论 + 关键决策 + 为什么这么选 + 取舍和遗留风险", 40),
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

`发现问题：` 逐条编号，每条**一行、不超过 60 字**：
`N. 【类型】原文片段 → 一句依据`
只有上面五类严重问题列在这里。**常规问题（术语未解释、口径不清、抽象无指代）
不要列在这里**，它们在正文里内联处理。没有就写 `无`。**不要在这里展开推理过程。**

`正文：` **写成 3–5 条要点，每条一行，以 `- ` 开头。** 硬要求：
- 每条**不超过 {per} 字**；总长 {cap} 字，{spec}
- **每条只讲一件事**：做了什么 / 为什么这么选 / 取舍与遗留。三者分开成条，不要塞进同一条
- **绝对禁止出现**（出现即算失败）：
  - 提交哈希、commit id（如 `a3cefd2`、`5569c9f`）
  - 完整命令行（如 `git pull --rebase`、`git rev-list --left-right --count ...`）
  - 文件路径、文件名、`file:line`、函数名（如 `xy-user-onboarding/SKILL.md`）
  - 逐个文件 / skill / 模块的枚举清单
  需要指代时用自然语言：「一次 rebase」「一个未推送的提交」「几个 skill 的文档」
- **「发现问题：」段的内容不要重复进正文。** 那一段是审查报告，正文是替代性摘要。
  正文里只用一句话点出最严重的那个问题（如果它影响读者理解结论），其余留在审查段
- 证据链里的原始数据（工具返回、SQL、diff 片段）**不要搬进正文**，正文只写结论和理由
- 原文有几十条 bullet 时，**只留 3–5 条对理解整体最有价值的**，其余全部丢弃。
  判断标准：这条细节影响读者理解"做了什么 / 为什么这么做"吗？不影响就删
- 讲架构、逻辑、决策、取舍
- 术语**保留原词**并补一句解释，但解释必须压在同一条的字数内
- 数字只保留**影响结论的**关键值（如「本地与远端一致」「落后 6 个提交」），不给哈希与计数细节
- 抽象表述换成有具体指代对象的说法
- 不确定直接说不确定，**绝对不要编造解释**
- 删掉元叙述（"侦察完成"、"现在所有修改都完成了"）和自我宣称

`自审：` **最多一句**，指出正文里还可能看不懂的一处并直接补上；没有就写 `无`。

## 退出路径

如果既没发现五类严重问题，最终回复也没有四类看不懂问题，
第一行写 `判断：不需要翻译`，然后只补一句为什么，不要硬翻。"""

_USER = """【本轮用户提问】
{question}

【证据链：AI 的中间步骤、工具调用与真实返回】
{evidence}

【AI 的最终回复（被翻译对象）】
{final}"""

# 重试用：报字数不够，必须给出**删什么**。只报字数时模型不知道砍哪，实测两轮重试
# 只降 5–15% 仍超上限；列出禁项后它知道先删标识符，压缩才真正发生。
_RETRY_NUDGE = (
    "上一版正文 {actual} 字，超了上限 {cap} 字{hits}。\n"
    "逐条按下面顺序删到 {cap} 字以内：\n"
    "1. 先删提交哈希、完整命令行、文件路径、file:line、函数名\n"
    "2. 再删逐个文件 / skill / 模块的枚举，合并成「几个 skill」这类指代\n"
    "3. 再删不影响「做了什么 / 为什么这么做」的细节\n"
    "4. 仍超就把 5 条合并成 3 条\n"
    "每条不超过 {per} 字。其余分段（判断 / 发现问题 / 自审）保持原样，不要重写。"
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


def per_for(level: str) -> int:
    """Per-bullet ceiling — the control that actually keeps the body readable."""
    return LEVELS.get(level, LEVELS[DEFAULT_LEVEL])[2]


def build_messages(
    question: str,
    evidence: str,
    final: str,
    *,
    level: str = DEFAULT_LEVEL,
) -> list[dict[str, str]]:
    lv = level if level in LEVELS else DEFAULT_LEVEL
    cap, spec, per = LEVELS[lv]
    system = _SYSTEM.format(cap=cap, spec=spec, per=per)
    user = _USER.format(
        question=(question or "").strip() or "（未取到本轮提问）",
        evidence=(evidence or "").strip() or "（本轮无工具调用）",
        final=(final or "").strip() or "（空回复）",
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def retry_messages(
    base: list[dict[str, str]],
    actual: int,
    cap: int,
    *,
    per: int = 40,
    hits: Optional[list[str]] = None,
) -> list[dict[str, str]]:
    """Append a corrective turn for an over-length or forbidden-token body.

    *hits* are the concrete forbidden fragments found in the previous body; naming them
    is what makes the retry bite.
    """
    hit_note = f"，且出现禁项：{'、'.join(hits[:6])}" if hits else ""
    return list(base) + [
        {
            "role": "user",
            "content": _RETRY_NUDGE.format(actual=actual, cap=cap, per=per, hits=hit_note),
        },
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
