#!/usr/bin/env python3
"""[owner] v2 缺口扫描（pre-merge / 定期健康检查）。

背景
----
2026-12-02 一次试运行 merge 暴露出多类「已实现功能的疏漏/残缺」：
文档里指向已迁移代码的旧路径、测试对新增实例属性的陈旧构造、
profile 缺 overlay 导致 owner 层静默失效、指向不存在模块的死分支、
关键 seam 缺失会让插件静默 fail-open。其中除「测试基线」已有
``check-merge-residue.sh`` 覆盖外，其余均可静态扫描——本脚本就是它们。

五类检查
--------
A. **悬空路径引用**：owner 文档/注释/测试中引用的仓库相对路径
   （owner/... agent/... gateway/... 等）实际不存在。会抓到 2026-12-02
   的 9 处 owner-extensions 旧路径一类问题。
B. **死导入分支**：``from owner.X import`` 指向不存在的模块（含 try 内的
   fail-open 导入）。会抓到 card_action.py 的 owner.diff_card 死分支一类。
C. **关键 seam 在位**：C14 守卫链路的落点逐项核验（turn_finalizer C1/C2、
   stream_delivery 停止阀、owner-extensions 注册新位置、plugin.yaml 钩子、
   P3 卡片桥接）。**可直接拷到 node010 仓库里跑**，覆盖 C05b 切流前置
   验证的本地侧——seam 缺失即 guard 静默降级为纯观察。
D. **profile overlay**：``$HERMES_HOME/profiles/*/overlay.yaml`` 缺失 =
   该 profile 完全忽略 owner 定制层（2026-12-02 排查过的静默失效根因）。
E. **关键脚本未入库**：owner/scripts、owner/validation 下的未跟踪文件
   （check-merge-residue.sh 这类防线脚本只存在本机，工作区一丢就没了）。
   2026-12-03 用户拍板「临时脚本先不管」——默认不跑，`--untracked` 显式开启。

用法
----
    python owner/scripts/scan_gaps.py            # 全部检查
    python owner/scripts/scan_gaps.py --seams    # 只跑 C（可远程跑）
    python owner/scripts/scan_gaps.py --paths    # 只跑 A
    python owner/scripts/scan_gaps.py --json     # 机器可读输出

退出码：0 = 无 ERROR 级发现；1 = 有；2 = 环境/参数错误。
允许的已知项登记在 ``owner/validation/scan_gaps_allowlist.txt``
（每行一条精确匹配的发现文本前缀，带 # 注释说明理由）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
ALLOWLIST = REPO_ROOT / "owner" / "validation" / "scan_gaps_allowlist.txt"

# ─── A. 悬空路径引用 ────────────────────────────────────────────────────────
# 仓库顶层目录（相对路径解析的第一优先级；第二优先级 HERMES_HOME，覆盖
# plans/、profiles/ 这类工作区侧目录）。
_REPO_TOPS = (
    "owner", "agent", "gateway", "plugins", "hermes_cli", "pm", "tools",
    "tests", "tui_gateway", "persistence", "cron", "apps", "scripts",
    "session_rules", "website", "optional-skills", "profiles", "plans",
)
# 只扫这些位置：owner 文档 + owner 源码 + owner 测试（官方树注释中的路径
# 属上游内容，不扫——owner 定制的落点声明基本都在 owner/ 与 tests/owner/）。
_SCAN_GLOBS = (
    "owner/docs/**/*.md",
    "owner/**/*.py",
    "tests/owner/**/*.py",
)
# 跳过：样本/历史叙述目录（保留旧路径是刻意的）、生成物、venv
_SKIP_PARTS = ("/samples/", "/__pycache__/", "/.venv/", "/node_modules/")
# 路径样 token：已知顶层目录开头；段内不允许点（排除 module.function 记法）；
# 必须以已知扩展名或尾斜杠（目录引用）结尾——裸模块名（如 gateway/run）不判，
# 降低噪音；9 处历史残留（尾 / 或 .py/.md）全部仍可命中。
# 前瞻断言额外排除「-」：防止绝对路径（/Users/.../hermes-agent/owner/...）
# 从中间的 agent/owner 段开始被误当仓库相对路径。
_PATH_TOKEN = re.compile(
    r"(?<![\w./~-])(" + "|".join(_REPO_TOPS) + r")/[\w-]+(?:/[\w-]+)*"
    r"(?:\.(?:py|md|ya?ml|sh|txt|json|toml)|/)"
)

Findings = list  # list[dict]


def _check_paths(root: Path, home: Path) -> Findings:
    findings: Findings = []
    seen: set[str] = set()
    for pattern in _SCAN_GLOBS:
        for path in root.glob(pattern):
            try:
                sp = path.relative_to(root).as_posix()
            except ValueError:
                continue
            if any(part in sp for part in _SKIP_PARTS):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                for match in _PATH_TOKEN.finditer(line):
                    token = match.group(0)
                    if token in seen or "*" in token:
                        continue
                    # token 紧跟 *（glob 前缀，如 owner/scripts/*）不判
                    if match.end() < len(line) and line[match.end()] == "*":
                        continue
                    # 概念性写法降噪：目录段（含尾斜杠 token 的末段）含非 ASCII
                    # （如 gateway/飞书/QQ/）或全大写（如 gateway/ACP/）跳过
                    is_dir_ref = token.endswith("/")
                    segs = token.strip("/").split("/")
                    middle = segs[:-1] if not is_dir_ref else segs
                    if any(not seg.isascii() or seg.isupper() for seg in middle):
                        continue
                    seen.add(token)
                    if (root / token).exists() or (home / token).exists():
                        continue
                    findings.append({
                        "check": "A 悬空路径引用",
                        "severity": "ERROR",
                        "where": f"{sp}:{lineno}",
                        "what": token,
                        "hint": "路径不存在（代码迁移后文档/引用未跟随？历史叙述请登记 allowlist）",
                    })
    return findings


# ─── B. 死导入分支 ──────────────────────────────────────────────────────────
_OWNER_IMPORT = re.compile(r"^\s*(?:from (owner\.[\w.]+) import|import (owner\.[\w.]+))")
_SCAN_IMPORT_GLOBS = ("owner/**/*.py", "plugins/**/*.py", "gateway/**/*.py", "tests/owner/**/*.py")


def _check_dead_imports(root: Path) -> Findings:
    findings: Findings = []
    seen: set[str] = set()
    for pattern in _SCAN_IMPORT_GLOBS:
        for path in root.glob(pattern):
            try:
                sp = path.relative_to(root).as_posix()
            except ValueError:
                continue
            if any(part in sp for part in _SKIP_PARTS):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                match = _OWNER_IMPORT.match(line)
                if not match:
                    continue
                module = match.group(1) or match.group(2)
                if module in seen:
                    continue
                seen.add(module)
                rel = module.replace(".", "/")
                # 命名空间包（PEP 420）无需 __init__.py —— 目录存在即可导入
                mod_path = root / (rel + ".py")
                mod_pkg = root / (rel + "/__init__.py")
                mod_dir = root / rel
                if mod_path.exists() or mod_pkg.exists() or mod_dir.is_dir():
                    continue
                findings.append({
                    "check": "B 死导入分支",
                    "severity": "ERROR",
                    "where": f"{sp}:{lineno}",
                    "what": module,
                    "hint": "owner 模块不存在——该导入分支永远走 except（死代码或笔误）",
                })
    return findings


# ─── C. 关键 seam 在位 ─────────────────────────────────────────────────────
# C14 守卫链路的落点表。node010 部署前置验证的本地侧 = 在目标机器的仓库
# 里跑 --seams 全绿。新增能力卡落点时在此追加一行。
SEAMS: list[tuple[str, str, str]] = [
    # (文件, 必须包含的子串, 说明)
    ("agent/turn_finalizer.py", "[owner] C14", "C1: 中断残文仍进入折叠"),
    ("agent/turn_api_call.py", "[owner] C14 C2", "C2: 早中断持久化前 transform"),
    ("agent/stream_delivery.py", "def _request_stream_stop", "流停止阀（P1 路线 B seam）"),
    ("owner/owner-extensions/__init__.py", "from owner.output_guard import", "guard 注册新位置"),
    ("owner/owner-extensions/__init__.py", "from owner.stream_guard import", "guard 注册新位置"),
    ("owner/owner-extensions/plugin.yaml", "on_stream_delta", "插件钩子声明"),
    ("owner/owner-extensions/plugin.yaml", "transform_llm_output", "插件钩子声明"),
    ("owner/stream_guard/__init__.py", "class DegenerateNotice", "P3 告警载荷"),
    ("owner/feishu/degenerate_card.py", "def try_degenerate_card_bridge", "P3 卡片桥接"),
    ("owner/feishu/card_action.py", "degenerate_retry", "P3 点击分派"),
    ("gateway/run_turn_progress.py", "try_degenerate_card_bridge", "P3 网关薄胶水"),
    ("owner/output_guard/__init__.py", "def register_hooks", "output_guard 注册入口"),
    ("owner/stream_guard/__init__.py", "def register_hooks", "stream_guard 注册入口"),
    # v2→v3 关键功能与运行期补丁 seam（防止外置插件/重放时静默丢挂）
    ("owner/feishu/doc_tool.py", "entry.handler = handle_feishu_doc_read", "C12-doc-ocr: feishu_doc_read handler 覆写"),
    ("owner/feishu/owner_cards_mixin.py", "check_image_size", "C12-upload-guard: 图片上传超限护栏"),
    ("owner/feishu/owner_cards_mixin.py", "check_file_size", "C12-upload-guard: 文件上传超限护栏"),
    ("owner/feishu/owner_cards_mixin.py", "def _get_cached_sender_name", "C04: FeishuUserStore 中文名缓存读取"),
    ("owner/feishu/owner_cards_mixin.py", "def _resolve_sender_name_from_api", "C04: FeishuUserStore 中文名 API 解析"),
    ("owner/feishu/owner_cards_mixin.py", "def _handle_approval_card_action", "C04/C13: 审批卡重复点击 toast 与中文名"),
    ("owner/feishu/owner_cards_mixin.py", "def _send_exec_approval_prompt", "C13: 审批卡命令说明与名称预热"),
    ("owner/patches/gateway_turn_hooks.py", "def apply_progress_explainer_glue", "C13: progress_explainer 运行期 install/stop"),
    ("owner/explainers/english/hook.py", "def _route_for_session_id", "C13: english_explainer session_id 路由兜底"),
    ("owner/patches/openviking_owner_recall_patch.py", "def _install_deferred_dedup_hook", "C15: OpenViking 延迟加载 peer-mirror 去重"),
    ("gateway/run.py", '"owner_provider_name": runtime.get("owner_provider_name")', "C02: Gateway 主链路归因透传"),
    ("gateway/run_turn.py", "localize_activity_desc", "C10/C13: 长运行心跳活动文案中文化"),
]


def _check_seams(root: Path) -> Findings:
    findings: Findings = []
    for rel, needle, desc in SEAMS:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except FileNotFoundError:
            findings.append({
                "check": "C seam 在位", "severity": "ERROR", "where": rel,
                "what": f"文件缺失（{desc}）",
                "hint": "seam 文件不存在——guard 将静默 fail-open 为纯观察",
            })
            continue
        except Exception:
            continue
        if needle not in text:
            findings.append({
                "check": "C seam 在位", "severity": "ERROR", "where": rel,
                "what": f"未找到「{needle}」（{desc}）",
                "hint": "seam 丢失——升级/回滚把定制剥掉时的典型形态",
            })
    return findings


# ─── D. profile overlay ─────────────────────────────────────────────────────
def _check_profiles(home: Path) -> Findings:
    findings: Findings = []
    profiles_dir = home / "profiles"
    if not profiles_dir.is_dir():
        return findings
    for prof in sorted(profiles_dir.iterdir()):
        if not prof.is_dir() or prof.name.startswith("."):
            continue
        overlay = prof / "overlay.yaml"
        rel = f"profiles/{prof.name}/overlay.yaml"
        if not overlay.exists():
            findings.append({
                "check": "D profile overlay", "severity": "ERROR",
                "where": rel,
                "what": "缺失",
                "hint": "该 profile 会完全忽略 owner 定制层（load_owner_config 静默返回 {}）",
            })
        elif overlay.is_symlink() and not overlay.resolve().exists():
            findings.append({
                "check": "D profile overlay", "severity": "ERROR",
                "where": rel,
                "what": f"断链 → {os.readlink(overlay)}",
                "hint": "软链目标不存在，owner 层同样静默失效",
            })
    return findings


# ─── E. 关键脚本未入库 ─────────────────────────────────────────────────────
def _check_untracked(root: Path) -> Findings:
    findings: Findings = []
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain", "--", "owner/scripts", "owner/validation"],
            cwd=root, capture_output=True, text=True, timeout=30, check=False,
        ).stdout
    except Exception:
        return findings
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("?? "):
            findings.append({
                "check": "E 脚本未入库", "severity": "INFO",
                "where": line[3:].strip(),
                "what": "未跟踪",
                "hint": "防线脚本只存在本机——建议入库或明确放弃",
            })
    return findings


# ─── 汇总 ──────────────────────────────────────────────────────────────────
def _load_allowlist() -> list[str]:
    try:
        lines = ALLOWLIST.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    return [ln.split("#", 1)[0].strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def _apply_allowlist(findings: Findings, allow: list[str]) -> tuple[Findings, int]:
    kept: Findings = []
    suppressed = 0
    for f in findings:
        # key 去行号（where 形如 "path.py:123"）——行号随编辑漂移，按文件+内容匹配
        file_part = str(f["where"]).rsplit(":", 1)[0] if ":" in str(f["where"]) else str(f["where"])
        key = f"{file_part}|{f['what']}"
        if any(key.startswith(a) or f["what"].startswith(a) for a in allow):
            suppressed += 1
            continue
        kept.append(f)
    return kept, suppressed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v2 缺口扫描（pre-merge / 定期健康检查）")
    parser.add_argument("--paths", action="store_true", help="只跑 A 悬空路径引用")
    parser.add_argument("--imports", action="store_true", help="只跑 B 死导入分支")
    parser.add_argument("--seams", action="store_true", help="只跑 C seam 在位（可远程跑）")
    parser.add_argument("--profiles", action="store_true", help="只跑 D profile overlay")
    parser.add_argument("--untracked", action="store_true", help="跑 E 未入库脚本（默认不跑：用户拍板临时脚本先不管）")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    args = parser.parse_args(argv)

    selected = args.paths or args.imports or args.seams or args.profiles or args.untracked
    checks: list[tuple[str, object]] = []
    if not selected or args.paths:
        checks.append(("A", lambda: _check_paths(REPO_ROOT, HERMES_HOME)))
    if not selected or args.imports:
        checks.append(("B", lambda: _check_dead_imports(REPO_ROOT)))
    if not selected or args.seams:
        checks.append(("C", lambda: _check_seams(REPO_ROOT)))
    if not selected or args.profiles:
        checks.append(("D", lambda: _check_profiles(HERMES_HOME)))
    # E 默认不跑（用户拍板 2026-12-03），--untracked 显式开启
    if args.untracked:
        checks.append(("E", lambda: _check_untracked(REPO_ROOT)))

    all_findings: Findings = []
    for _key, fn in checks:
        try:
            all_findings.extend(fn())
        except Exception as exc:
            all_findings.append({
                "check": "运行错误", "severity": "ERROR", "where": _key,
                "what": str(exc), "hint": "检查器自身异常（fail-loud，请修脚本）",
            })

    allow = _load_allowlist()
    all_findings, suppressed = _apply_allowlist(all_findings, allow)

    if args.json:
        print(json.dumps({"repo": str(REPO_ROOT), "findings": all_findings,
                          "suppressed": suppressed}, ensure_ascii=False, indent=1))
    else:
        errors = [f for f in all_findings if f["severity"] == "ERROR"]
        infos = [f for f in all_findings if f["severity"] != "ERROR"]
        print(f"[scan-gaps] repo={REPO_ROOT}")
        for f in errors:
            print(f"  ✗ [{f['check']}] {f['where']}  {f['what']}")
            print(f"      {f['hint']}")
        for f in infos:
            print(f"  · [{f['check']}] {f['where']}  {f['what']}")
        print(f"[scan-gaps] ERROR={len(errors)} INFO={len(infos)} allowlist-suppressed={suppressed}")

    has_error = any(f["severity"] == "ERROR" for f in all_findings)
    return 1 if has_error else 0


if __name__ == "__main__":
    sys.exit(main())
