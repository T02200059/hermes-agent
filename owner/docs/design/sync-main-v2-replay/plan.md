# 基于新 main 开集成支、按层重放 v2 改动 —— 执行计划

> 制定日期：2026-12-21（UTC+8）· 修订：2026-12-22（Phase 3 全部 9 组完成）· 状态：**进行中 —— Phase 0 / 1 / 2 / 3 全部完成，下一步进入 Phase 4（33 个 locale 按键合并 + §4.1 留痕）**
> 仓库：本机 `~/.hermes/hermes-agent`（`/Users/yangtb/.hermes/hermes-agent`）；remote：`upstream` = NousResearch/hermes-agent，`origin` = GitHub T02200059/hermes-agent，`gitlab` = 内网 gitlab.westhpc.net
> 本文面向**没有任何前序对话上下文**的新会话：先读 §0.1（当前进度/断点/下一步），再按需读 §1 → §9。
> **最新进度在集成支 worktree `~/worktrees/hermes-integrate-v2` 的本文件里；主工作区 `~/.hermes/hermes-agent`（v2）上的同一文件停在冻结 tag `be7d36d4d4`（Phase 0 前），不要以它为准。**

## 0. 给接手者的 60 秒摘要

- **目标**：把 v2 的二开改动搬到官方新 `main` 之上，得到「新 main + 全部仍需保留的 v2 定制」。
- **已拍板路线（2026-12-21 用户同意）**：从新 `main` 开集成支 `integrate/v2-on-main`，**按层重放** v2 改动；**不**逐条 cherry-pick，**不**直接 `git merge main` 进 v2 解冲突。原因见 §2。
- **绕不开的重做**：飞书 / QQ 按清单 **D1 = A1**（2026-12-11 拍板）迁到官方插件 + `OwnerCardsMixin` + patch 层；D3 三个 shim 文件的定制迁到上游新位置。
- **编号约定**：正文 `D1` / `D2` / `D3` 沿用 12-09 清单的工作项编号（D1 = 飞书/QQ 插件化、D2 = 旧模块名迁移、D3 = 三个 shim 定制）；**待用户拍板的决策统一记 `DP0`–`DP5`**（§9），不与工作项编号混用。
- **铁律**：不改现网 node010、不部署、不 push（除非用户明确要求）、不跳过 lefthook / Check 8、不 `git add` 未跟踪的 `owner/scripts/*` 等文件、不碰 `~/.hermes/hermes-agent-owner`。
- **合并期测试纪律（用户 2026-12-21 明确）**：**全部合并完成之前，只允许跑小范围测试**（单文件 / 单目录 / 单个用例），不跑全量套件；**且不要依赖测试结论本身** —— 测试可能因环境、依赖、fixture 或基线污染而异常（假红 / 假绿），判定一律以**读代码逻辑**为准（签名、调用顺序、分支条件、数据流向、落点是否真被执行）；测试只作辅助信号。全量验证放到 Phase 5（合并全部完成之后）。细则见 §3 第 9 条。
- **开工前**先看 §9 决策点（DP），至少确认用户同意 Phase 0 的打 tag / 开分支动作。

## 0.1 当前进度与断点（新会话先看这里 · 截至 2026-12-21）

**操作位置（全部合并在 worktree 做，不动运行中的 v2）**
- 集成 worktree：`~/worktrees/hermes-integrate-v2`，分支 `integrate/v2-on-main`；功能交付点 `6926c4b3bd`（A1-5），其后为进度记录 docs 提交（`ab2bd41ffc` 起，HEAD 以 `git rev-parse HEAD` / `git log c3af30393f..HEAD` 为准）。
- 冻结 tag：`v2-pre-main-replay-20261221` → `be7d36d4d4`（v2 本地 HEAD；`origin/v2`/`gitlab/v2` 仍为 `c401cef87d`，均未 push，本地 v2 领先远端 2 个提交）。
- 主工作区 `~/.hermes/hermes-agent` 仍在 v2、未被改动。
- 已落地决策：**DP0 已同意**；**DP1 已定**（维持关闭插件自带 `channel_prompts`，落点 = `OwnerCardsMixin._resolve_channel_prompt` 恒返回 `None`）；**DP2 已定**（接受 main 不展开 `~` 语义，不侵入 `terminal_backends/terminal_scope.py`，仅保留 `gateway/runtime_footer.py` 侧 `expanduser`）；**DP5 已定**（丢弃 B40 / 飞书 99992402 / clarify 会话级包装 / O4，退役 B11；保留 O3 / O5 互补 / C02 OAuth 静态过期互补）；**Phase 2 遗留语义已定**（Choice Picker 并行保留；Clarify 采用方案 B：单选走 owner 三态表单卡 + 补齐 `clarify_refusal` / 非阻塞 SDK patch，`multi_select` 回落插件）；**DP3 / DP4 未决**（Phase 5 收口时拍板）。

**已完成（按提交序）**
| 阶段 | 提交 | 内容 |
|---|---|---|
| Phase 0 | tag `v2-pre-main-replay-20261221` | 冻结 v2；建集成支与 worktree；`uv sync`；合并模拟复核 75 冲突路径与 §2 吻合；固化套件清单与基线 |
| Phase 1 | `2e513a4703` | 从冻结 tag 拷入 `owner/` + `tests/owner/`（277 文件，含本计划）；D2 旧模块名迁移（18 文件）；main `move shims` 拦下的 4 处 COMPAT_ONLY 导入迁移（`hermes_state`→`open_persistence_reader` 等、`model_tools._run_async`→`tools.context.run_async`）；ruff 归一化（83 自动 + 7 手工）；加 plan §3 护栏补丁 |
| Phase 2 / Gate 2.0 + A1-0 | `eb55d8a616` | 隔离 home 装锁定版 feishu/qqbot 插件；挂法 PoC 通过（机制 A：动态子类 + 替换 registry `adapter_factory`；机制 B：同 class setattr）；登记 DP1 落点 |
| Phase 2 / A1-2 | `6fd4d27b8b` | 新增 `owner/plugin_bridge.py`（插件模块/平台值动态解析）；owner 运行时旧飞书路径改接插件模块（`client_utils`/`doc_tool`/`drive_tool_patch`）；7 处 `Platform.FEISHU` → `feishu_platform()`；tests/owner 旧路径与 6 个测试的 `Platform.FEISHU` 替换 |
| Phase 2 / A1-3 | `175215ba27` | 新增 `owner/feishu/adapter_patches.py`：merge_forward 渲染替 owner 版 + 补回 `_expand_merge_forward_text`；WS 重连守卫运行期包 `_run_official_feishu_ws_client` / `_supervise_websocket_thread` / `_ws_link_up` / `_ws_link_retrying` / `_disable_websocket_auto_reconnect` |
| Phase 2 / A1-4 | `c41c0ba0f3` | 新增 `owner/feishu/owner_cards_mixin.py`（卡片回调路由、`send_*`/`_handle_*_action` 薄委托、bot menu 事件代理、`_user_store`、DP1 `_resolve_channel_prompt→None`）；`install_owner_adapter()` 构造 `OwnerFeishuAdapter` 并替换 registry factory |
| Phase 2 / A1-5 | `6926c4b3bd` | `OwnerCardsMixin` 加 `send`（auto-card 升格）/`_send_plain_fallback`/`_handle_message_with_guards`+early-typing/`on_processing_complete`（投递标记）；新增 `owner/patches/gateway_turn_hooks.py`（progress bubble 标记、turn-end `try_auto_card_on_end`、`BasePlatformAdapter.on_processing_complete` 投递门控；延迟应用 + 幂等） |

**运行环境与资产（下次直接用，不要重建）**
- 隔离插件 home：`~/worktrees/hermes-integrate-v2-poc-home`（`plugins/{feishu,qqbot}` 来自锁定 sha 源码 `~/worktrees/plugin-src/{feishu,qqbot}`；`config.yaml` 写 `plugins.enabled: [feishu, qqbot]`）。feishu 插件缺 `lark-oapi>=1.7.5,<2` 依赖（只告警，真机冒烟前需装）。
- PoC 脚本（非 pytest，纯动态核对，可重跑）：`poc_attach.py`（Gate 2.0 挂法）、`poc_a14.py`（OwnerFeishuAdapter 路由）、`poc_a15.py`（A1-5 四项），均在同一目录；运行方式 `cd ~/worktrees/hermes-integrate-v2 && .venv/bin/python ~/worktrees/hermes-integrate-v2-poc-home/<脚本>`。
- 基线资产：`~/worktrees/hermes-integrate-v2-baseline-suites.txt`（25 个测试文件，Phase 5 原样复用）；`.log` / `.md`（基线 16 节点：15 个 `home_io_guard` + 1 个 `test_error_classifier`）。**注意**：linked worktree 的 git common dir 在 `~/.hermes/hermes-agent/.git/worktrees/...`，即使 worktree 不在 `~/.hermes` 内，触 git 元数据的测试仍会被 `home_io_guard` 拒绝（已记录为环境基线失败）。
- 提交注意：lefthook 需先 `source ./activate`；所有改动只在集成支 worktree 提交，不 push、不动主工作区。

**验证口径（用户 2026-12-21 明确，全程遵守）**
- 截至记录时**未跑任何 pytest**；已完成的是：`compileall`、`ruff`（main 规则）、`scripts/check --only shims`、隔离 home 动态 PoC 脚本。全部合并完成前只允许小范围测试，且**不以测试结论代替读代码逻辑**（详见 §3 第 9 条）。

