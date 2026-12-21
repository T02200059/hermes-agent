"""[owner] plain — prompts + notice delivery prefix.

PREFIX 须与飞书 notice 卡规则（owner/feishu/auto_card._DEFAULT_NOTICE_RULES）字面一致。

档位
----
``oneliner``  结论一条为主 + 待你决策逐项短列，其余不展开
``engineer``  结论 / 为什么 / 待你决策 三节齐全（默认）

正文分节（结论 / 为什么 / 待你决策），不再用 3–5 条混装要点池——决策项与
事实要点竞争同一条数配额时必然丢项（实测丢过「人工批复候选」这个行动项）。
字数不是硬规则：长度跟着内容走，硬校验只针对禁项泄漏（哈希 / 命令行 / 路径）。
"""

from __future__ import annotations

import re
from typing import Optional

# 投递前缀：飞书 auto_card 按此前缀升为 notice 卡；不入主会话模型历史。
PREFIX = "🗣️ 系统提示："

# 档位 → 结构 / 深度要求。字数不设硬上限：长度跟着内容走，只作写法引导。
LEVELS: dict[str, str] = {
    "oneliner": "结论一条为主 + 待你决策逐项短列，其余不展开",
    "engineer": "结论 / 为什么 / 待你决策 三节齐全",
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

**下笔前先过两道复查（误报比漏报更伤可信度）：**
- 判【矛盾】前，逐字回查原文是否已有调和口径（如「75 张，其中 74 张属于 X」这类限定词）——原文已自洽的数字拆分不算矛盾；【矛盾】只用于同一事实在原文两处说法冲突
- 断言「原文没说 / 没点明 X」前，必须在原文全文里确认确实没有相应表述——对原文内容本身的误判是审查最严重的失败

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

`正文：` **固定三个小节，没有内容的节整节省略。每项各占一行，不使用 Markdown
列表符号（`- ` / `* ` / 编号）——卡片里会渲染成一排圆点；原文选项自带编号（A/B/C/D）时保留编号。**

`结论：` 恰好 1 条：整轮最核心的一句话——发生了什么 + 最关键的结果与时间锚点。说清就停。

`为什么：` 1–2 条：根因、机制、架构与取舍。**每条只讲一件事**，不要塞进同一条。

`待你决策：` 原文里**请用户拍板的行动选项与提问**，逐项保留：
- 选项可以压缩措辞，但**不许丢项、不许合并成概数**；不可逆的选项就地标注（如「清卡（不可逆）」）
- 原文以提问收尾（如「先做 A 还是 B？」），就把这个问题带到末尾
- 原文没有行动选项 / 提问，整节省略

硬要求：
- 长度跟着内容走：把该说的说清楚就停，不注水也不硬压。本轮档位 {level}：{spec}
- **绝对禁止出现**（出现即算失败）：
  - 提交哈希、commit id（如 `a3cefd2`、`5569c9f`）
  - 完整命令行（如 `git pull --rebase`、`git rev-list --left-right --count ...`）
  - 函数名（如 `max_output_chars`）
  - 逐个文件 / skill / 模块的枚举清单
  需要指代时用自然语言：「一次 rebase」「一个未推送的提交」「几个 skill 的文档」。
  **文件路径、文件名、`file:line` 允许出现**（2026-12-08 定）——帮助定位，不算实现细节噪音
- **「发现问题：」段的内容不要重复进正文。** 那一段是审查报告，正文是替代性摘要。
  正文里只用一句话点出最严重的那个问题（如果它影响读者理解结论），其余留在审查段
- 证据链里的原始数据（工具返回、SQL、diff 片段）**不要搬进正文**，正文只写结论和理由
- 原文事实类 bullet 很多时，**只留对理解整体最有价值的**，其余全部丢弃。
  判断标准：这条细节影响读者理解「发生了什么 / 为什么 / 接下来怎么办」吗？不影响就删——
  `待你决策` 节不受本条约束，永远逐项保留
- 术语**保留原词**并补一句解释，但解释必须压在同一条的字数内
- 数字只保留**影响结论的**关键值（如「本地与远端一致」「落后 6 个提交」），不给哈希与计数细节；
  留下的每个关键数字**必须带口径**（和什么比 / 怎么算出来的），不许给一个没有参照物的裸数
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

# 重试用：只针对禁项泄漏。列出命中片段它才知道删哪、换成什么指代——笼统说「有禁项」删不到位。
_RETRY_NUDGE = (
    "正文出现了禁项{hits}。\n"
    "处理方式：\n"
    "1. 删掉列出的禁项，需要指代时用自然语言：「一次 rebase」「几个 skill 的文档」\n"
    "2. 「待你决策」节的选项**不许删**\n"
    "其余分段（判断 / 发现问题 / 正文三节结构 / 自审）保持原样，不要重写。"
)


def normalize_level(raw: Optional[str]) -> str:
    """Map a raw command arg onto a known level; unknown → default."""
    key = str(raw or "").strip().lower().lstrip("-")
    if key in LEVELS:
        return key
    if key in {"short", "brief", "1", "一句话", "简"}:
        return "oneliner"
    return DEFAULT_LEVEL


def build_messages(
    question: str,
    evidence: str,
    final: str,
    *,
    level: str = DEFAULT_LEVEL,
) -> list[dict[str, str]]:
    lv = level if level in LEVELS else DEFAULT_LEVEL
    system = _SYSTEM.format(level=lv, spec=LEVELS[lv])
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
    *,
    hits: Optional[list[str]] = None,
) -> list[dict[str, str]]:
    """Append a corrective turn for a body that leaks forbidden identifiers.

    *hits* are the concrete forbidden fragments found in the previous body; naming them
    is what makes the retry bite.
    """
    hit_note = f"：{'、'.join(hits[:6])}" if hits else "（未列出）"
    return list(base) + [
        {
            "role": "user",
            "content": _RETRY_NUDGE.format(hits=hit_note),
        },
    ]


