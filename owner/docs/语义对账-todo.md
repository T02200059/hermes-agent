# 语义对账 TODO（静态扫描覆盖不到的逐项核对）

> 背景：`owner/scripts/scan_gaps.py` 覆盖路径引用 / 死导入 / seam 在位 / profile overlay 四类
> **结构性**缺口（2026-12-03 落地，提交 `e8a29469bc`）。本清单登记的是**语义级**缺口——
> 文档怎么说 vs 代码怎么做，只能读两边逐条对账，没有静态判据。
> 做完一条改一条状态；发现新的语义缺口往对应分类里补。
> 命名与勾选纪律与 `owner改动清单-todo.md` 一致：不删条目、只改状态。

## A. 文档状态断言 vs 代码现实

- [x] **A1** · `owner改动清单-todo.md` 全量条目状态核对（约 80 条 B/C/O 项）
  - 方法：逐条核对「验证状态 / 已落地 / 忽略 / 暂缓」标注与 v2 代码实态——声称的落点
    函数 / 配置键是否存在、语义是否匹配标注描述。已知风险形态：27bfc5c47a 修过的
    「602 行写 warn_only、688 行写 interrupt」自相矛盾型；「文档描述了计划但从未落地」型
    （首轮 scan_gaps 审计已抓到 4 处测试声称，同类问题可能存在于状态声称）。
  - 优先级：B 段（官方已修对照）风险最高——标注「官方已修」的若实未修，等于零防线。
  - 入口：`owner/docs/owner改动清单-todo.md`
  - **进度（2026-12-03）**：B 段 38 条全核 + O3–O8 + 基建表 §1–§5 + C 段抽验
    （C01/C04/C09/C11-bot-menu/C13/C19/C28/C06）。**结论：23 条「官方已修」与 O 段
    落点全部在位、语义吻合**（B10 递归 docstring、B20 `should_bypass_active_session`、
    B31 常数 0.3/2 与文档公式数学等价均实证）。发现三组**滞后型过时**（实况比声明更进化，
    系 2026-10-23 干净树对照后 C04/C05/C06 落地所致，状态未回写）：
    ① B08 子声明「v2 无 user_name sanitize 块」过时——`owner/feishu/inbound_context.py`
    已存在且 `_sanitize_user_name`（CR-03）在位，B08 实已可升「已修」；
    ② B33–B36「v2 无 identity 模块」过时——C06 已落地 `owner/gateway/identity_routing.py`
    + api_server gate：LDAP 异常→503 fail-closed（B34/B35 方向）、middleware 先于 handler
    （B36 门前移方向）已带；
    ③ B37「v2 无 `_owner_import` 符号」过时——`gateway/platforms/api_server.py:769`
    已随 C05 带回，且新实现**把 ImportError 缓存为 None**（瞬时 import 失败固化到进程
    重启），是 B37 原命题（不缓存瞬时 ImportError）的反向新形态，需单独登记风险。
    另：B21 行号漂移（main.py 3477→3255）、B25 行号漂移（prompt_builder 1405→1390），
    无实质影响。**C 段全量核对完成（2026-12-03，补齐抽验外约 30 条）**：C02/C03/C05/
    C08/C10–C10d/C11 底座·clarify/C12 六子点/C14/C15/C16/C17/C23/C25/C26·picker/C27/
    C29–C39 落点全部在位——13 个 tip hash git 验存在且日期/主题匹配，C29–C35 关键符号
    逐一实证（ws guard DEFAULTS、prefer-native、`_sheet_cell_text`、ssh 剥离链、queue
    鉴权 fail-closed 等），C39 退役彻底（loader 符号零残留）。发现四组**滞后型漂移**
    （功能在位、文档未跟）：① C10「lifecycle 三键保持 ♻」过时——
    `6f3e2b726b` 已改 🔄；② C15「配置 overlay → openviking.{advisory,dedup}」过时——
    键已按 hygiene 原则删（DEFAULTS 等值，行为不变）；③ C25 `SendResult.rotate` 符号
    不存在（实为 `classify_edit_failure` + run_turn_progress rotate 分支），
    `hygiene_compression_notice.py` 实在 `owner/gateway/` 非 owner/feishu/；④ C02
    「messages 四列 token」是 hermes_state 时代形状——官方 persistence 重构后
    （`39e3609bff` 重落）messages 行仅 `owner_provider_name`，用量在官方
    `session_model_usage` 聚合表 + owner 归因列。
  - **①–④ 处置（2026-12-03，用户拍板「文档记错改文档、代码缺改代码」）**：均属文档
    滞后 → 已原地修正——改动清单 C02（含速记表）/C10（两行：♻→🔄、❕→💡 及残留
    登记）/C15/C25 条目；`v2背景说明.md`（「本地未 push」×3、「C11 余下待做」、
    「四列 token」、C13 补 recap kind）；`owner/attribution.py` docstring
    （`hermes_state_*` → `persistence/sqlite`）；stream-guard 设计稿计数 14→15。
  - **⑤ 处置时新增发现 → 已处置（2026-12-03 用户拍板 3 键全扫）**：C10 图标规约
    「故障/告警类 ⚠️→柔和符号」残留——`2d1fa0edc3d` 官方键回填（2333 键）带进 3 个
    `⚠️` 键（`paused_left` / `launch_credentials_unavailable` / `click_failed`），
    tui.yaml 无实际残留（匹配到的是 `[owner] 图标偏好` 注释标记）。已全 17 个
    locale yaml 统一 `⚠️`→`💡` 并加 `[owner] 图标偏好` 标记（51 行）；YAML 解析与
    i18n 一致性测试 58 passed 验证无恙。A1 勾选。**