**下一步（按顺序）**
1. **A1-6**：确认集成支无 in-tree 飞书/QQ 副本与 `tools/feishu_doc_tool.py`；确认隔离 home 插件激活态；**核对 `hermes_cli/left_core_migration/` 行为**（老 home 迁移/安装触发/离线失败路径），判断 owner 侧是否需要补。至此 Phase 2 的 A1 结束。
2. **A1-7**：QQ **B15**（重连重建 `_http_client`）以运行期 patch 落 qqbot 插件类（参照 `adapter_patches.py` 写法；v2 源在冻结 tag `plugins/platforms/qqbot/adapter.py` +61 −2）；O4（QQ WS 假死）按 §3.0/DP5 裁决（插件 qqbot 2.0.2 已有 ACK 看门狗，倾向丢弃）。
3. **A1-8**：飞书/QQ 官方测试改写为 `tests/owner/` 最小守卫用例；待办已知：`test_feishu_ws_reconnect_guard.py` 的 adapter 源码文本断言改运行期断言；`test_c12_feishu_doc_tool_thin.py` 的 official-file literal 断言重写。
4. **D3 三个 shim 迁移**（Phase 2.4）：`tools/approval.py`→`approval/gate.py`、`tools/clarify_gateway.py`→`approval/clarify_gateway.py`、`tools/terminal_scope.py`→`terminal_backends/terminal_scope.py`；旧位置保持 main shim 字面不动；`terminal_scope` 的 `~` 先按 DP2 裁决。
5. **Phase 3.0 预裁决**（DP5：B11/O4/clarify 会话级包装/飞书 99992402 等是否丢弃，DP2）；随后 **Phase 3** 按 §3.1 九组重放 156 个官方非 locale 文件（已有运行期 patch 先例：`adapter_patches`、`gateway_turn_hooks`；Check 8 每 hunk 带 `[owner]` 标记）。
6. **Phase 4**：§4.1 留痕 + 33 个 locale 按键合并（`tests/agent/test_i18n.py` 小范围）；**Phase 5**：合并全部完成后才跑固化清单全量验证 + 差集 + `scan_gaps` / `allowlist` / `upstream_sync.yaml` 清点；**DP3 收口**（需用户拍板，push 不自动）。

**已踩过的坑 / 新会话注意**
- `git rev-parse v2` 在打 tag 后是 `be7d36d4d4`，别按旧数字 `c401cef87d` 核对。
- 冻结 tag 的 `owner/` 里已有最新 `plan.md`（`be7d36d4d4` 起）；`git checkout <tag> -- owner tests/owner` 之后在集成支上继续改本文件即可。
- D2 复扫要以 `scripts/hermes-python scripts/check --only shims` 为准（它还查 COMPAT_ONLY：`hermes_state`、`model_tools`）。
- `Platform.FEISHU` 在插件未注册时会 `AttributeError`，一律用 `owner.plugin_bridge.feishu_platform()` / `platform_value()` 值查找。
- `owner/patches/gateway_turn_hooks.py` 的 GatewayRunner 补丁依赖 `gateway.run` 已加载，未加载时会起守护线程等待（最长 180s）；验证时要先 `from gateway.run import GatewayRunner`。

## 1. 背景与冻结基点

| 项 | 值（2026-12-21 核对） |
|---|---|
| 新 `main` / `origin/main` / `upstream/main` | `c3af30393f`（2026-12-20 21:24 -0600，即 12-21 11:24 UTC+8） |
| 旧 `main`（同步前） | `84447581ed`（2026-12-09） |
| `v2` 本地 HEAD | `7e480bcf59`（`docs(owner): 基于新 main 开集成支按层重放 v2 的执行计划`，即本文件提交；领先 `origin/v2` 一个提交，未推送；本文另有修订提交时以 `git rev-parse v2` 为准） |
| `origin/v2` / `gitlab/v2` | `c401cef87d`（docs(owner): 清单口径订正 + B39/B40 补登） |
| `git merge-base v2 main` | `45e9584556`（2026-11-26/27，v2 的上游切入基点） |
| `gitlab/main`（内网） | `3ba2b0787e`，**落后**，本次未推送 |
| v2 自基点以来 | 263 个提交（含本计划文档提交；约 71 个 fix、4 个 merge、1 个 revert、80 个 docs） |
| main 自基点以来 | 15,783 个提交 |

v2 相对基点 `45e9584556` 的改动构成：

| 层 | 规模 | 与上游重叠 |
|---|---|---|
| `owner/` + `tests/owner/` | 277 files / +61,642 | 0（纯新增，可整包拷入） |
| 官方文件（不含 locales） | 156 files / +4,747 −541 | 大部分被 main 同时改过；其中 SAME（main 未动）24 个、BOTH（双方都改）约 108 个、GONE（main 已删除/迁移）25 个 |
| `locales/` | 33 files / +7,465 −5,156 | 33 个全部重叠，按键合并 |

> 计数以执行时实际 `git diff --name-status 45e9584556 <冻结 tag> -- . ':!owner' ':!tests/owner'` 为准。

### 相关旧材料（只读参考，勿覆盖）

- **12-09 草案**（仓外）：`~/.hermes/plans/2026-12-09_main合并到v2_计划.md`（569 行）与 `~/.hermes/plans/2026-12-09_核心侵入文件-条目映射.md`（320 行）。清单 `owner/docs/owner改动清单-todo.md` §「合并影响标记（main → v2 · 2026-12-09）」以 `plans/...` 相对路径引用它们。
- **关系**：12-09 草案针对旧 main `84447581ed`，当时推荐「受控 merge」，把「从 main 起新分支按层重放」仅列为 v3 兜底（其第七节）。12-21 对比新 main `c3af30393f` 后，用户改拍板为**按层重放**，即本文。12-09 草案中的 D1/D2/D3 分析、A1 卡片可行性表、探针发现（`-X ours` 静默丢 main 新增、`Platform` 伪成员、rename 带入旧导入）**仍然有效**，本文在对应阶段引用。本文不修改、不替代 12-09 草案。
- 仓内 `owner/docs/design/` 下此前**没有**上游同步 / 插件迁移专用目录；本文新建 `owner/docs/design/sync-main-v2-replay/`。
- 旧探针 worktree：`/private/tmp/hermes-mergeprobe`（分支 `probe/merge-main-20261209`，基于旧 main 的未提交合并树，含 A2 回填模拟，仅留痕）、`/private/tmp/hermes-main-baseline`（`84447581ed`）。两者 prunable，**不要**当作新基线，也不要顺手清理（清理需用户同意）。

## 2. 路线决策与理由

| 路线 | 结论 |
|---|---|
| 直接 `git merge main` → v2，解冲突 | **不采用** |
| 基于新 main 开集成支，逐条 cherry-pick v2 的 263 个提交 | **不采用** |
| 基于新 main 开集成支 `integrate/v2-on-main`，**按层重放** | **采用** |

不采用直接 merge 的原因：
1. 只读试合并 `v2` × `c3af30393f` 共 **75 个冲突文件**：约 33 个 locale（约 210 块）+ 约 34 个代码/配置 + **8 个 modify/delete**。8 个 modify/delete 来自上游把飞书 / QQ 适配器及测试移出 core，merge 会把 in-tree 副本留在树里，违背 A1，且插件 `core_ships_feishu()` / `core_ships_qqbot()` 一旦发现 in-tree 副本就保持不激活。
2. D3 三个 shim 文件（`tools/approval.py`、`tools/clarify_gateway.py`、`tools/terminal_scope.py`）文本合并会把定制落进 shim 后的旧模块体，**直接 SyntaxError**。
3. `-X ours` 会静默丢掉 main 在冲突块里的新增（12-09 实测 `persistence/sqlite/_schema_ddl.py` 丢了 `project_id` 列，导致打开 state.db 即失败）。
4. **Check 8 卡死合并提交**：merge commit 时 HEAD 仍是 v2，`check_owner_markers.py --staged` 以 merge-base(HEAD, 本地 main) 为基线，即旧 `45e9584556`，main 带来的大量官方改动文件都会被判为无 `[owner]` 标记；规范不允许跳过 lefthook。

不采用逐条 cherry-pick 的原因：v2 263 个提交含 merge、revert 和大量对旧飞书 core / shim 文件的修改，逐条 pick 会反复把已移出 core 的飞书 / QQ 文件和 shim 定制带回来，冲突重复出现。

按层重放的好处：集成支从第一笔提交起就以新 main 为 Check 8 基线；每一层都能单独验收；可以顺手剔除官方已修的 bug fix。

## 3. 前置冻结与安全护栏

开工前逐项确认并记录结果：

1. `git status -sb`、`git branch --show-current`（应为 v2）、`git rev-parse v2 main`。本地 `v2` 应为 `7e480bcf59`（含本计划提交；`origin/v2` / `gitlab/v2` = `c401cef87d`），`main` 应为 `c3af30393f`；任一不符先重新核对差异再继续（基点变了，本文清单需增量复核）。冻结前用只读 `git merge-tree` 复核 §2 的「75 冲突文件 / 8 个 modify-delete」（本文未做只读试合并核对）。
2. 记录远端：`origin/main`、`upstream/main`（应为 `c3af30393f`）、`gitlab/main`（`3ba2b0787e`）、`origin/v2` / `gitlab/v2`（`c401cef87d`），并注明本地 `v2` 领先 1 个提交（`7e480bcf59`，未推送）。是否把内网 `gitlab/main` 快进同步到 `c3af30393f` 由用户拍板（§9-DP4），不擅自 push。
3. v2 工作区有大量未跟踪文件（`.omo/`、`.planning/`、`.serena/`、`.zcode/`、`owner/scripts/*`、`owner/config/overlay.yaml.bak-*` 等）。**不 add、不删、不迁移**。重放时一律从**冻结 tag 的 git 树**取文件（`git checkout <tag> -- <path>` 或 `git archive`），不要从工作区拷贝，以免带入未跟踪文件。
4. `owner/config/overlay.yaml` 被跟踪。拷贝 `owner/` 时它会一起过来；不要展开、打印或传播其中内容。
5. 不改现网 node010、不部署、不重启 gateway。
6. 每次提交都让 lefthook 正常执行；禁止 `--no-verify`。
7. 集成作业在**独立 worktree** 中进行，且 worktree 不要放在 `~/.hermes` 内部（12-09 实测会触发 `tests/home_io_guard.py` 的真实 home I/O 拒绝，造成大量无关 error），也不要放 `/tmp`（macOS 会定期清理约 3 天未访问的文件、重启即清空，跨多天重放会丢未提交改动），例如持久路径 `~/worktrees/hermes-integrate-v2`。新建 worktree 不改变主工作区当前分支。**注意（2026-12-21 实测）**：linked worktree 的 git 公共元数据目录仍在主工作区 `.git/worktrees/<name>`（即 `~/.hermes/hermes-agent/.git/...`，落在真实 hermes home 内），即使 worktree 本身不在 `~/.hermes` 中，触到 git 元数据的测试仍会被 `home_io_guard` 拒绝；Phase 0 基线的 15 个失败即此类，已登记为环境基线失败，Phase 5 按同环境差集比对。
8. 测试一律走 `scripts/run_tests.sh`，禁止直接 pytest。
9. **合并期测试纪律**：全部合并完成前，**只允许跑小范围测试**（单文件 / 单目录 / 单个用例），不跑全量套件；**不要相信测试结论本身** —— 测试可能因环境、依赖、fixture 或基线污染而异常，假红与假绿都可能出现；判定一律以**读代码逻辑**为准（签名、调用顺序、分支条件、数据流向、落点是否真被走到），测试只作辅助信号。全量验证放在 Phase 5（合并全部完成之后）。
10. 登记表 / 白名单类文件（`owner/validation/scan_gaps_allowlist.txt`、`owner/config/upstream_sync.yaml`）在路径迁移后会失效，必须同步更新并纳入对应 Gate（见 Gate 2 / Gate 5）。