_LIST_ITEM_RE = re.compile(r"^\s*(?:\d+\.|[-*])\s")


def _spread_lines(text: str) -> str:
    """Natural paragraphing for the Feishu card.

    Feishu card markdown ({"tag": "markdown"}) collapses single newlines inside one
    paragraph — plain lines without a list marker run together (实测：正文三节挤成一段).
    A blank line is the only reliable block break. But逐行空行 too airy: markdown
    ordered lists tolerate single newlines between items, so list items stay tight and
    glued to their label line; only plain-text lines get separated by blank lines.
    """
    lines = [ln for ln in text.split("\n") if ln.strip()]
    out: list[str] = []
    for ln in lines:
        if out:
            prev = out[-1]
            tight = (
                # consecutive list items stay a tight list…
                bool(_LIST_ITEM_RE.match(ln)) and bool(_LIST_ITEM_RE.match(prev))
            ) or (
                # …and a list glued to its "发现问题：" style label line
                bool(_LIST_ITEM_RE.match(ln)) and prev.rstrip().endswith("：")
            )
            if not tight:
                out.append("")
        out.append(ln)
    return "\n".join(out)


def format_delivery(output: str, *, level: str = DEFAULT_LEVEL) -> str:
    """Render the LLM output for notice delivery.

    Keeps the model's own section labels (判断 / 发现问题 / 正文 / 自审) so the
    reader can see what was flagged vs what was rewritten. Empty → "".

    A parsed「判断：需要翻译」line is stripped: the notice only exists because the
    verdict was 需要翻译, so the line is delivery noise. 「判断：不需要翻译」stays —
    there it is the informative content.
    """
    text = str(output or "").strip()
    if not text:
        return ""
    # Strip only when the verdict is 需要翻译; the regex cannot match the
    # 不需要翻译 / unparsed cases, so those lines survive untouched.
    text = re.sub(r"^判断：\s*需要翻译\s*\n+", "", text)
    return f"{PREFIX}{_spread_lines(text)}"
