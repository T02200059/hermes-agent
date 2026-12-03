# 语义对账 TODO（静态扫描覆盖不到的逐项核对）

> 背景：`owner/scripts/scan_gaps.py` 覆盖路径引用 / 死导入 / seam 在位 / profile overlay 四类
> **结构性**缺口（2026-12-03 落地，提交 `e8a29469bc`）。本清单登记的是**语义级**缺口——
> 文档怎么说 vs 代码怎么做，只能读两边逐条对账，没有静态判据。
> 做完一条改一条状态；发现新的语义缺口往对应分类里补。
> 命名与勾选纪律与 `owner改动清单-todo.md` 一致：不删条目、只改状态。

## A. 文档状态断言 vs 代码现实

- [ ] **A1** · `owner改动清单-todo.md` 全量条目状态核对（约 80 条 B/C/O 项）
  - 方法：逐条核对「验证状态 / 已落地 / 忽略 / 暂缓」标注与 v2 代码实态——声称的落点
    函数 / 配置键是否存在、语义是否匹配标注描述。已知风险形态：27bfc5c47a 修过的
    「602 行写 warn_only、688 行写 interrupt」自相矛盾型；「文档描述了计划但从未落地」型
    （首轮 scan_gaps 审计已抓到 4 处测试声称，同类问题可能存在于状态声称）。
  - 优先级：B 段（官方已修对照）风险最高——标注「官方已修」的若实未修，等于零防线。
  - 入口：`owner/docs/owner改动清单-todo.md`
- [ ] **A2** · owner/docs 能力卡状态声明逐张核对
  - 范围：c13-explainers.md、c14-output-stream-guard.md、checkpoint-mutation-predictor.md、
    memory-synthetic-recall-guard.md 等正文中「已落地 / 未做 / 需重启生效」类句子。
  - 入口：`owner/docs/*.md`
- [ ] **A3** · 各设计稿「当前状态」段落系统校准
  - 已校准：degenerate-stream-guard.md §4.7、output-guard.md §7（随 27bfc5c47a / e8a29469bc）。
  - 未校准：其余 `owner/docs/design/*/`（c05、c06、queue-steer、image-hub、platform-users、
    feishu-approval-base、ws-reconnect、recap-hybrid 等）头部状态行。
  - 入口：`owner/docs/design/*/README.md` 或主文档头部
- [ ] **A4** · `v2背景说明.md` 能力清单 vs 实际
  - 方法：逐条核对「[x] 已落地」条目的 tip hash 与落点仍成立。

## B. 文档声称的验证手段是否真实可用

- [ ] **B1** · 全仓文档中的 pytest / selfcheck 命令逐条实跑
  - 方法：提取 owner/docs 全部 `.venv/bin/pytest …` 与 `python -m owner.*.selfcheck`
    命令，实际执行一遍。路径存在性已由 scan_gaps A 类覆盖；**能否跑通、用例数与文档
    声称是否一致**需要对账（首轮已发现「14 项」恰好对上、「7 项 / 4 项」从未存在两种形态）。
  - 入口：`grep -rn "pytest\|selfcheck" owner/docs/`
- [ ] **B2** · todo.md 登记的 tip hash 与 git 实际提交匹配
  - 方法：提取 `tip [0-9a-f]{10}` 样 token，`git cat-file -t` 验存在、`git show --stat`
    比对改动范围与条目描述。半自动（可写成脚本，暂列对账）。
  - 入口：`owner/docs/owner改动清单-todo.md`

## C. 配置声明 vs overlay 实际

- [ ] **C1** · 文档中「overlay.yaml 已配 / 已开」的键逐项核对
  - 已知样例：c14 文档「`stream_reasoning_deltas` 已开」（27bfc5c47a 校准过）、
    auto_card_threshold: 57、feishu_card.split_*。风险形态：overlay hygiene 原则
    「与代码 DEFAULTS 相同的键已删」——文档描述的键可能已被删除（此时以 DEFAULTS 为准，
    文档未跟）。
  - 入口：`grep -rn "overlay.yaml" owner/docs/` × `owner/config/overlay.yaml`

## D. 运行时生效性

- [ ] **D1** · 「需软重启生效」功能与网关实际运行版本的差集
  - 方法：比对 gateway 进程启动时间与相关提交时间戳，列出「代码已合入但运行进程未加载」
    的功能集。已知已生效：P3 飞书退化告警卡（2026-12-03 软重启）。历史上 C13 notice
    persist 等多个功能标注过需软重启——是否都已过载入验证无记录。
  - 入口：`gateway list` 进程启动时间 × `git log --since` 提交清单
- [ ] **D2** · stream_guard 灰度命中误伤率人工抽样
  - 现状：灰度期唯一一次命中（2026-09-18，session `20260918_140934_2aca9347`，
    1,205 字符，warn_only）**未逐条人工核验**（记忆日志 2026-12-02 注明）。
    `action=interrupt` 已开闸，后续每条命中都应抽样核验。
  - 入口：`logs/gateway.error.log` grep "stream_guard trip"

## E. 决策遗留

- [ ] **E1** · 4 个 profile overlay 缺失最终处置（fallback / swagger-checker / testc05 / viking-curator）
  - 现状：用户拍板暂不处理（2026-12-02），scan_gaps allowlist 登记。这 4 个 profile
    当前未运行；一旦启用需先补 overlay 软链（删 allowlist 行即可恢复扫描提醒）。
- [ ] **E2** · stream_guard logger 旧名是否随迁移改名
  - 现状：运行日志 logger 名仍为 `hermes_plugins.owner_extensions.stream_guard`（代码已迁
    `owner/stream_guard`，logger 名未随迁）。无害但观测口径与代码位置不符；改名会断开
    2026-09-18 起的历史日志连续性，需权衡。
- [ ] **E3** · `owner/scripts/upstream_sync.py` 的 `owner.sync.*` 包从未存在
  - 现状：脚本 import 十个不存在模块，运行必炸；用户拍板「临时脚本先不管」。该脚本属
    「可忽略（现网 paused/不用）」——最终废或重建时决策。

---

*登记时间：2026-12-03 · 建立动机：2026-12-02 试运行 merge 暴露的语义级疏漏无静态判据，需逐项对账收口。*