## 4. 分阶段执行计划

### Phase 0 — 冻结 v2，从新 main 切集成支

**目标**：固定两侧基点，建立集成支。

**动作**（需用户同意后执行）：
```bash
cd ~/.hermes/hermes-agent
git rev-parse v2 main                      # 期望 7e480bcf59… / c3af30393f…
# 冻结对象取执行时的 v2 HEAD（含本计划文档的最新修订；下文 7e480bcf59 是本文编写时的值）
git tag -a v2-pre-main-replay-20261221 "$(git rev-parse v2)" -m "freeze v2 before replay onto main c3af30393f"
git worktree add -b integrate/v2-on-main ~/worktrees/hermes-integrate-v2 c3af30393f
cd ~/worktrees/hermes-integrate-v2
git merge-base HEAD main                   # 期望 = c3af30393f，即 Check 8 基线为新 main
uv sync                                    # 新 main 依赖有变化，先把依赖基线补齐
```

**基线记录**：Phase 0 就把 Phase 5 要比的官方测试目录清单**固化到文件**（建议 `~/worktrees/hermes-integrate-v2-baseline-suites.txt`，与 worktree 同级、不进 git 树），并在集成支上按该清单跑一遍 main 自身的基线，记录失败集合作为 Phase 5 差集基线；Phase 5 必须原样复用同一清单与同一 `run_tests.sh` 参数（同套件、同顺序、同目录层级）。按 §3 第 9 条，合并期只跑清单内的目录，不跑全量套件。12-09 在旧 main 上的基线为 73 failed（环境 + 依赖），新 main 需重测。

**Phase 0 实录（2026-12-21）**：冻结 tag `v2-pre-main-replay-20261221` → `be7d36d4d4`（本地 v2 HEAD）；集成支 `integrate/v2-on-main` @ `c3af30393f`，worktree `~/worktrees/hermes-integrate-v2`；合并模拟 75 冲突路径 = 33 locale + 42 非 locale（含 8 modify/delete），与 §2 吻合；套件清单 25 个测试文件（`~/worktrees/hermes-integrate-v2-baseline-suites.txt`）；main 基线 16 个 FAILED/ERROR 节点（15 个 `home_io_guard` + 1 个 `tests/agent/test_error_classifier.py::…test_openai_regex_lookaround_rejection_strips_pattern_and_retries`），日志与记录见 `~/worktrees/hermes-integrate-v2-baseline.{log,md}`。

**Gate 0**：tag 指向执行时的 `v2` HEAD（本文编写时为 `7e480bcf59`；须包含本计划文档及其修订提交）；集成支基于 `c3af30393f`；主工作区仍在 v2 且未被改动；依赖安装完成；套件清单已固化；main 基线失败集合已记录。

### Phase 1 — 整包拷入 owner/ 与 tests/owner/，做 D2 旧模块名迁移

**目标**：把与上游零重叠的 owner 能力包原样带入，并消除旧模块名导入。

**动作**（在集成支 worktree 中执行）：
```bash
git checkout v2-pre-main-replay-20261221 -- owner tests/owner
```
（`plugins/model-providers/damodel/`、`plugins/owner-extensions` 符号链接属于 owner 能力，放在 Phase 3 的 owner 新增文件组处理。）

**拷入后的 lint 归一化（必做，先于提交）**：main 的 `ruff.toml` 自基点新增约 50 条规则（`S301`–`S701` bandit 全套及 `B018/B022/B026/B030/B034/B039/LOG014/DTZ003/E721/ASYNC212/F402/PLE0704/PLE2502/PLW1508/RUF102` 等），且 `[lint.per-file-ignores]` 未排除 `owner/`；lefthook 的 `ruff {staged_files}` 会用 main 规则扫拷入的 277 个文件。以 main 的 `ruff.toml` 对冻结版实测，仅新增规则就命中 5 处：`S324`（`owner/explainers/english/hook.py:188`、`owner/explainers/progress/tracker.py:244`，`hashlib.sha1`）、`LOG014`（`owner/feishu/media_guard.py:150/156/173`，`exc_info=` 写在异常处理外）。处置二选一并记录理由：① 改代码（优先，保持原语义）或 ② 在 `ruff.toml` 加 owner 专属 per-file-ignores（属官方文件，须带 `[owner]` 标记并登记到 Phase 3 H）。命令：`scripts/hermes-python -m scripts.code_health.ruff_runner check --config ruff.toml owner tests/owner`（或 `just ruff owner tests/owner`；注意本机零散 ruff 版本可能高于 pin 的 0.15.22，以 `uv` 环境为准）。

**import 冒烟（小范围）**：按 §3 第 9 条只做最小验证——`owner/` 核心包逐模块 import、`tests/owner/` 单目录 collect（不跑全量），把导入期缺失 / 签名漂移在进入 Phase 2 前暴露，结果记为「已知红」清单写进 §6 进度表备注。

**D2 映射**（以集成支上的 `hermes_agent/compat/moves.py` 为准，按最长点分前缀命中并保留余部）。以下为 2026-12-21 用 AST + 字符串目标扫描 `v2` 的 `owner/`、`tests/owner/` 得到的命中：

| 旧模块名 | 新模块名 | 命中文件 |
|---|---|---|
| `tools.approval` | `approval.gate` | `owner/approval/skill_manage_gate.py`、`owner/approval/skill_script_approval.py`、`owner/explainers/progress/dispatcher.py`、`owner/feishu/skill_approval_card.py`、`owner/i18n/approval_reasons.py`、`tests/owner/test_permanent_policy.py`、`tests/owner/test_skill_script_approval.py`（含字符串 patch 目标） |
| `tools.approval_context` | `approval.context` | `owner/approval/skill_manage_gate.py`、`tests/owner/test_skill_manage_gate.py`、`tests/owner/test_skill_script_approval.py` |
| `tools.approval_detection` | `approval.detection.patterns` | `owner/i18n/approval_reasons.py` |
| `tools.approval_prompt` | `approval.prompt` | `tests/owner/test_h02_cli_read_choice.py` |
| `tools.clarify_gateway` | `approval.clarify_gateway` | `owner/feishu/clarify_card.py`、`owner/explainers/progress/dispatcher.py`、`tests/owner/test_b17_feishu_clarify_timeout_stop.py`、`tests/owner/test_c11_clarify_card.py`（字符串 patch 目标） |
| `tools.interrupt` | `tools.context` | `owner/approval/skill_manage_gate.py` |
| `tools.environments.base` | `terminal_backends.environment` | `owner/approval/skill_manage_gate.py` |
| `tools.environments.local` | `terminal_backends.local` | `tests/owner/test_cron_job_args.py`（字符串 patch 目标） |
| `tools.file_tools_write_guards` | `tools.builtin.files.guards` | `tests/owner/test_file_tools_guard_text_i18n.py` |

注意：
- 12-09 清单 D2 记的是 14 文件 / 18 处，其中含官方测试文件；上表是 owner 范围内的**重新扫描**，并补出了字符串形式的 patch 目标（如 `monkeypatch.setattr("tools.x.y", …)`）。这类字符串不会触发 ImportError，但会让 patch 失效，必须一并改。
- 测试环境在 `tests/conftest.py` 安装严格 finder，导入旧名直接 `ImportError: X has moved`。
- 飞书相关旧路径（`plugins.platforms.feishu.*`、`plugins.platforms.qqbot.*`、`tools.feishu_doc_tool`、`tools.feishu_lark`）不属于 D2，归 Phase 2 A1。

**提交**：`refactor(owner): D2 旧模块名迁移至上游新路径`（或并入拷入提交 `chore(owner): 拷入 owner 能力包`）。

**Gate 1**：`scripts/run_tests.sh tests/owner/ --collect-only` 中，除飞书 / QQ 旧路径导致的收集错误（及已登记的「已知红」清单）外，无 `has moved` 错误；全树复扫旧模块名（含字符串）并与 main 自身保留的旧名做差集，差集为 0；lint 归一化完成（上述 5 处命中已处置并记录）；import 冒烟结果已登记。按 §3 第 9 条，测试只作辅助信号，判定以代码逻辑核对为准。

### Phase 2 — A1 飞书 / QQ 插件化（D1）+ D3 shim 定制迁移

**目标**：飞书 / QQ 定制改为「官方插件 + `OwnerCardsMixin` + owner patch 层」，不回填 in-tree 副本；D3 三个 shim 的定制迁到新位置。

#### 2.1 锁定版插件事实（2026-12-21 核对 `plugin-catalog/*.yaml` 与插件仓库）