- [x] **A2** · owner/docs 能力卡状态声明逐张核对
  - 范围：c13-explainers.md、c14-output-stream-guard.md、checkpoint-mutation-predictor.md、
    memory-synthetic-recall-guard.md 等正文中「已落地 / 未做 / 需重启生效」类句子。
  - 入口：`owner/docs/*.md`
  - **结论（2026-12-03）**：四张指定卡全部吻合，无缺口。c13 输出帽 400/400/450/260 逐一
    对上、recap kind 与 `persist_notice` 在位；c14 DEFAULTS `action=interrupt` + overlay
    hygiene 无覆盖 + `stream_reasoning_deltas: true`（运行时 `~/.hermes/config.yaml:622`）
    + 胶水落点（`_request_stream_stop` / `apply_llm_output_transform` /
    `_llm_output_transform_text`）全在、S3 复用官方 `is_repetition_dominated` 属实；
    c17 DEFAULTS 3000ms / overlay 真覆盖 20000ms；c15 patch + 5 个合成消息前缀常量齐。
    「等」字范围中 c10/c11 系列、c26-model-picker、c27-resume-card 未逐张扫，
    发现问题再补。
- [x] **A3** · 各设计稿「当前状态」段落系统校准
  - 已校准：degenerate-stream-guard.md §4.7、output-guard.md §7（随 27bfc5c47a / e8a29469bc）。
  - 未校准：其余 `owner/docs/design/*/`（c05、c06、queue-steer、image-hub、platform-users、
    feishu-approval-base、ws-reconnect、recap-hybrid 等）头部状态行。
  - 入口：`owner/docs/design/*/README.md` 或主文档头部
  - **核对完成（2026-12-03），校准完成（2026-12-03）**：13 个 design 目录头部状态行已全过一遍
    （output-guard / stream-guard 先前已校准）。吻合项：image-hub「`~/.hermes/patch.yaml`
    软链已撤」属实、explainer-notice-persist `NOTICE_KINDS={recap,progress,english}`
    与「approval 未做」一致、recap-hybrid `hybrid.py` 在位、approval-reason-i18n
    `reason_label` 键在 zh/en locales、approval-base `gate_allow_permanent` 在位。
    唯一发现的缺口已处置——c05 README / 改动清单 C01/C09 多处声称
    「`patch_feishu_profile.yaml` 已退役删除，不再回落」与实态不符（文件+软链+loader
    回落链均存活，被 profile_routing / ldap_auth / skill_manage_gate 三处调用）。
    **用户拍板真退役（2026-12-03）**：摘除三处 loader 回落分支、删
    `load_patch_feishu_profile_config()` 与 cache、trash 删文件与 `~/.hermes` 软链、
    同步 6 个测试文件与文档表述；文档「退役删除」声明自此成立。
