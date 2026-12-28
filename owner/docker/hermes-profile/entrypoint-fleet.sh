#!/bin/bash
set -e

# --- SQLite >= 3.51.3 WAL-reset bug fix (pre-baked in image; idempotent fallback) ---
if [ -f /usr/local/lib/libsqlite3.so.3.53.4 ] && [ ! -L /usr/local/lib/libsqlite3.so.0 ]; then
    ln -sf libsqlite3.so.3.53.4 /usr/local/lib/libsqlite3.so.0
    ln -sf libsqlite3.so.3.53.4 /usr/local/lib/libsqlite3.so
    echo '/usr/local/lib' > /etc/ld.so.conf.d/000-sqlite-fixed.conf
    ldconfig
fi
python3 -c "import sqlite3; v=sqlite3.sqlite_version_info; print(f'[entrypoint] SQLite {sqlite3.sqlite_version}'); exit(1) if v < (3,51,3) else None"

# 把 profile 内 tools/installs 换成指向 Hub 共用树的符号链接，
# 这样 facts.json 里的绝对路径与 HERMES_HOME 解析后是同一前缀，不会被当成「环境在 install 之外」而触发 pm repair。
share_tree() {
    local link="$1"
    local target="$2"
    local bak="${link}.profile-local"
    if [ ! -e "$target" ]; then
        echo "[entrypoint] missing shared $target" >&2
        exit 1
    fi
    if [ -L "$link" ]; then
        local cur
        cur=$(readlink "$link")
        if [ "$cur" = "$target" ]; then
            echo "[entrypoint] $link already -> $target"
            return 0
        fi
        echo "[entrypoint] replacing symlink $link ($cur -> $target)"
        rm -f "$link"
        ln -s "$target" "$link"
        return 0
    fi
    if [ -e "$link" ]; then
        if [ -e "$bak" ]; then
            echo "[entrypoint] $bak already exists; refusing to move $link" >&2
            exit 1
        fi
        mv "$link" "$bak"
        echo "[entrypoint] moved $link -> $bak"
    fi
    ln -s "$target" "$link"
    echo "[entrypoint] linked $link -> $target"
}

share_tree "${HERMES_HOME}/tools" /data/hermes/tools
share_tree "${HERMES_HOME}/installs" /data/hermes/installs

# --- 动态导出共用 tools 工具链 PATH（Node 26 / npm / pnpm / uv / rg / ffmpeg / just / agent-browser） ---
unset VIRTUAL_ENV
if [ -f /data/hermes/tools/facts.json ]; then
    eval "$(python3 - << 'PY'
import json, os, shlex

store = "/data/hermes/tools"
extra_paths = [
    "/data/hermes/hermes-agent/.hermes/bin",
    "/root/.local/bin",
]
playwright_path = ""
try:
    with open(f"{store}/facts.json", encoding="utf-8") as fh:
        data = json.load(fh)
    pkgs = data.get("packages") or {}
    for name, meta in sorted(pkgs.items()):
        if name == "python":
            # 保留容器镜像内预装完整办公/Ansible 依赖的 /usr/bin/python3 作为终端默认 python3；
            # Hermes gateway 自身通过 .hermes/bin/hermes 走 PM Python 3.14 环境。
            continue
        if not isinstance(meta, dict):
            continue
        env = meta.get("env") or {}
        for p in env.get("PATH") or []:
            resolved = str(p).replace("{{store}}", store)
            if os.path.isdir(resolved) and resolved not in extra_paths:
                extra_paths.append(resolved)
        if name == "uv":
            uv_dir = os.path.join(store, str(meta.get("entry") or ""))
            if os.path.isdir(uv_dir) and uv_dir not in extra_paths:
                extra_paths.append(uv_dir)
        pw = env.get("PLAYWRIGHT_BROWSERS_PATH")
        if pw:
            playwright_path = str(pw).replace("{{store}}", store)
except Exception:
    pass

cur_paths = [
    p for p in os.environ.get("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin").split(":")
    if p and p != "/data/hermes/hermes-agent/venv/bin" and p not in extra_paths
]
final_path = ":".join(extra_paths + cur_paths)
print(f"export PATH={shlex.quote(final_path)}")
if playwright_path:
    print(f"export PLAYWRIGHT_BROWSERS_PATH={shlex.quote(playwright_path)}")
PY
)"
fi

HERMES_BIN="/data/hermes/hermes-agent/.hermes/bin/hermes"
if [ ! -x "$HERMES_BIN" ]; then
    echo "[entrypoint] missing executable $HERMES_BIN" >&2
    exit 1
fi
echo "[entrypoint] Starting hermes gateway via $HERMES_BIN (python 3.14.9)"
exec "$HERMES_BIN" gateway run