| 插件 | 版本 | 插件仓库 sha | 备注 |
|---|---|---|---|
| feishu | 2.1.3 | `7828002508f90f974b9381c6c0dcc5a72e044526` | `requires_hermes >= 1.0.0`，`default: false` |
| qqbot | 2.0.2 | `29d4315d151fed9cd4c8c4e196f3dc5007ad4167` | `default: ">=0.24.0"` |
| weixin | 2.0.3 | `29d4315d151fed9cd4c8c4e196f3dc5007ad4167` | `default: ">=0.24.0"` |

- 插件加载命名空间为 `hermes_plugins.<slug>`（`hermes_cli/plugins_loader.py::_directory_module_name`）：首个 scope 取裸名，其他 scope 追加 `__home_<digest>`。owner 层不能硬编码路径，需一个动态解析 helper（12-09 草案 A1-2）。
- **`core_ships_feishu()`**（插件 `feishu/register.py`）：检测到 `plugins.platforms.feishu` 或 `tools.feishu_doc_tool` 存在即保持不激活；qqbot 同理有 `core_ships_qqbot()`（检测 `plugins/platforms/qqbot`）。所以集成支上**不得**保留或回填 in-tree 飞书 / QQ 目录与 `tools/feishu_doc_tool.py`。
- 插件已自带：`_CARD_ACTION_ROUTES`（`feishu/adapter_choice_cards.py`：`hermes_action`、`hermes_update_prompt_action`、`hermes_clarify_action`、`hermes_choice_picker_action`、`hermes_slash_confirm`）、`send_clarify`、`send_choice_picker`、发送链路中的 99992402 话题路由、webhook 1 MB 体量 / 每 IP 60s 120 次限速（B40）。
- `FeishuAdapter(FeishuChoiceCardsMixin, FeishuSyntheticEventsMixin, BasePlatformAdapter)`：`OwnerCardsMixin` 以平级 mixin 组合，或由 owner patch 在运行时挂接。**Gate 2.0 PoC 已验证（2026-12-21）**：不改插件文件时有两种可行挂法 —— **机制 A（推荐）**动态子类 `class OwnerFeishuAdapter(OwnerCardsMixin, FeishuAdapter)`，并把 `platform_registry.get("feishu").adapter_factory`（`PlatformEntry` 是可变 dataclass）换成新类，MRO 为 `OwnerFeishuAdapter → OwnerCardsMixin → FeishuAdapter → FeishuChoiceCardsMixin → FeishuSyntheticEventsMixin → BasePlatformAdapter`，`OwnerCardsMixin.__init__` 可正常 `super().__init__(config)`；**机制 B** 直接在原 `FeishuAdapter` 类上 `setattr` 挂 handler 并替换类属性 `_CARD_ACTION_ROUTES`。两种机制下路由均实测被 owner 接住（`hermes_model_picker` / `hermes_feishu_guide` / `hermes_queue_card` / `hermes_action: resume_select`）；非 resume 的 `hermes_action` 由 owner 前缀 handler 委派回插件 `_handle_approval_card_action`（实测不崩）。`_CARD_ACTION_ROUTES` 是类属性 tuple（不是模块级 dict），owner 侧用 `owner_routes + FeishuAdapter._CARD_ACTION_ROUTES` 前缀拼接即可。
- `tools/feishu_lark.py` 已不在 core，插件内对应文件为 `feishu/lark_client.py`（含 `get_client` / `build_request` / `response_data`）。C37 的 `owner/feishu/client_utils.py`、`owner/feishu/doc_tool.py`、`owner/feishu/drive_tool_patch.py` 目前 import `tools.feishu_lark`，需改指向插件模块（经解析 helper）。
- `tools/feishu_doc_tool.py` 已移入插件 `feishu/feishu_doc_tool.py`；C12-doc-ocr / C37 的薄委托与 `dynamic_schema_overrides` 需改指向插件工具注册。
- 插件 `feishu/adapter.py` 带有 `channel_prompts`（`channel_prompts: {<chat_id>: ...}`，与 Discord/Slack 同款，读取点为 `_resolve_channel_prompt`）。v2 在 `7f13bf4dd7` 按用户拍板整体退役了频道级 channel_prompts 接入 → **决策点 DP1**（§9）。**已定（2026-12-21）**：维持关闭；落点为运行时 patch `FeishuAdapter._resolve_channel_prompt` 返回 `None`（PoC 实测：插件默认对 `extra.channel_prompts` 返回 `"hi"`，patch 后返回 `None`），不改插件文件。
- **插件安装现状（2026-12-21 实测）**：本机 `~/.hermes/plugins` 只有 `hermes-achievements`、`hermes-mobile-app-connector`、`image-hub`、`openviking`、`owner-extensions`，**没有官方 feishu / qqbot 插件**；catalog 中 feishu 为 `default: false`，新 home 不会自动装；main 的 `hermes_cli/left_core_migration/` 只对「检测到使用该平台的老 home」按 catalog pin 安装。测试与集成支必须显式安装锁定版插件，见 A1-0。

#### 2.2 v2 飞书 / QQ 定制面（重放来源）

| v2 文件 | 我方改动 | 归属 |
|---|---|---|
| `plugins/platforms/feishu/adapter.py` | +872 −83（约 74 处 `[owner]`） | C04、C05、C11、C11-bot-menu、C11-clarify、C12-at-all、C12-feishu-guide、C12-merge-forward-recv、C12-queue-card、C12-upload-guard、C13、C25、C26-feishu-picker、C27-resume-card |
| `plugins/platforms/feishu/adapter_synthetic_events.py` | +25 −1 | C05 |
| `plugins/platforms/qqbot/adapter.py` | +61 −2 | B15、O4 |
| `tools/feishu_doc_tool.py` | +5 −28 | C12-doc-ocr / C37 |
| `tests/gateway/test_feishu.py`、`test_feishu_approval_buttons.py`、`test_feishu_ws_multiplex_isolation.py`、`test_qqbot_ws_liveness.py` | 测试 | 改在 `tests/owner/` 针对插件模块覆盖 |

来源命令：`git diff 45e9584556 v2-pre-main-replay-20261221 -- plugins/platforms/feishu plugins/platforms/qqbot tools/feishu_doc_tool.py`。

owner 侧引用旧飞书路径的位置（需改为解析 helper）：`owner/feishu/{auto_card,card_sender,clarify_card,media_guard,plain_fallback,resume_card}.py`、`owner/feishu/doc_tool.py`、`tests/owner/test_c05_feishu_send_only.py`、`test_c12_feishu_doc_tool_thin.py`、`test_c12_merge_forward_recv.py`、`test_c25_feishu_edit_rotate.py`、`test_c26_model_picker.py`、`test_c27_resume_card.py`、`test_permanent_policy.py`（`plugins.platforms.qqbot.keyboards`）、`test_feishu_ws_reconnect_guard.py`（按路径读 adapter 源码）。`owner/config/upstream_sync.yaml` 也登记了 `plugins/platforms/feishu/adapter.py`，收口时一并更新。

**`Platform.FEISHU` / `Platform.QQBOT` 属性访问**：12-09 实测上游 `Platform._add_pseudo_member()` 只写 `_value2member_map_` / `_member_map_`，`Platform.FEISHU` 属性访问会 `AttributeError`，只有 `Platform("feishu")` 值查找可用。main 上 `_add_pseudo_member` 仍是这一写法。owner / tests/owner 中约 24 处 `Platform.FEISHU` 需逐处核实并改为值查找或 helper。

#### 2.3 A1 执行顺序（沿用 12-09 草案第十节，按新版本更新）

**Gate 2.0 — 挂法 PoC（先于 A1-1…A1-8 铺开）**：在一个隔离 `HERMES_HOME` 中装好锁定版插件，用最小脚本验证「不改插件文件」能同时做到：① `FeishuAdapter` 能挂上 `OwnerCardsMixin` 的方法且 MRO 生效；② 卡片回传的路由键（`hermes_model_picker` / `hermes_feishu_guide` / `hermes_queue_card` / `resume_select` 等）能在插件 `_CARD_ACTION_ROUTES` 之后被 owner 逻辑接住；③ 插件仍处于激活状态。PoC 不通过就停下来重新评估 D1（例如自建 fork 插件），不要把 A1-4 写成「边写边试」。

**Gate 2.0 实录（2026-12-21）**：**通过**。A1-0 落地：隔离 home `~/worktrees/hermes-integrate-v2-poc-home`；插件源码从 GitHub 按锁定 sha 下载（`~/worktrees/plugin-src/feishu/feishu` 来自 `7828002508f90f974b9381c6c0dcc5a72e044526`，`qqbot/qqbot` 来自 `29d4315d151fed9cd4c8c4e196f3dc5007ad4167`），拷贝到 `$HERMES_HOME/plugins/{feishu,qqbot}`，`config.yaml` 写 `plugins.enabled: [feishu, qqbot]`；`discover_plugins(force=True)` 后两者 `enabled=True error=None`，模块名为 `hermes_plugins.feishu.*` / `hermes_plugins.qqbot.*`（含 `adapter` / `adapter_choice_cards` / `register`）。提示 feishu 缺依赖 `lark-oapi>=1.7.5,<2`（发现阶段只告警不装；真机 smoke 前用 `hermes pm repair` 或装依赖补齐）。PoC 脚本存 `~/worktrees/hermes-integrate-v2-poc-home/poc_attach.py`，结果见 §2.1 两条。