- [x] **A4** · `v2背景说明.md` 能力清单 vs 实际
  - 方法：逐条核对「[x] 已落地」条目的 tip hash 与落点仍成立。
  - **结论（2026-12-03）**：待续写节 10 个「已落地」勾选 + 基线表 7 个 hash 全部实证
    （官方基线 `3ba2b0787e`、commit 摘录 `581a96bc09` 等 4 条、源仓 `299e23205b66`
    均存在；`apply_owner_overlay` / `inject_attribution_into_message` /
    `register_kind` 等落点齐）。发现四处滞后型过时（实况进化、文档未跟）：① C02/C03/
    C08「本地未 push」——`v2`/`origin`/`gitlab` 三 ref 已同 tip；② 基建索引「C11 余下
    待做」——bot-menu/clarify/diff 外的 C11 子项均已落地；③「messages 四列 token
    明细」——同 A1 ④，persistence 重构后为 usage 聚合表 + 归因列；④ C13 列举
    progress/approval/english 缺 recap kind。「废弃 `token_cost_estimate.py`」语义
    成立（仅存于未入库源拷贝 `owner/scripts/`，无运行时引用）。

## B. 文档声称的验证手段是否真实可用

- [x] **B1** · 全仓文档中的 pytest / selfcheck 命令逐条实跑
  - 方法：提取 owner/docs 全部 `.venv/bin/pytest …` 与 `python -m owner.*.selfcheck`
    命令，实际执行一遍。路径存在性已由 scan_gaps A 类覆盖；**能否跑通、用例数与文档
    声称是否一致**需要对账（首轮已发现「14 项」恰好对上、「7 项 / 4 项」从未存在两种形态）。
  - 入口：`grep -rn "pytest\|selfcheck" owner/docs/`
  - **结论（2026-12-03）**：14 条命令全部实跑零失败——output/stream guard 两个
    selfcheck 模块与 `python owner/stream_guard/selfcheck.py` 均「全部通过 ✓」；12 批
    测试套件合计 300+ 用例全绿。计数声称两处精确吻合（C33 套件 105 passed、C35 套件
    23 passed）；一处漂移：c14 **设计稿**声称「14 项」，实跑 **15 passed**（后续补测
    未跟文档计数；已修正计数 14→15）。c06 E2E 负向通过、正向 1 skip（`HERMES_LDAP_E2E_PASSWORD` 未设，
    属设计内凭据门控）；「uv run pytest」按同解释器 `.venv/bin/python -m pytest` 等价
    代跑。B1 勾选。
- [x] **B2** · todo.md 登记的 tip hash 与 git 实际提交匹配
  - 方法：提取 `tip [0-9a-f]{10}` 样 token，`git cat-file -t` 验存在、`git show --stat`
    比对改动范围与条目描述。半自动（可写成脚本，暂列对账）。
  - 入口：`owner/docs/owner改动清单-todo.md`
  - **结论（2026-12-03）**：提取全部 10-hex token 去重得 **46 个**，`git cat-file -t`
    全部为 commit（无 blob/树误匹配，日期 2026-10-22 ~ 11-27 与登记语境一致）。
    范围抽验 4 个（`df7c06b8bf` C35 鉴权 → queue_card.py +107；`472f69e731` C26
    跳写回鲜 → hermes_cli/models.py；`b757e421b2` C17 cd 前缀 → predictor；
    `26d3f202cc` C27 冻卡 → resume_card.py +201）改动文件与条目描述全部吻合。
    C36 审查批内联 hash（10 个）逐一对号。B2 勾选。

