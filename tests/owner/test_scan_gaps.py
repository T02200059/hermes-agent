"""scan_gaps: v2 缺口扫描器的判定逻辑回归。

关键回归点（都是首版踩过的误报形态）：
- 绝对路径（/Users/.../hermes-agent/owner/...）不得从中间段开始被误判
- module.function 点式记法、概念性目录段（全大写 / 非 ASCII）不判
- 命名空间包（无 __init__.py 的目录）是合法导入目标
- allowlist 按文件+内容匹配（行号不参与，编辑后不失效）
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from owner.scripts import scan_gaps as sg


# ---------------------------------------------------------------------------
# A. 悬空路径引用
# ---------------------------------------------------------------------------
def _tmp_repo(tmp_path: Path) -> Path:
    (tmp_path / "owner" / "docs").mkdir(parents=True)
    (tmp_path / "agent").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "owner" / "code.py").write_text("", encoding="utf-8")
    return tmp_path


def _doc(root: Path) -> Path:
    return root / "owner" / "docs" / "a.md"


def test_check_paths_flags_stale_reference(tmp_path):
    root = _tmp_repo(tmp_path)
    _doc(root).write_text(
        "见 `owner/gone/module/` 与 `owner/gone.py`。", encoding="utf-8"
    )
    findings = sg._check_paths(root, tmp_path)
    whats = {f["what"] for f in findings}
    assert "owner/gone/module/" in whats
    assert "owner/gone.py" in whats


def test_check_paths_accepts_existing_reference(tmp_path):
    root = _tmp_repo(tmp_path)
    (root / "owner" / "real").mkdir()
    _doc(root).write_text("见 `owner/real/`。", encoding="utf-8")
    assert sg._check_paths(root, tmp_path) == []


def test_check_paths_ignores_noise_shapes(tmp_path):
    root = _tmp_repo(tmp_path)
    _doc(root).write_text(
        "绝对路径 /Users/x/.hermes/hermes-agent/owner/docs/list.md 不判；\n"
        "点式记法 owner/stream_guard.snapshot 不判；\n"
        "概念目录 gateway/ACP/ 与 gateway/飞书/QQ/ 不判；\n"
        "裸模块名 gateway/run 不判；glob owner/scripts/* 不判。\n",
        encoding="utf-8",
    )
    assert sg._check_paths(root, tmp_path) == []


def test_check_paths_second_root_resolution(tmp_path):
    """HERMES_HOME 侧目录（plans/ 等）在第二根下存在即可解析。"""
    root = _tmp_repo(tmp_path)
    home = tmp_path / "home"
    (home / "plans").mkdir(parents=True)
    (home / "plans" / "2026-09-17_x.md").write_text("plan\n", encoding="utf-8")
    (root / "owner" / "code.py").write_text(
        "text = \"计划在 `plans/2026-09-17_x.md`。\"\n", encoding="utf-8"
    )
    assert sg._check_paths(root, home) == []


# ---------------------------------------------------------------------------
# B. 死导入分支
# ---------------------------------------------------------------------------
def test_check_dead_imports_namespace_package_ok(tmp_path):
    root = _tmp_repo(tmp_path)
    (root / "owner" / "scripts").mkdir()
    (root / "owner" / "mod.py").write_text("", encoding="utf-8")
    (root / "owner" / "pkg").mkdir()
    (root / "owner" / "use.py").write_text(
        "from owner.scripts import x\nfrom owner.mod import y\n"
        "from owner.pkg import z\n",
        encoding="utf-8",
    )
    assert sg._check_dead_imports(root) == []


def test_check_dead_imports_flags_missing_module(tmp_path):
    root = _tmp_repo(tmp_path)
    (root / "owner" / "use.py").write_text(
        "try:\n    from owner.diff_card.feishu import h\nexcept Exception:\n    h = None\n",
        encoding="utf-8",
    )
    findings = sg._check_dead_imports(root)
    assert [f["what"] for f in findings] == ["owner.diff_card.feishu"]


# ---------------------------------------------------------------------------
# C. seam 在位（对真实仓库断言——seam 丢失即守卫链路静默降级）
# ---------------------------------------------------------------------------
def test_check_seams_on_real_repo_clean():
    assert sg._check_seams(sg.REPO_ROOT) == []


def test_check_seams_flags_missing_seam(tmp_path):
    root = _tmp_repo(tmp_path)
    (root / "agent" / "x.py").write_text("pass\n", encoding="utf-8")
    findings = sg._check_seams(root)
    assert findings  # 缺文件/缺子串都要报
    assert all(f["severity"] == "ERROR" for f in findings)


# ---------------------------------------------------------------------------
# D. profile overlay
# ---------------------------------------------------------------------------
def test_check_profiles_missing_and_broken(tmp_path):
    home = tmp_path / "home"
    good = home / "profiles" / "good"
    missing = home / "profiles" / "missing"
    broken = home / "profiles" / "broken"
    good.mkdir(parents=True)
    missing.mkdir(parents=True)
    broken.mkdir(parents=True)
    (good / "overlay.yaml").write_text("owner: {}\n", encoding="utf-8")
    (broken / "overlay.yaml").symlink_to(tmp_path / "nope.yaml")
    findings = sg._check_profiles(home)
    wheres = {f["where"] for f in findings}
    assert "profiles/missing/overlay.yaml" in wheres
    assert "profiles/broken/overlay.yaml" in wheres
    assert "profiles/good/overlay.yaml" not in wheres


# ---------------------------------------------------------------------------
# allowlist 匹配（行号不参与）
# ---------------------------------------------------------------------------
def test_apply_allowlist_strips_lineno():
    findings = [
        {"check": "A", "severity": "ERROR", "where": "owner/a.py:202",
         "what": "owner/gone/", "hint": ""},
    ]
    kept, suppressed = sg._apply_allowlist(
        findings, ["owner/a.py|owner/gone/"]
    )
    assert kept == [] and suppressed == 1
    # 行号漂移后仍匹配
    findings[0]["where"] = "owner/a.py:999"
    kept, suppressed = sg._apply_allowlist(
        findings, ["owner/a.py|owner/gone/"]
    )
    assert kept == [] and suppressed == 1