| 序 | 项 | 产出 |
|---|---|---|
| A1-0 | 插件安装：在隔离 `HERMES_HOME`（不写真实 `~/.hermes`）按 catalog 锁定版安装 feishu / qqbot 插件（sha 见 2.1），记录安装命令与目录；同时明确 node010 部署时插件来源（内网能否访问插件仓库，是否需要离线预装） | 插件可复现安装 |
| A1-1 | 确认插件安装来源与 pin：默认用 catalog 锁定版；如需自建 fork 才涉及 https 托管与信任分级 | 可安装、版本固定的插件 |
| A1-2 | `hermes_plugins.<slug>` 动态解析 helper（`owner/plugin_bridge.py`：`plugin_module` / `feishu_module` / `qqbot_module` / `feishu_adapter_class` / `platform_value` / `feishu_platform`）；改造 owner / tests 中的旧路径引用与 `Platform.FEISHU` 属性访问。**2026-12-21 已完成**：`owner/feishu/{client_utils,doc_tool,drive_tool_patch}.py` 改走插件 `lark_client` / `feishu_doc_tool` / `feishu_drive_tool`（drive 的 env-fallback 插件 `lark_client.resolve_client` 已内置，patch 改为能力核对）；owner 运行时 7 处 `Platform.FEISHU` 改 `feishu_platform()`；tests/owner 的旧导入与 6 个测试的 `feishu_platform()` 已替换（测试语义重写仍归 A1-8） | 导入稳定 |
| A1-3 | 3 处结构性改写：merge_forward（v2 `_expand_merge_forward_text` vs 插件 `adapter_merge_forward.py` / `_fetch_parent_message`）、WS 重连守卫（`owner/feishu/ws_reconnect_guard`）、`note_link_up`。**2026-12-21 已完成**：新增 `owner/feishu/adapter_patches.py`（运行期补丁，不改插件文件）——① 把插件 `adapter_merge_forward.fetch_merge_forward_text` 换为 owner 版（`render_merge_forward_entries` 100 条/40000 字符截断与分页提示），并在适配器类补回 `_expand_merge_forward_text`；② 包装插件 `_run_official_feishu_ws_client`（包 `_configure` 并在启动前应用 `apply_ws_client_overrides`）；③ `_supervise_websocket_thread` 换 owner 版；`_ws_link_up` / `_ws_link_retrying` / `_disable_websocket_auto_reconnect` 分别挂 `note_link_up` / `note_retrying` / `drop_state`；`apply_all()` 幂等 fail-open，已接入 `owner-extensions` register | 编译与导入通过 |
| A1-4 | 新建 `OwnerCardsMixin`：9 类卡片（审批、自动卡/notice、队列状态、clarify、/resume、/providers 选择、guide、explainer、bot menu）+ 路由键 `hermes_model_picker` / `hermes_feishu_guide` / `hermes_queue_card`（resume 走 `hermes_action: "resume_select"`）；按 Gate 2.0 结论用机制 A（动态子类 `OwnerFeishuAdapter` + 替换 registry `adapter_factory`），非 resume 的 `hermes_action` 委派插件原 handler。**2026-12-21 已完成**：新增 `owner/feishu/owner_cards_mixin.py`（`_on_card_action_trigger` 归一化 JSON value / 合并 form_value + owner 分支表优先、未命中回落插件 `_CARD_ACTION_ROUTES` 与合成事件命令；`_dispatch_card_action`；`send_card` / `_get_card_send_lock` / `send_model_picker_card` / `send_resume_card` / `send_guide_card` / `send_queue_status_card` 及 4 个 `_handle_*_card_action` 薄委托；`_on_bot_menu_event` + `_build_event_handler` 构建器代理补挂 `register_p2_application_bot_menu_v6`；`_on_p2p_chat_entered` 缓存预热；`_user_store` 懒加载；DP1 `_resolve_channel_prompt` 恒返回 None）；`adapter_patches.install_owner_adapter()` 构造子类并替换注册表 factory，`apply_all()` 一并执行 | 卡片可用 |
| A1-5 | 4 项 core 挂接走上游插件钩子：自动卡升格链路、early-typing、`try_auto_card_on_end` + progress bubble、C13 recap 自动门控。**2026-12-21 已完成**：① 自动卡升格：`OwnerCardsMixin.send` 先跑 `try_auto_card`、`_send_plain_fallback` 走 owner 版防重入；② early-typing：`OwnerCardsMixin._handle_message_with_guards` + `_early_typing_reaction`（复用插件 `_get_chat_lock` / `_add_reaction` / `_pending_processing_reactions` 与常量）；③ `try_auto_card_on_end` + progress bubble：新增 `owner/patches/gateway_turn_hooks.py` 运行期补丁（上游无对应插件 hook，改用 GatewayRunner 现有方法挂接）——包 `_deliver_turn_response_then_limit_offer` 在投递前跑 `try_auto_card_on_end`（发卡成功清空 response + 置 `already_sent`），包 `_run_agent_progress_threading` 给 progress metadata 补 `__hermes_progress_bubble=True`；④ C13 投递门控：包 `BasePlatformAdapter.on_processing_complete` 先 `mark_turn_delivered`（全平台生效，`OwnerCardsMixin` 同步覆盖 Feishu 侧）；`gateway.run` 未加载时守护线程延迟应用（避免插件发现期 import 死锁）；已接入 `owner-extensions` register | 底座完整 |
| A1-6 | 确认集成支上无 in-tree 飞书 / QQ 副本，插件处于激活状态；并核对 `hermes_cli/left_core_migration/` 在 A1 下的行为（老 home 迁移、安装触发条件、离线失败路径） | A1 成立 |
| A1-7 | QQ：B15 重连重建 `_http_client` 以 patch 形式落到插件；O4 处置按 §3.0 前移后的结论 | QQ 回归 |
| A1-8 | 飞书 / QQ 官方测试改写为 `tests/owner/` 最小守卫用例：只保留钉 owner 分歧的用例（这些官方测试大量 monkeypatch in-tree adapter 内部符号，改写成本高，不作为主工作） | 守卫用例就位 |

已知待定语义（12-09 遗留）：`send_choice_picker` 与 C26 两级选择卡是复用还是并行；`clarify_card.py` 三态是否全量覆写官方 `send_clarify`。

#### 2.4 D3 三个 shim 定制迁移

| v2 旧位置 | 我方改动 | 归属 | 新位置（main） |
|---|---|---|---|
| `tools/approval.py` | +52 −4 | C01、C09 | `approval/gate.py` |
| `tools/clarify_gateway.py` | +43 −5 | B17、C11（含 `3f98a72848` 会话级包装） | `approval/clarify_gateway.py` |
| `tools/terminal_scope.py` | +19 −1 | B39 | `terminal_backends/terminal_scope.py` |

做法：取 `git diff 45e9584556 v2-pre-main-replay-20261221 -- <旧位置>`，逐 hunk 在新位置重放，保留 `[owner]` 标记；旧位置保持 main 的 shim 字面不动。
- `approval/gate.py`：12-09 记录上游把 `check_dangerous_command` / `check_all_command_guards` 收敛为 `_command_guards(..., use_prepared=bool)`，skill-script 自动放行钩子须按 `use_prepared` 分别还原到对应位置。
- `approval/clarify_gateway.py`：会话级包装 `attempt_text_response_for_session` / `resolve_text_response_for_session` 在 v2 已无生产调用方（只剩测试引用），main 的 `run_inbound.py` 改用 `get_pending_for_session` + `attempt_text_response(clarify_id, …)`。倾向不重放，处置在 §3.0 预先裁决。
- `terminal_backends/terminal_scope.py`：main 注释明确「Keep cwd unexpanded here: hosted scopes resolve ~ inside the agent's sandbox」，与 v2 B39 的展开 `~` 冲突 → **决策点 DP2**。

**Gate 2**：Gate 2.0 PoC 通过；集成支 `python -m compileall -q .` 通过；`plugins/platforms/feishu`、`plugins/platforms/qqbot`、`tools/feishu_doc_tool.py` 不存在；插件在隔离 `HERMES_HOME` 中可加载且激活（A1-0 记录）；飞书 / QQ 相关 `tests/owner/` 用例（小范围）通过且关键路径已按代码逻辑逐点核对；D3 相关 owner 测试（`test_permanent_policy.py`、`test_skill_*`、`test_b17_*` 等）与 `tests/tools/test_terminal_scope_multiplex.py`（小范围）通过；`owner/config/upstream_sync.yaml` 中飞书 / QQ 路径已更新；三个 shim 与 main 字面一致（`git diff main -- tools/approval.py tools/clarify_gateway.py tools/terminal_scope.py` 为空）。

### Phase 3 — 官方薄挂点按功能块重放

**目标**：把 v2 在官方文件中的薄挂点按功能块重放到新 main，遵守 P0 Hook/插件 → P1 运行时 patch → P2 极薄改官方源码；官方文件只留 `# [owner]` 短标记 + import 或一两行委托。

**清单来源**（每次执行重新生成，锚定冻结 tag）：
```bash
git diff --name-status 45e9584556 v2-pre-main-replay-20261221 -- . ':!owner' ':!tests/owner' ':!locales'
git diff 45e9584556 v2-pre-main-replay-20261221 -- <file>      # 逐文件看我方 hunk
```
重放原则：以 **main 当前文件**为底，按我方 hunk 的意图重新落点；上游已迁移的文件落到新路径；每个有新增行的 hunk 带 `[owner]` 标记。对 SAME 文件（main 未改）可以直接取 v2 版本再核对语义。

#### 3.0 前置：先裁决 §4.1 的「丢弃 / 退役」项（前移自 Phase 4）

在重放任何官方文件之前，先把 §4.1 表中判为**丢弃（官方已修 / 已替代）**与**倾向退役**的条目逐条落成结论（对应决策点 **DP5**），并记录依据。原因：这些条目的 hunk 散落在 Phase 3 的官方文件挂点里（B11 markers 涉及 `approval/clarify_gateway.py`、`hermes_cli/approvals_suggest.py`、`gateway/run_inbound.py`；clarify 会话级包装、O4 等），先按 Phase 3 重放再在 Phase 4 拆掉等于白做一遍，还容易误留。**已裁决丢弃的条目，在 Phase 3 直接不带对应 hunk，也不为它们写新测试。** 「核对后决策」类条目同样在此处逐条给结论（含 DP2）。

#### 3.1 分组清单（2026-12-21 生成；SAME = main 未改，BOTH = 双方都改，MOVED = main 迁移，DELETED = main 删除）