## C. 配置声明 vs overlay 实际

- [x] **C1** · 文档中「overlay.yaml 已配 / 已开」的键逐项核对
  - 已知样例：c14 文档「`stream_reasoning_deltas` 已开」（27bfc5c47a 校准过）、
    auto_card_threshold: 57、feishu_card.split_*。风险形态：overlay hygiene 原则
    「与代码 DEFAULTS 相同的键已删」——文档描述的键可能已被删除（此时以 DEFAULTS 为准，
    文档未跟）。
  - 入口：`grep -rn "overlay.yaml" owner/docs/` × `owner/config/overlay.yaml`
  - **结论（2026-12-03）**：吻合项实证——`auto_card_threshold: 57` +
    `auto_card_enabled: true` 在 overlay；运行时软链 `~/.hermes/overlay.yaml` → 仓内
    overlay 完好；`plugins.stream_reasoning_deltas: true` 运行时在位
    （`~/.hermes/config.yaml:622`）；c13 旧键 `idle_seconds: 180` 活、`ldap.enabled:
    false` 仓内默认关、image_gen presets 齐。预判的风险形态**证实 5 处**（均为文档滞后，
    已原地修正改动清单）：① C14「overlay → stream_guard.*/output_guard.enabled」；
    ② C12-queue-card「overlay feishu.queue_card.enabled」；③ C17「overlay →
    checkpoints.*（四键）」——实际仅剩 `predict_llm_timeout_ms: 20000`；④ C13
    「explainers 各 kind max_output_chars 已补同值 H03 #3」；⑤ C11「feishu_card.*
    （threshold/split/notice_titles）」。另基建 §4.1 头注改「schema 规范」口径
    （原「现网活键」会误导——现网 overlay 只留真覆盖）。C1 勾选。

## D. 运行时生效性

- [x] **D1** · 「需软重启生效」功能与网关实际运行版本的差集
  - 方法：比对 gateway 进程启动时间与相关提交时间戳，列出「代码已合入但运行进程未加载」
    的功能集。已知已生效：P3 飞书退化告警卡（2026-12-03 软重启）。历史上 C13 notice
    persist 等多个功能标注过需软重启——是否都已过载入验证无记录。
  - 入口：`gateway list` 进程启动时间 × `git log --since` 提交清单
  - **结论（2026-12-03）**：本机 gateway（PID 5103，2026-12-03 14:53 启动，
    `--external-supervisor`）已加载该时点前全部「需软重启」功能——历史标注项
    （C13 notice persist / C12-queue-card patch 时机 / C29 WS guard / C32 prefer-native /
    C33 doc-ocr / C34 ssh 豁免 / C10c·d / 思考标签 overlay）与当日 P3 卡
    （`18d6619e9f` 10:53）均实证入载。**差集（已合入、未过载）**：① `bcf911af95`
    locale 三键 ⚠️→💡（16:43）——locale catalog 进程内缓存，**需软重启生效**；
    ② `a881f7b8c0` C39 loader 单源化（16:43）——overlay 主配置齐全，重启前后行为
    零变化，无需急重启；③ `bb8f922fbc` 纯文档无运行时影响。远端 C31（node010 Docker
    profile 网关软重启）超出本机进程核对范围，另按运维节奏处理。D1 勾选。
