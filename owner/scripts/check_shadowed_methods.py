#!/usr/bin/env python3
"""[owner] 审计：子类方法是否覆盖了仓库内基类/混入的同名方法。

背景：fork 里"整段复制官方方法再改"的补丁，一旦上游把该方法拆进 mixin 或重写，
我们的副本会静默遮住上游实现（飞书 reaction 准入、澄清卡、审批授权链都是这么丢的）。

用法：
    python owner/scripts/check_shadowed_methods.py            # 全量扫描
    python owner/scripts/check_shadowed_methods.py --git      # 只报 [owner] 文件里的命中（CI 用）

退出码：--git 模式下有命中则 1，否则 0。
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCAN_ROOTS = ("agent", "gateway", "tools", "hermes_cli", "plugins", "persistence", "pm", "cron", "owner")
SKIP_PARTS = {"tests", "node_modules", ".venv", "venv", "plugin-catalog", "website", "contributors", "apps", "__pycache__"}


def _iter_py() -> list[Path]:
    out: list[Path] = []
    for root in SCAN_ROOTS:
        base = REPO / root
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if SKIP_PARTS & set(path.parts):
                continue
            out.append(path)
    return out


def _classes(paths: list[Path]) -> dict[tuple[str, str], dict]:
    table: dict[tuple[str, str], dict] = {}
    for path in paths:
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except Exception:
            continue
        marked = "[owner]" in source
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            methods = {
                item.name: (item.lineno, (item.end_lineno or item.lineno), ast.get_source_segment(source, item) or "")
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            if not methods:
                continue
            table[(str(path.relative_to(REPO)), node.name)] = {
                "bases": [ast.unparse(b) for b in node.bases],
                "methods": methods,
                "owner": marked,
            }
    return table


def _simple_base(expr: str) -> str:
    """``cards.ValidateMixin`` / ``ValidateMixin[T]`` → ``ValidateMixin``."""
    name = expr.split("[", 1)[0]
    return name.rsplit(".", 1)[-1].strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--git", action="store_true", help="只报 [owner] 文件的命中，命中即退出 1")
    parser.add_argument("--vs", metavar="REF", help="与指定上游提交比较：报告我们改写/替换了上游同名方法的点")
    args = parser.parse_args()

    if args.vs:
        return _report_vs(args.vs, stop_on_hit=args.git)

    table = _classes(_iter_py())
    by_name: dict[str, list[tuple[str, str]]] = {}
    for key in table:
        by_name.setdefault(key[1], []).append(key)

    # 只有"上游实现较厚 + 我们不调 super() + 体量接近"才算复制式覆盖；
    # connect/send/__init__ 这类正常重写、或薄薄一层包装（调 super 或转调 owner 模块）不算。
    IGNORE = {"__init__", "__post_init__", "setup"}
    findings: list[tuple[str, str, int, str, str, int, int, int]] = []
    for (path, cls), info in table.items():
        own = info["methods"]
        for base_expr in info["bases"]:
            for key in by_name.get(_simple_base(base_expr), ()):
                if key == (path, cls):
                    continue
                for method, (line, end, src) in table[key]["methods"].items():
                    if method not in own or method in IGNORE or method.startswith("__"):
                        continue
                    cline, cend, csrc = own[method]
                    base_lines = end - line
                    child_lines = cend - cline
                    if base_lines < 20 or child_lines < 20:
                        continue
                    if f"super().{method}" in csrc or f"super().{method}(" in csrc:
                        continue
                    if child_lines < base_lines * 0.6:
                        continue
                    findings.append((path, cls, method, key[0], key[1], line, base_lines, child_lines))

    if args.git:
        def _marked(f) -> bool:
            entry = table[(f[0], f[1])]["methods"].get(f[2])
            src = entry[2] if entry and len(entry) > 2 else ""
            return "[owner]" in src

        findings = [f for f in findings if _marked(f)]

    if not findings:
        print("OK: 未发现子类覆盖仓库内基类同名方法")
        return 0

    print(f"发现 {len(findings)} 处子类覆盖基类同名方法（fork 副本可能遮住上游实现）：\n")
    current = None
    for path, cls, method, bpath, bcls, bline, base_lines, child_lines in sorted(findings):
        if (path, cls) != current:
            current = (path, cls)
            print(f"{path}::{cls}")
        print(f"    {cls}.{method}  ←  {bpath}::{bcls}:{bline}"
              f"   (基类 {base_lines} 行 / 副本 {child_lines} 行，未调 super)")
    if args.git:
        print("\n修复方向：删除副本改由基类实现，或只保留单点 [owner] 钩子 + super() 调用。")
        return 1
    return 0




def _git_show(ref: str, path: str) -> str | None:
    try:
        return subprocess.run(["git", "show", f"{ref}:{path}"], cwd=REPO, capture_output=True, text=True,
                              timeout=20, check=False).stdout or None
    except Exception:
        return None


def _classes_from_source(path: str, source: str) -> dict[tuple[str, str], dict]:
    table: dict[tuple[str, str], dict] = {}
    try:
        tree = ast.parse(source)
    except Exception:
        return table
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        methods = {
            item.name: (item.lineno, ast.get_source_segment(source, item) or "")
            for item in node.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        if methods:
            table[(path, node.name)] = methods
    return table


def _norm(src: str) -> str:
    return "\n".join(line.strip() for line in src.strip().splitlines() if line.strip())


def _report_vs(ref: str, *, stop_on_hit: bool) -> int:
    """我们与上游同文件同名方法体不同 → 我们替换掉了上游实现（整段复制式补丁的痕迹）。"""
    ours = _classes(_iter_py())
    rows: list[tuple[str, str, str, str, bool]] = []
    for (path, cls), info in ours.items():
        upstream_src = _git_show(ref, path)
        if upstream_src is None:
            continue
        theirs = _classes_from_source(path, upstream_src).get((path, cls))
        if not theirs:
            continue
        for method, entry in info["methods"].items():
            src = entry[2] if len(entry) > 2 else entry[1]
            if method not in theirs:
                continue
            t_src = theirs[method][1]
            if _norm(src) == _norm(t_src):
                continue
            rows.append((path, cls, method, f"{theirs[method][1].count(chr(10))} 行", "super()" in src))

    if not rows:
        print(f"OK: 与 {ref} 相比没有改写上游同名方法")
        return 0
    print(f"与 {ref} 相比，有 {len(rows)} 处方法体被改写（方法级替换，升级时会丢上游对该方法的改动）：\n")
    current = None
    for path, cls, method, size, calls_super in sorted(rows):
        if (path, cls) != current:
            current = (path, cls)
            print(f"{path}::{cls}")
        tail = "（调 super 后追加）" if calls_super else "（整段替换）"
        print(f"    {cls}.{method}  上游 {size} {tail}")
    if stop_on_hit:
        print("\n处置建议：整段替换的改成 super() 包装或单点钩子；确有必要的登记到 owner/docs 例外清单。")
        return 1
    return 0

def _method_of(path: str, line: int) -> str:
    try:
        tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    except Exception:
        return "?"
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno == line:
            return node.name
    return "?"


if __name__ == "__main__":
    sys.exit(main())