**A. 配置 / overlay（C01）**
- `hermes_cli/config.py` BOTH：v2 在 `load_config()` / `load_config_readonly()` 外包 `_apply_owner_config_overlay` → `owner.patch_config.apply_owner_overlay`。main 已改为 `ConfigStore.active().read(ConfigLayer.MERGED)`。重放时把 overlay 挂在 `load_config` / `load_config_readonly` 出口，并核查**直读 ConfigStore 的入口**是否绕过 overlay：main 中引用 `ConfigStore` 的非测试文件有 `agent/allowance/route.py`、`agent/runtime_scope.py`、`cli.py`、`hermes_cli/cli_config_load.py`、`hermes_cli/config_effective.py`、`hermes_cli/config_migrations.py`、`hermes_cli/config_providers.py`、`hermes_cli/plugins_cmd.py`、`hermes_cli/runtime_provider_backends.py`、`hermes_cli/webapp_access.py`、`tools/connectors/gateway/config.py`、`tools/session_search_tool.py`、`tui_gateway/server.py`。优先评估在 ConfigStore 读出口统一以运行时 patch 挂 overlay，避免逐入口补挂。
- `run_agent.py` BOTH、`agent/agent_init.py` BOTH、`agent/agent_init_params.py` SAME、`agent/chat_completion_helpers.py` BOTH：C01 相关挂点。

**B. 持久化 / 归因（C02、O6、B11）**
- `persistence/sqlite/_schema_ddl.py` BOTH：v2 在 `sessions` / `messages` / `session_model_usage` 追加 `owner_provider_name`。main 在 `sessions` 新增 `project_id TEXT`（位于 `prompt_cache_clock` 之后）及索引 `idx_sessions_project_id`。重放时**两侧列都保留**，`owner_provider_name` 仍放列尾。
- `persistence/sqlite/admin/_schema_history.py` BOTH：v2 追加序号 34、锚点 `prompt_cache_clock` 的 `owner/c02` 事件；main 也用了序号 34（`project_id`）。按「只追加、不改写旧事件」在 main 之后追加新序号（12-09 做法：序号 35、锚点 `owner_provider_name`）。
- `persistence/conversation/{messages,sessions,usage}.py`、`persistence/sqlite/conversation/**`、`persistence/sqlite/workers/_context.py` SAME、`persistence/sqlite/authority/_admission_owner.py`、`persistence/authority/coordination.py`：C02 / C13 / O6。
- `blocked_tool_result_payloads`：v2 为 2 元组 `(tool_call_id, content)` 且带 `markers=` 参数；main 改为 4 元组 `(session_id, tool_call_id, tool_name, content)`，调用方 `hermes_cli/approvals_suggest.py` 同步变化。B11 处置按 §3.0 预先裁决后再决定是否重放。
- `gateway/delivery_ledger.py`、`gateway/platforms/base_delivery_ledger.py`、`persistence/sqlite/gateway/_delivery_ledger.py`：O6 `platform_message_id`（`delivery_obligations` 表）。main 的 `platform_message_id` 出现在消息存储侧，不在 `delivery_obligations`，O6 仍需保留。

**C. checkpoint（C17）**
- `agent/tool_dispatch_helpers.py` BOTH：v2 重写 `_REDIRECT_OVERWRITE`（排除 `2>&1` 等 fd dup，纳入 `&>file` / `>&file`）；main 仍是旧正则 `[^>]>[^>]|^>[^>]`，需保留。
- `agent/tool_executor.py` BOTH、`agent/agent_init.py`：terminal 预测式快照委托 `owner/checkpoint_predictor`。核对 `tools.file_tools_paths` 等依赖路径是否被迁移。

**D. gateway 入站 / 运行时 / i18n**
- `gateway/session_ingress.py` BOTH：`queue_full_reply()`、`message_refused`、`pause_notice` 分支接 `t()` i18n。main 的 `pause_notice` 已重写（新增 `runtime_draining` 分支、重通知间隔），`queue_full` 改为 `QUEUE_FULL_REPLY` 常量 → i18n 需在 main 新结构上**重接**，不能照搬旧 hunk。
- `gateway/run_inbound.py` BOTH、`gateway/run_inbound_unauthorized.py` SAME、`gateway/run_busy.py`、`gateway/session_stall.py` SAME、`gateway/run.py`、`gateway/run_turn.py`、`gateway/run_turn_hygiene.py`、`gateway/run_turn_progress.py`、`gateway/run_turn_runner.py`（O7 `_cancel_stale_run`、B17、C04、C11、C13、C25）、`gateway/run_startup.py`、`gateway/run_shutdown.py`、`gateway/run_notifications.py`、`gateway/run_housekeeping_disk.py`、`gateway/shutdown_forensics.py` SAME（C30）、`gateway/runtime_footer.py`（B39 footer `expanduser`）、`gateway/slash_commands_model.py`、`gateway/slash_commands_session.py`、`gateway/slash_commands_status.py`（C25、C27）、`gateway/platforms/base.py`（C13、C25、O8）、`gateway/platforms/base_exec_approval.py`。
- `gateway/platforms/api_server.py` BOTH +369 −4：C05 / C06 / T2-9，是最大的单文件挂点，优先评估能否改为运行时 patch 以减少官方文件改动。

**E. 审批 / 工具**
- `approval/gate.py`、`approval/clarify_gateway.py`、`terminal_backends/terminal_scope.py`：已在 Phase 2 D3 处理。
- `approval/prompt.py`（MOVED，原 `tools/approval_prompt.py` +14 −1，H02）、`agent/subagents/config.py`（MOVED，原 `tools/delegate_tool_config.py` +9，C02）、`tools/builtin/files/guards.py`（MOVED，原 `tools/file_tools_write_guards.py` +150 −21，C06 / C10；12-09 实测此处有「干净合并但语义冲突」：我方 SSH 拒绝文案缺 main 要求的 `Do NOT retry it via another path …` 句，需补齐）、`tools/clarify_tool.py`（B17）、`tools/code_execution_lifecycle.py` SAME、`tools/terminal_tool_guards.py`（C34）、`tools/skills_tool.py`（C09）、`tools/image_generation_tool.py`（image hub）。
- `hermes_cli/approvals_suggest.py` BOTH：B11，处置按 §3.0 预先裁决。

**F. 插件系统 / 模型 / CLI**
- `hermes_cli/plugins.py` BOTH、`hermes_cli/plugins_activation.py` BOTH：O3 `_TimedLock`。main 主路径仍是无超时 `threading.RLock()`，需保留。
- `hermes_cli/models.py`、`hermes_cli/model_switch_providers.py`、`hermes_cli/model_normalize.py`、`hermes_cli/model_cost_guard.py` SAME、`hermes_cli/model_data_policy_guard.py` SAME、`hermes_cli/model_selection_guards.py` SAME、`hermes_cli/runtime_provider_custom.py`、`hermes_cli/cli_agent_setup_mixin.py`、`hermes_cli/cli_commands_mixin.py`、`hermes_cli/commands.py`、`hermes_cli/gateway_mutations.py`、`hermes_cli/session_export.py`、`hermes_cli/session_export_html.py` SAME、`cli.py`。
- `agent/error_classifier.py` BOTH：O5。

**G. agent 运行时 / 流式 / 其他平台**
- `agent/stream_delivery.py`、`agent/turn_api_call.py`、`agent/turn_final_response.py`、`agent/turn_finalizer.py`、`agent/turn_usage.py`、`agent/agent_runtime_helpers.py`、`agent/codex_runtime.py`、`agent/conversation_compression.py`、`agent/display.py`、`agent/image_routing.py`、`agent/image_gen_provider.py` SAME、`agent/message_metadata.py`、`agent/primary_runtime_snapshot.py`。
- `plugins/platforms/discord/adapter.py`、`plugins/platforms/matrix/adapter.py`、`plugins/platforms/slack/adapter.py`、`plugins/platforms/telegram/adapter.py`、`plugins/platforms/whatsapp_cloud/adapter.py`：各 1–3 行挂点。
- `cron/scheduler.py`、`cron/scheduler_delivery.py`、`cron/scheduler_failure_copy.py`、`cron/scheduler_prompt.py`、`cron/scheduler_script.py`（C02、C04、i18n）、`pm/store.py`、`tui_gateway/agent_factory.py`、`tui_gateway/methods_tools.py`、`tui_gateway/session_history.py`、`apps/shared/src/index.ts`、`apps/shared/src/slash.ts`、`apps/shared/src/slash.test.ts` SAME、`ui-tui/src/app/createSlashHandler.ts`（C19）。
- `apps/docs/content/en/user-guide/features/vision.md`（MOVED，原 `website/docs/user-guide/features/vision.md` +1）：文档，不带标记。

**H. owner 新增文件与工程配置**
- `plugins/model-providers/damodel/`（C03）、`plugins/owner-extensions`（符号链接 → `../owner/owner-extensions`）：main 无，直接从 tag 取（`git checkout <tag> -- plugins/model-providers/damodel plugins/owner-extensions`）。
- `lefthook.yml`：v2 追加 `owner marker check`（`python3 owner/validation/check_owner_markers.py --staged`）；main 把 eslint 换成 oxlint。以 main 为底，**追加** owner marker check，不能丢。
- `ruff.toml`：main 自基点新增约 50 条规则（`S301`–`S701` bandit 全套等），且未排除 `owner/`；若 Phase 1 选择用 per-file-ignores 而不是改代码，改动落在这里 —— 属官方文件，须带 `[owner]` 标记并说明理由。
- `pyproject.toml`（C06 依赖）、`uv.lock`：以 main 为底，只补我方新增依赖，再用 `uv lock` 校验。