- [x] **D2** · stream_guard 灰度命中误伤率人工抽样
  - 现状（核验前）：灰度期唯一一次命中（2026-09-18，session `20260918_140934_2aca9347`，
    1,205 字符，warn_only）**未逐条人工核验**（记忆日志 2026-12-02 注明）。
  - 入口：`logs/gateway.error.log` grep "stream_guard trip"
  - **核验结论（2026-12-03）**：全量日志（`gateway.error.log` 239M + 全部轮转/旁路日志）
    `stream_guard trip` 仅此 1 条。取该 turn 归档会话（openviking
    `user/yangtb/sessions/20260918_140934_2aca9347/history/archive_001`）逐条核对：
    该命中系**护栏自验命中**——本轮任务即「构建最小复读 case 在飞书实测护栏」，助手在
    回复代码块内故意注入 30 行复读文本（`END OF THINKING. WRITING RESPONSE. (stop)
    ฅ^•ﻌ•^ฅ`，48 字符/行），窗口 1,205 字符恰为累计越过 `min_stream_chars=1200` 即评，
    S1=22.4/KB、S2=×14.9 与注入内容精确对应，trip 后 0.8s 飞书告警卡片按设计发出。
    **判定：设计内真阳性，不计误伤。灰度期有机（非自注入）命中 0 次、误伤 0 次。**
    设计稿 §6「在线」段已同步核验结论。后续 `action=interrupt` 下的每条命中仍应
    逐条核验（原纪律不变，可沿用本条的同款取数路径：trip 行 → openviking 归档会话）。

## E. 决策遗留

- [x] **E1** · 4 个 profile overlay 缺失最终处置（fallback / swagger-checker / testc05 / viking-curator）
  - 原现状：用户拍板暂不处理（2026-12-02），scan_gaps allowlist 登记。
  - **复核（2026-12-03）**：实态与登记一致——4 个 profile 目录均仍无 `overlay.yaml`，
    `gateway list` 仅 default 在运行、4 者均 not running；allowlist 4 行在位。
  - **处置（2026-12-03 用户拍板「profile overlay 补充一下」）**：4 个 profile 均已建
    `overlay.yaml` 软链 → `~/.hermes/overlay.yaml`（与 hermesxiyun 同款）；逐 profile
    验证 `load_owner_config()` 由空恢复 6 章节（checkpoints/explainers/feishu/feishu_card/
    image_gen/ldap）；allowlist 4 行摘除（留注释存迹），scan_gaps 复跑 profile 类发现
    清零。E1 关闭，allowlist 恢复「仅登记确需豁免项」的常态。
- [x] **E2** · stream_guard logger 旧名是否随迁移改名
  - 原记载：运行日志 logger 名仍为 `hermes_plugins.owner_extensions.stream_guard`
    （代码已迁 `owner/stream_guard`，logger 名未随迁），改名会断历史日志连续性，需权衡。
  - **核验结论（2026-12-03）：取舍前提已失效，无需决策，自然消解。**
    ① 代码侧无任何硬编码旧 logger 名——`owner/stream_guard/__init__.py:70` 用
    `logging.getLogger(__name__)`，模块路径迁移时 logger 名已随之切换（今后输出为
    `owner.stream_guard`），不存在「要不要改名」的待决动作；
    ② 全量 `gateway.error.log`（239M）中旧名仅出现 **1 次**（即 2026-09-18 那条 trip，
    迁移前 emits），迁移后新旧名日志无混写问题；
    ③ 历史连续性：旧名行原样保留、新名行自然用新名，grep 双名即可覆盖全史，无断链。
    E2 关闭。