**I. 官方测试中的 owner 修改**
- 路径不变：`tests/conftest.py`、`tests/_fixtures/live_system_guard.py`、`tests/agent/*`、`tests/cron/*`、`tests/gateway/test_native_http_auth.py`、`tests/gateway/test_platform_adapter_i18n.py`、`tests/gateway/test_runtime_footer.py`、`tests/gateway/test_shutdown_forensics.py`、`tests/gateway/test_telegram_noise_filter.py`、`tests/hermes_cli/*`、`tests/tools/test_execute_code_approval_cluster.py`、`tests/tools/test_execute_code_local_session_approval.py`、`tests/tools/test_terminal_scope_multiplex.py`。
- MOVED：`tests/approval/test_clarify_gateway.py`、`tests/approval/test_command_guards.py`、`tests/approval/test_approval_cancelled_attribution.py`、`tests/approval/test_permanent_allowlist_live_reload.py`（原在 `tests/tools/`）。迁移后检查其中旧模块名导入（12-09 发现 rename 会把我方旧导入带进新路径）。
- DELETED：`tests/tools/test_mcp_trust_approval_scope.py`（C01 +5 −1）→ 断言改在 `tests/owner/` 覆盖，或确认上游删除原因后放弃。
- v2 新增的官方目录测试：`tests/_fixtures/sys_modules_restore.py`、`tests/gateway/test_stale_run_cancel.py`（O7）、`tests/hermes_cli/test_plugin_discovery_locked_timeout.py`（O3）、`tests/tools/test_remote_ssh_lifecycle_exemption.py`（C34）→ 直接带入并核对依赖路径；`tests/gateway/test_qqbot_ws_liveness.py` → 改到 `tests/owner/` 针对 qqbot 插件。
- 飞书官方测试（`tests/gateway/test_feishu.py`、`test_feishu_approval_buttons.py`、`test_feishu_ws_multiplex_isolation.py`）→ 随 A1 迁到 `tests/owner/`；`test_feishu_channel_prompts.py` 在 v2 已删除，不带入。

**Gate 3**：§3.0 结论已记录；每个分组提交后 `python3 owner/validation/check_owner_markers.py --staged` 通过；对应 `tests/owner/` 与受影响官方测试（小范围）相对 main 基线无新增失败；每条改动按 §3 第 9 条读代码逻辑确认落点（签名、调用顺序、数据流），不只凭测试绿灯。

### Phase 4 — Bug fix 处置与 locale 按键合并

> §4.1 中的「丢弃 / 退役」与「核对后决策」条目已在 **§3.0 预先裁决**；本节只做执行留痕（把结论与证据记回 §4.1 表），不再重新决定。Phase 3 已按裁决结果跳过对应 hunk。

#### 4.1 Bug fix 处置清单（2026-12-22 最终执行留痕，对照 `c3af30393f`）

| 处置 | 条目 | 最终结论与源码证据 |
|---|---|---|
| **已丢弃（官方已修 / 已替代）** | B40 飞书 webhook 上限 | **已丢弃**：插件 feishu 2.1.3 已内建 1 MB 体量与每 IP 60s 120 次限速，未重放 |
| | clarify 会话级包装（`3f98a72848`） | **已丢弃**：main `approval/clarify_gateway.py` 已用 `get_pending_for_session` + `attempt_text_response(clarify_id, …)`，owner 层无生产调用，Phase 2 D3 未带入 |
| | B11 审批历史 i18n | **已退役**：main `hermes_cli/approvals_suggest.py` 已改用英文内部结构化备注 `_USER_APPROVED_NOTE`（4 元组 `blocked_tool_result_payloads`），不受 C10 本地化影响，Phase 3 跳过对应 hunk |
| | O4 QQ WS 假死 | **已丢弃**：插件 qqbot 2.0.2 已内置 ACK 看门狗（`_last_ack_at` / `_ack_timeout_seconds` / `_force_reconnect`），Phase 2 A1-7 未带入 |
| | 飞书话题卡 99992402（`4e6269fe22`） | **已丢弃**：插件 feishu 发送链路已内建，Phase 2 A1 直接使用插件实现 |
| **核对后已落定** | O3 插件发现限时锁 | **已保留**：main `hermes_cli/plugins.py` / `plugins_activation.py` 仍为无超时 `RLock`，Phase 3 F 组保留 `_TimedLock`（`test_plugin_discovery_locked_timeout.py` 7/7 通过） |
| | O5 长周期配额墙 | **互补合并**：`agent/error_classifier.py` 保留 main `_LONG_QUOTA_WINDOW_PATTERNS` 同时合并我方 reset 时长判断（`test_error_classifier.py` 通过） |
| | C02 OAuth 过期池判断 | **互补保留**：`hermes_cli/model_switch_providers.py` 保留 main `_oauth_expiry` 同时保留我方静态过期与前缀判断（`test_model_cache_swr.py` 19/19 通过） |
| | B39 `terminal_scope` 的 `~` | **已定（DP2）**：接受 main hosted scope 不展开语义，不改 `terminal_backends/terminal_scope.py`；仅保留 `gateway/runtime_footer.py` 侧 `expanduser` |
| | B37 `_owner_import` 缓存 | **自然收口**：`owner/gateway/api_server_extensions.py`（不缓存瞬时 ImportError）与 Phase 2 A1 插件补丁层各自覆盖 |
| | B38 merge 后死代码 | **自然收口**：按新 main 源码重放，未带入任何旧死代码 |
| **已保留** | B15 QQ 重连重建 `_http_client` | Phase 2 A1-7 落于 `owner/patches/qqbot_adapter_patches.py`（幂等 fail-open） |
| | O6 投递账本 `platform_message_id` | Phase 3 B 组落于 `gateway/delivery_ledger.py` + `persistence/sqlite/gateway/_delivery_ledger.py` + `gateway/relay/obligation_replay.py`（`test_delivery_ledger.py` 49/49 通过） |
| | O7 `/stop` 孤儿轮次 `_cancel_stale_run` | Phase 3 D 组落于 `gateway/run_turn.py` / `run_turn_runner.py`（`test_stale_run_cancel.py` 6/6 通过） |
| | O8 / C08 DeepSeek BOS/EOS 剥离 | Phase 3 D 组落于 `gateway/platforms/base.py`（`test_telegram_noise_filter.py` 228/228 通过） |
| | B17 clarify stop sentinel / unknown id | Phase 2 D3 落于 `approval/clarify_gateway.py` + `tools/clarify_tool.py` + `owner/feishu/clarify_card.py` |
| | B39 footer `~` | Phase 3 D 组落于 `gateway/runtime_footer.py`（`test_runtime_footer.py` 31/31 通过） |
| | pause / queue_full / message_refused i18n | Phase 3 D 组在 main 新结构（`runtime_draining` / `QUEUE_FULL_REPLY`）上重接 `t()` |
| | C17 重定向误报 | Phase 3 C 组落于 `agent/tool_dispatch_helpers.py`（新 `_REDIRECT_OVERWRITE` 正则） |
| | H02 CLI 审批超时 | Phase 3 E 组落于 `approval/prompt.py` |

处置规则（沿用 12-09）：思路相同取上游并退役我方实现及配套测试；互补则合并两侧；我方独有则保留。不能只看符号存在，要确认上游路径没有被我方定制绕过。

#### 4.2 locale 按键合并（33 个文件）

- 文件：`locales/{af,ar,de,en,es,fr,ga,hu,it,ja,ko,pt,ru,tr,uk,zh-hant,zh}.yaml` 及对应 `*.tui.yaml`，共 33 个。
- 做法：以 main 版本为底，取 `git diff 45e9584556 v2-pre-main-replay-20261221 -- locales/<f>` 中**我方新增的 owner 键**加入；我方对上游已有键的改译按规范 locale 分工核对（新增 owner 键进 bundled `locales/en.yaml` + `locales/zh.yaml`，改上游已有键的译文走 `owner/config/locales/` overlay）。
- 语言规则：en / zh 真值；其余语言英文占位；zh-hant 繁体真译；新增行带 `[owner]` 标记。
- 上游若重命名或删除了我方引用的键，按 main 新键名重接。
- 验证：`scripts/run_tests.sh tests/agent/test_i18n.py`（键 / 占位符全语言一致性；小范围，按 §3 第 9 条只作辅助信号，仍须读合并逻辑核对键位与占位符）。

**Gate 4**：§4.1 每条有结论并记录证据；i18n 一致性测试通过；`git diff main -- locales` 只含新增 owner 键，main 的键无丢失。

### Phase 5 — 整体验证与收口

> 本节在**全部 Phase 完成、合并全部结束之后**执行，是唯一允许跑固化清单全量目录的阶段；但 §3 第 9 条同样适用：失败归因与通过结论都要落到代码逻辑，不能只看测试红绿。

**验证**（全部在集成支 worktree）：
```bash
python -m compileall -q .
scripts/run_tests.sh tests/owner/
scripts/run_tests.sh $(cat ~/worktrees/hermes-integrate-v2-baseline-suites.txt)   # 原样复用 Phase 0 固化的清单
python3 owner/validation/check_owner_markers.py --all
python3 owner/scripts/scan_gaps.py
```
- 与 Phase 0 记录的 main 基线失败集合做**差集**：新增失败 = 0 才算通过。两侧串行、同套件同顺序、同目录层级（12-09 比对纪律）；套件清单用 Phase 0 固化的那一份，不得临时增减。
- `scan_gaps` ERROR 不高于 v2 基线；悬空路径按新位置修正或登记 `owner/validation/scan_gaps_allowlist.txt`；同时清点该文件现有 27 条非注释项（路径迁移后必然出现过期项），过期项与新增项一并核对。
- `owner/config/upstream_sync.yaml` 已随 Phase 2 / Phase 3 更新，并核对其中登记路径在集成支上全部存在。
- 区分预存失败：v2 自身已知 `tests/approval/test_command_guards.py::TestCliPrompt::test_dangerous_command_deny`（`allow_permanent` 断言未同步）等，单独记录，不算新回归。
- 端到端（飞书 / QQ 真机冒烟）涉及现网，**只在用户同意后**进行。

**收口**（需用户拍板，**决策点 DP3**）：
- 方案甲：验证通过后用集成支替换 `v2`（旧 v2 保留于冻结 tag `v2-pre-main-replay-20261221`）。注意：本地 `v2` 与 `origin/v2`、`gitlab/v2` 会分叉，后续推送需 `--force-with-lease`（不自动执行）；冻结 tag 指向 `7e480bcf59` 已包含本设计文档，替换后文档不丢。
- 方案乙：把集成支合回 `v2`。注意合回若产生 merge commit，Check 8 基线问题需提前评估。
- 任何 push（origin / gitlab）、tag 推送、部署都不自动执行。

**Gate 5**：上述验证全部通过并留有输出记录；`scan_gaps_allowlist.txt` 与 `upstream_sync.yaml` 已清点更新；用户决定收口方式。

## 5. 提交与登记约定

- 前缀：`feat(owner):`、`fix(owner):`、`docs(owner):`、`test(owner):`、`chore(owner):`、`fix(<官方模块>):`、`refactor(<官方模块>):`；`fix(v2):` 冻结不用。
- 按层 / 按功能块分提交，便于回退与审查。
- 行为变更登记到 `owner/docs/owner改动清单-todo.md` 已有条目（D1/D2/D3、A1、各 B/O/C 条目），按功能点写子点；纯文档提交不进清单。
- 清单中失效路径引用（§「合并后将失效的路径引用」）在收口时统一更新。

## 6. 进度记录

> 详细断点见 §0.1（权威位置：集成支 worktree 的 `owner/docs/design/sync-main-v2-replay/plan.md`）。

| Phase / 项 | 状态 | 提交（集成支） | 验证 / 备注 |
|---|---|---|---|
| 0 冻结与集成支 | 完成 | tag `v2-pre-main-replay-20261221` → `be7d36d4d4` | 合并模拟 75 冲突与 §2 吻合；基线 16 节点（15 `home_io_guard` + 1）；套件清单 25 文件；日志 `~/worktrees/hermes-integrate-v2-baseline.log` |
| 1 owner 整包 + D2 | 完成 | `2e513a4703` | 277 文件 + plan.md；D2 18 文件；4 处 COMPAT_ONLY 迁移（`hermes_state`→persistence reader、`model_tools._run_async`→`tools.context`）；ruff 83 自动 + 7 手工；compileall/ruff/shims 通过；未跑测试 |
| 2 · Gate 2.0 + A1-0 | 完成 | `eb55d8a616` | 隔离 home `~/worktrees/hermes-integrate-v2-poc-home`；锁定 sha 插件装好并可加载；挂法 PoC 通过（机制 A 推荐 / B 可行）；DP1 落点已登记 |
| 2 · A1-2 | 完成 | `6fd4d27b8b` | `owner/plugin_bridge.py`；owner 运行时旧路径改接插件；7 处 `Platform.FEISHU` 替换；有插件/无插件/15 模块 import 动态核对通过 |
| 2 · A1-3 | 完成 | `175215ba27` | `owner/feishu/adapter_patches.py`：merge_forward 换 owner 渲染 + `_expand_merge_forward_text`；WS 守卫五件套运行期包装；动态核对 + 幂等通过 |
| 2 · A1-4 | 完成 | `c41c0ba0f3` | `owner/feishu/owner_cards_mixin.py`（14 成员）；`OwnerFeishuAdapter` MRO 正确；12 类回调路由实测；bot menu 代理注册；DP1 `_resolve_channel_prompt→None` |
| 2 · A1-5 | 完成 | `6926c4b3bd` | `send` auto-card、plain fallback、early-typing；`owner/patches/gateway_turn_hooks.py`（progress bubble 标记 / turn-end auto-card / Base 投递门控，延迟应用幂等）；动态核对通过 |
| 2 · A1-6 | 完成 | 本批次 | 确认集成支无 in-tree 飞书/QQ 副本与 `tools/feishu_doc_tool.py`；核对 `left_core_migration`（fail-soft + 退避重试，预装插件时不联网），无需改核心代码，固化离线预装清单 |
| 2 · A1-7 | 完成 | 本批次 | 新增 `owner/patches/qqbot_adapter_patches.py`（B15 重连前重建 `_http_client`，幂等 fail-open），接入 `owner-extensions`；O4 按 DP5 丢弃 |
| 2 · Clarify 方案 B | 完成 | 本批次 | `OwnerCardsMixin` 补挂 `send_clarify`/`retire_clarify_card`/`_handle_clarify_card_action`（`multi_select` 回落插件）；`clarify_card.py` 补齐 `cards.validate_card_action` 兼容、`clarify_refusal` 发起人鉴权、非阻塞 SDK `im.v1.message.patch` |
| 2 · A1-8 | 完成 | 本批次 | `test_feishu_ws_reconnect_guard.py` 改运行期断言；`test_c12_feishu_doc_tool_thin.py` 改纯上游插件字面断言；新增 `tests/owner/test_a1_plugin_patches.py`；更新 `owner/config/upstream_sync.yaml` |
| 2 · D3 shim 迁移 | 完成 | 本批次 | `approval/gate.py`（C01/C09 6 处薄挂点）+ `approval/clarify_gateway.py`（B17 2 处，丢弃会话级包装）；`terminal_backends/terminal_scope.py` 按 DP2 不改；3 个旧 shim 与 main 字面一致 |
| 3.0 丢弃/退役项预裁决 | 完成 | 本批次 | DP2 / DP5 与 §4.1 全部条目已带源码证据拍板 |
| 3 官方薄挂点重放 | 完成 | `5117db1ad0` + `8dc80e3227` + `0153a9aa10` + `08f53c0dcc` | 第一批（H/A/B）、第二批-上（C/E/F）、第二批-下（D 含 `api_server_extensions.py` 抽离）、第三批（G 组 Agent/其他平台/cron/pm/TUI/TS/docs + I 组官方测试适配与 4 个新增测试）；全组 Check 8 / ruff / oxlint / move shims 通过 |
| 4 bug fix 处置 + locale | 完成 | `e681ed633b` | §4.1 全表留痕；33 个 `locales/*.yaml` 用 `ruamel.yaml` round-trip 三方按键合并（保留 main 全部键，+2163 新增键、2734 键值对齐、51 处 `/reload mcp`+`💡` 自动合并）；`test_i18n` / `test_file_tools_guard_text_i18n` / `test_b17_feishu_clarify_timeout_stop` 68/68 通过 |
| 5 整体验证与收口 | 验证完成（**待拍板 DP3/DP4**） | 本批次 | `compileall` OK；`check_owner_markers --all` 157/157 OK；`scan_gaps` ERROR=0；`upstream_sync.yaml` 10/10 路径存在；`tests/owner/` **83 文件 1075/1075 全绿（0 failed, 2 skipped）**；25 文件基线套件同环境差集 **新增回归 = 0**（仅 16 原基线 + 1 已登记预存失败 `test_dangerous_command_deny`）；补齐 `owner/yaml_compat.py`、C05 `send_only`、C25 `edit_rotate`、飞书审批结算卡 locale 兜底 |

## 7. 风险与未验证项

- 文本可落但语义变化：上游签名、调用顺序变化导致挂点失效，compileall 与 collect 发现不了；**测试也不可尽信**（环境 / 依赖 / fixture 异常会造成假红假绿），判定靠读代码逻辑 + 小范围测试交叉验证（§3 第 9 条）。
- 插件自动更新默认开启：插件升级可能使 patch 失效，收口后需把「插件版本 → patch 重放」纳入同步检查。
- `hermes_cli/left_core_migration/` 在 A1 下的行为未在本文复核；已列为 A1-6 的显式核对项，需覆盖老 home 迁移、安装触发条件与离线失败路径。
- 本文清单基于 2026-12-21 的 `c3af30393f` / 冻结 tag `7e480bcf59`（其内容相对 `c401cef87d` 仅多本计划文档提交）；基点变化需增量复核。
- §2 的「75 冲突文件 / 210 块 / 8 个 modify-delete」未做只读试合并复核；Phase 0 前用 `git merge-tree` 复算一次。
- 12-09 草案提到的同步流水线阈值（`max_commits_threshold: 100`）对大规模追赶不适用，属后续议题，不在本计划范围。

## 8. 不做的事

- 不部署、不改 node010、不对外发消息。
- 不自动合并、不 push、不向上游提 PR。
- 不回填 in-tree 飞书 / QQ（A2 已被否决）。
- 不重放已拍板不做的条目（C07 延后、B12 暂不实施、C11-diff、C12-memory-approval、C18、C20–C22、C23 整包迁仓等，以清单 §「明确不做 / 已退役」为准）。

## 9. 待用户拍板的决策点

| 编号 | 决策 | 建议 |
|---|---|---|
| DP0 | 同意执行 Phase 0（打 tag `v2-pre-main-replay-20261221` 于 `7e480bcf59`、建 worktree `~/worktrees/hermes-integrate-v2` 与集成支 `integrate/v2-on-main`） | 开工前确认 |
| DP1 | 插件自带的飞书 `channel_prompts`：继续关闭，还是接受插件默认行为；若继续关闭，同时定关闭落点 | **已定（2026-12-21）：维持关闭**；落点为运行时 patch `FeishuAdapter._resolve_channel_prompt` 返回 `None`（PoC 已验证） |
| DP2 | B39 `terminal_scope` 的 `~`：保留 v2 展开（本地 / 容器展开、ssh 远端保留），还是接受 main 的不展开语义，仅靠 footer 侧 `expanduser` | **已定（2026-12-21）：接受 main 不展开语义**，不改 `terminal_backends/terminal_scope.py`，仅保留 `gateway/runtime_footer.py` 侧 `expanduser` |
| DP3 | 收口方式：集成支替换 `v2`，还是合回 `v2` | 验证通过后再定 |
| DP4 | 是否把内网 `gitlab/main` 从 `3ba2b0787e` 快进到 `c3af30393f` | 与本次重放独立，用户决定 |
| DP5 | B11、O4、clarify 会话级包装、飞书 99992402 等是否按 §4.1 退役/丢弃 | **已定（2026-12-21）**：丢弃 B40 / 99992402 / clarify 会话级包装 / O4，退役 B11；保留 O3 / O5 互补 / C02 OAuth 静态过期互补 |