- [x] **E3** · `owner/scripts/upstream_sync.py` 的 `owner.sync.*` 包从未存在
  - 原现状：脚本 import 十个不存在模块，运行必炸；用户拍板「临时脚本先不管」。
  - **核验修正（2026-12-03）**：「包从未存在」的原记载**不准确**——`owner/sync/` 包
    （10 模块 2007 行，`f05e2dd7ef` 初版、`4ce0142c2c` 末版含 kanban_ticket）在 owner
    分支真实存在且实跑过数月；v2 工作区的 `upstream_sync.py`/`upstream_sync_cron.sh`
    是**未跟踪的遗留拷贝**（v2 从未 track），包体未随迁才是炸因。
  - **处置（2026-12-03 用户拍板「修一下，改写到现存模块」）**：按「复用现成代码」路线
    整体移植 owner 分支末版资产，零新造轮子——
    ① `owner/sync/` 12 模块（`git checkout 4ce0142c2c --`，自包含仅依赖 stdlib+yaml）；
    ② `owner/docs/hermes-upstream-sync-prd.md`（架构文档，包内 3.1/3.2/8.1 节引用源）
       + `owner/docs/upstream-sync-kanban.md`，PRD 头部加 v2 适配说明；
    ③ 新写 v2 适配配置 `owner/config/upstream_sync.yaml`（owner_branch→v2；D6 改用
       v2 原生 `scan_gaps.py`——老 `merge_health_check.py`+`inventory.yaml` 与老目录
       结构耦合不移植）；
    ④ 新写 v2 原生数据 `owner/validation/anchors.yaml`（7 锚点实存核验）+
       `fix_fingerprints.yaml`（空库起步，schema 注释保留）；
    ⑤ 代码适配 3 处：`kanban_ticket.py` 卡片文案（branch→v2、D6→scan_gaps）、
       `health.py`/`models.py` docstring 对齐、`gitops.is_workdir_clean` 改
       `--porcelain -uno`（本工作区常驻数十个未跟踪运维脚本，计入将永远 SKIPPED；
       真路径冲突由 merge 阶段 GitError 硬失败兜底）；
    ⑥ scan_gaps 3 处既有悬空引用（二次开发规范.md 举例 ×2、改动清单 C39 退役记录）
       登记 allowlist，D6 闸门自此可用。
  - **验证**：原命题 10 个 import 全通；提交后**全流水线 dry-run 实跑**——fetch
    upstream → 检出 **4,236 个上游新 commit** → D0 红线正确触发（>100 上限）
    → MANUAL_REVIEW + 报告落盘（`owner/logs/upstream-sync/2026-12-04-manual-review.md`），
    退出码 1 符合映射。移植中还修了 2 处兼容问题：移植代码 ruff 历史债 14 处清零；
    `git show --no-patch --name-only` 在 git ≥ 2.36 被禁（`a60592ac92` 修复）。
    当前状态：pending review 挂起（4,236 commit 属真实的人工决策项，非误报），
    `--resolve` 后恢复常规运行。**cron 未装**（upstream_sync_cron.sh 仅在仓库内，
    crontab 未登记），是否启用自动追赶由运维另行决策。E3 关闭。

---

*登记时间：2026-12-03 · 建立动机：2026-12-02 试运行 merge 暴露的语义级疏漏无静态判据，需逐项对账收口。*
*2026-12-03 完成：A2 ✅ · A3 ✅ · A1 ✅（漂移已修正，⑤ locale 残留 3 键全扫清零）· A4 ✅ · B1 ✅ · B2 ✅（46 token 全存在、抽验范围吻合）· C1 ✅（5 处 hygiene 删键滞后已修正）· D1 ✅（差集：locale 三键待软重启；C39 行为零变化）。*
*2026-12-03（第二批）：D2 ✅（唯一命中核验为护栏自验真阳性，灰度期有机命中/误伤均 0）· E2 ✅（取舍前提失效自然消解，无需决策）· E1 ✅（用户拍板补链：4 profile overlay 软链建齐 + allowlist 摘除 + scan_gaps 复跑清零）。*
*2026-12-04：E3 ✅（原记载「包从未存在」修正——包在 owner 分支实存；用户拍板按「改写到现存模块」整体移植 owner 末版资产到 v2 并做 4 处适配，原命题 10 import 全通、--dry-run 实跑验证。清单 12 条全部关闭。）*
