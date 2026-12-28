"""C05 fleet_add：开户计划（O1）/ overlay（O2）/ 宿主机种子+compose（O3）/ up+health（O4）。

设计见 ``owner/docs/design/c05-feishu-user-routing/fleet-add.md`` §5 O1–O4。

主键 = LDAP uid（与主稿 ``fleet_profiles.<ldap_uid>`` 对齐）。
新开户与现网容器均使用短名 uid（如 ``yangtb``）；全名只作历史回退映射，不再作为路由键或 ``HERMES_PROFILE``。

- **O1** ``plan_fleet_add``：零落盘计划（含三层 compose 草稿与宿主机命令清单）。
- **O2** ``apply_fleet_add``：写 overlay 人卡 + ``user_profile_routes``、目标
  ``FEISHU_ALLOWED_USERS``（Hub 默认同批双写；若 Hub 已钉
  ``GATEWAY_ALLOW_ALL_USERS`` / ``FEISHU_ALLOW_ALL_USERS`` 或 ``--hub-allow-all``
  则跳过 Hub 白名单）、目标 ``FEISHU_HOME_CHANNEL`` /
  ``platforms.feishu.home_channel``；可选备份与回滚说明。**不** compose up、**不** useradd。
- **O3** ``apply_fleet_add_host``：种子 ``profiles/<uid>`` 目录、写三层挂载 compose 实体
  （``profiles/<uid>/docker-compose.yml``）并在 ``compose/docker-compose.fleet-<uid>.yml``
  建指向它的软链；
  ``useradd`` 仅在 Linux + ``run_useradd=True`` 时执行，否则 dry 列出 / Darwin 标
  ``unsupported``。**不** ``docker compose up``（属 O4）。
- **O4** ``apply_fleet_add_up``：``docker compose up -d`` + 探活 ``api_server.url``；
  可注入 ``compose_runner`` / ``health_get``（单测 mock，不依赖真 Docker）；
  失败返回结构化错误 + 回滚（compose stop/down）文案。默认 dry 只列命令。
- 默认拒绝写 ``/data/hermes`` 生产路径，除非 ``allow_production=True``。

复用 ``owner.feishu.profile_routing`` 的人卡 / endpoint 解析，不重写加载语义。
"""

from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, MutableMapping, Optional, Sequence

from owner.feishu.profile_routing import (
    _endpoint_from_api_server,
    _hub_only_flags,
)

# 现网舰队 API 端口段（见 c05b / fleet-add 设计）
DEFAULT_PORT_BASE = 26026
DEFAULT_PORT_CEILING = 26099
DEFAULT_CODE_DIR = "/data/hermes/hermes-agent"
DEFAULT_VENV_DIR = "/data/hermes/venv-docker"
DEFAULT_HERMES_ROOT = "/data/hermes"
DEFAULT_HUB_HOME = "/data/hermes"  # Hub HERMES_HOME；.env 在此下
# 容器内路径与现网一致：entrypoint-fleet.sh / facts.json 都按这些绝对路径解析。
DEFAULT_CODE_CONTAINER = "/data/hermes/hermes-agent"
DEFAULT_CACHE_CONTAINER = "/data/hermes/cache"
DEFAULT_TOOLS_CONTAINER = "/data/hermes/tools"
DEFAULT_INSTALLS_CONTAINER = "/data/hermes/installs"
DEFAULT_ENTRYPOINT_CONTAINER = "/entrypoint.sh"
DEFAULT_INSPECT_SSH_CONTAINER = "/etc/hermes/inspect-ssh"
DEFAULT_INSPECT_ANSIBLE_CFG_CONTAINER = "/etc/hermes/inspect-ssh/ansible.cfg"
DEFAULT_COMPOSE_IMAGE = "hermes-profile:latest"
DEFAULT_COMPOSE_FILENAME = "docker-compose.fleet-{uid}.yml"  # compose/ 下软链名
DEFAULT_COMPOSE_ENTITY_NAME = "docker-compose.yml"  # profiles/<uid>/ 下实体
# 容器内 OpenViking 连宿主机；现网 compose 同值，非密钥。
DEFAULT_OPENVIKING_ENDPOINT = "http://host.docker.internal:1933"
# 独立只读内网巡检 SSH 密钥目录（不再叠挂宿主机 /root/.ssh，把 ~/.ssh 归还给各用户 /home/<uid>/.ssh）。
DEFAULT_ANSIBLE_TMPFS = "/run/ansible-cp"
# Profile containers mount HERMES_HOME at /root/.hermes (per-profile dir), so
# the fleet overlay is bind-mounted here and advertised via HERMES_OVERLAY_PATH.
DEFAULT_OVERLAY_CONTAINER = "/etc/hermes/overlay.yaml"
# v3 外部插件种子：feishu/qqbot/openviking 等从 Hub plugins/ 种子到 profiles/<uid>/plugins/，
# image-hub 统一建指向容器内只读代码仓 owner/image_hub 的软链。
DEFAULT_IMAGE_HUB_CONTAINER = f"{DEFAULT_CODE_CONTAINER}/owner/image_hub"
IMAGE_HUB_PLUGIN_NAME = "image-hub"
DEFAULT_PLUGIN_METADATA_FILE = ".install-metadata.json"
_PLUGIN_COPY_SKIP_NAMES = frozenset(
    {
        ".install-metadata.json.lock",
        "__pycache__",
        ".DS_Store",
        ".git",
    }
)

_PORT_IN_URL = re.compile(r":(\d+)(?:/|$)")


def default_compose_entity_path(
    ldap_uid: str,
    *,
    hermes_dir: Optional[str] = None,
    hermes_root: str = DEFAULT_HERMES_ROOT,
) -> str:
    """现网 compose 实体：``<hermes_dir>/docker-compose.yml``（即 ``profiles/<uid>/``）。"""
    if hermes_dir:
        return f"{hermes_dir.rstrip('/')}/{DEFAULT_COMPOSE_ENTITY_NAME}"
    return (
        f"{hermes_root.rstrip('/')}/profiles/{ldap_uid}/{DEFAULT_COMPOSE_ENTITY_NAME}"
    )


def default_compose_link_path(
    ldap_uid: str,
    *,
    hermes_root: str = DEFAULT_HERMES_ROOT,
) -> str:
    """现网软链：``<hermes_root>/compose/docker-compose.fleet-<uid>.yml``。"""
    return (
        f"{hermes_root.rstrip('/')}/compose/"
        f"{DEFAULT_COMPOSE_FILENAME.format(uid=ldap_uid)}"
    )


def compose_mount_dest(spec: str) -> str:
    """从 ``host:dest`` 或 ``host:dest:ro|rw`` 取出容器内目标路径。"""
    parts = str(spec).split(":")
    if len(parts) >= 3 and parts[-1] in {"ro", "rw"}:
        return parts[-2]
    return parts[-1] if parts else ""


# 输出中永不回显真实 api_key
_REDACTED_KEY = "<redacted-reuse-shared-fleet-key>"


class FleetAddError(ValueError):
    """开户计划校验失败（已存在 / 缺字段等）。"""


# ---------------------------------------------------------------------------
# 输入校验（plan 与 apply 边界共用；plan 会经对话/JSON 往返，apply 必须重验）
# ---------------------------------------------------------------------------

# 与 plan_fleet_add 历史正则一致：passwd/LDAP 风格短名
_UID_NAME_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
# 宿主机路径白名单：绝对路径 + 仅这些字符（无空格 / 无 shell 元字符 / 无换行）
_HOST_PATH_RE = re.compile(r"[A-Za-z0-9_./-]+")
# compose 服务名白名单（docker compose 服务名规范字符集）
_SERVICE_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+")


def validate_ldap_uid(ldap_uid: object) -> str:
    """校验 ldap_uid；plan 与 apply 边界跑同一正则，防 plan 往返注入。"""
    s = str(ldap_uid or "").strip()
    if not s or not _UID_NAME_RE.fullmatch(s):
        raise FleetAddError(
            f"ldap_uid 非法（须像 passwd/LDAP 名）: {ldap_uid!r}"
        )
    return s


def validate_host_path(
    value: object,
    *,
    field: str,
    allow_relative: bool = False,
) -> str:
    """宿主机路径白名单校验：以 ``/`` 开头且仅 ``[A-Za-z0-9_./-]``。

    拒绝空格、shell 元字符（``;`` ``&`` ``|`` ``$`` 反引号等）、换行与任何
    非 ASCII 字符——这些正是 useradd/compose 命令拼接的注入面。
    """
    s = str(value or "")
    if not allow_relative and not s.startswith("/"):
        raise FleetAddError(f"{field} 必须为以 / 开头的绝对路径: {s!r}")
    if not s or not _HOST_PATH_RE.fullmatch(s):
        raise FleetAddError(
            f"{field} 含非法字符（白名单 ^[A-Za-z0-9_./-]+$，"
            f"不得含空格/shell 元字符/换行）: {s!r}"
        )
    return s


def _validate_person_docker_paths(person: object) -> None:
    """重验 plan 人卡里的 docker 路径（apply 边界；person 可能被往返篡改）。"""
    if not isinstance(person, dict):
        return
    docker = person.get("docker")
    if not isinstance(docker, dict):
        return
    for key in ("hermes_dir", "home_dir"):
        if docker.get(key):
            validate_host_path(docker[key], field=f"person_card.docker.{key}")


def default_hermes_dir(ldap_uid: str, hermes_root: str = DEFAULT_HERMES_ROOT) -> str:
    return f"{hermes_root.rstrip('/')}/profiles/{ldap_uid}"


def default_home_dir(ldap_uid: str) -> str:
    return f"/home/{ldap_uid}"


def extract_ports_from_fleet(fleet_profiles: Mapping[str, Any]) -> list[int]:
    """从人卡 ``api_server.url`` 抽出已用端口。"""
    ports: list[int] = []
    for card in fleet_profiles.values():
        if not isinstance(card, dict):
            continue
        ep = _endpoint_from_api_server(card.get("api_server"))
        if not ep:
            continue
        m = _PORT_IN_URL.search(ep["url"])
        if m:
            ports.append(int(m.group(1)))
    return ports


def allocate_port(
    used_ports: Sequence[int],
    *,
    preferred: Optional[int] = None,
    port_base: int = DEFAULT_PORT_BASE,
    port_ceiling: int = DEFAULT_PORT_CEILING,
) -> int:
    """取 ``max(used)+1``；空表则 ``port_base``。跳号不回填（与设计一致）。"""
    if preferred is not None:
        if preferred in used_ports:
            raise FleetAddError(f"端口 {preferred} 已被占用: {sorted(used_ports)}")
        if preferred < port_base or preferred > port_ceiling:
            raise FleetAddError(
                f"端口 {preferred} 不在舰队段 [{port_base}, {port_ceiling}]"
            )
        return preferred
    used = [p for p in used_ports if port_base <= p <= port_ceiling]
    if not used:
        return port_base
    nxt = max(used) + 1
    if nxt > port_ceiling:
        raise FleetAddError(
            f"舰队端口段已满（max={max(used)}，ceiling={port_ceiling}）"
        )
    return nxt


def find_shared_api_key_source(
    fleet_profiles: Mapping[str, Any],
) -> tuple[Optional[str], Optional[str]]:
    """返回 ``(source_uid, api_key_or_None)``；调用方输出须 redact key。"""
    for uid, card in fleet_profiles.items():
        if not isinstance(card, dict):
            continue
        ep = _endpoint_from_api_server(card.get("api_server"))
        if ep and ep.get("api_key"):
            return str(uid), ep["api_key"]
    return None, None


def pick_user_routing(
    overlay: Mapping[str, Any],
    *,
    app_id: str = "",
) -> dict[str, Any]:
    """从 overlay 取 ``feishu.bots.<app_id>.user_routing``；无 bots 则扁平回落。"""
    feishu = overlay.get("feishu")
    if not isinstance(feishu, dict):
        return {}
    bots = feishu.get("bots")
    if isinstance(bots, dict) and bots:
        if not app_id:
            # 单 bot 时宽容取第一个，便于夹具；多 bot 须显式 app_id
            if len(bots) == 1:
                only = next(iter(bots.values()))
                if isinstance(only, dict):
                    ur = only.get("user_routing")
                    return ur if isinstance(ur, dict) else {}
            return {}
        bot = bots.get(app_id)
        if not isinstance(bot, dict):
            return {}
        ur = bot.get("user_routing")
        return ur if isinstance(ur, dict) else {}
    ur = feishu.get("user_routing")
    return ur if isinstance(ur, dict) else {}


def pick_fleet_profiles(overlay: Mapping[str, Any]) -> dict[str, Any]:
    fp = overlay.get("fleet_profiles")
    return dict(fp) if isinstance(fp, dict) else {}


def _normalize_ids(values: Sequence[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for v in values or ():
        s = str(v or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def build_person_card(
    *,
    ldap_uid: str,
    display_name: str,
    port: int,
    api_key_placeholder: str,
    hermes_dir: Optional[str] = None,
    home_dir: Optional[str] = None,
    hub_only_feishu: bool = False,
    hub_only_api: bool = False,
    hermes_root: str = DEFAULT_HERMES_ROOT,
) -> dict[str, Any]:
    """目标态人卡草稿（写入计划；O1 不落盘）。"""
    docker: dict[str, str] = {
        "hermes_dir": hermes_dir or default_hermes_dir(ldap_uid, hermes_root),
        "home_dir": home_dir or default_home_dir(ldap_uid),
    }
    card: dict[str, Any] = {
        "display_name": display_name,
        "ldap": {"uid": ldap_uid},
        "docker": docker,
        "api_server": {
            "url": f"http://127.0.0.1:{port}",
            "api_key": api_key_placeholder,
        },
        "hub_only": {
            "feishu": bool(hub_only_feishu),
            "api": bool(hub_only_api),
        },
    }
    return card


def build_compose_service_draft(
    *,
    ldap_uid: str,
    port: int,
    hermes_dir: str,
    home_dir: str,
    code_dir: str = DEFAULT_CODE_DIR,
    venv_dir: str = DEFAULT_VENV_DIR,
    image: str = DEFAULT_COMPOSE_IMAGE,
    hermes_root: str = DEFAULT_HERMES_ROOT,
    overlay_path: Optional[str] = None,
) -> dict[str, Any]:
    """目标态 compose 服务草稿：全落盘、不怕重启/重建容器的三层叠挂架构。

    挂载顺序：先 home→/root 再 profiles/<uid>→/root/.hermes（叠挂），
    持久临时目录 tmp/<uid>→/tmp，共享 cache / tools(RO) / installs(RW) / 代码(RO)，
    独立只读巡检密钥 inspect-ssh→/etc/hermes/inspect-ssh（不覆盖用户 ~/.ssh），
    运维只读卷（inventory / scripts）、入库 entrypoint-fleet.sh、舰队 overlay RO。
    **禁止**仅 ``/home/<name>:/root`` 单挂；**不要**把共用树直接 bind 到
    ``/root/.hermes/tools|installs``（路径前缀不一致会触发 pm repair）。
    ``venv_dir`` 仅作旧调用方兼容形参保留，不再挂载废弃的 ``venv-docker``。
    服务名 = LDAP uid，``container_name`` = ``hermes-<uid>``。
    ``FEISHU_HOME_CHANNEL`` 由 O2 写入 profile ``.env``，不写进 compose 模板。
    """
    _ = venv_dir  # 兼容保留旧参数签名，不再生成 venv-docker 挂载
    service_name = ldap_uid
    container_name = f"hermes-{ldap_uid}"
    overlay_host = (overlay_path or f"{hermes_root.rstrip('/')}/overlay.yaml").strip()
    root = hermes_root.rstrip("/")
    code = code_dir.rstrip("/")
    tmp_host = f"{root}/tmp/{ldap_uid}"
    cache_host = f"{root}/cache"
    tools_host = f"{root}/tools"
    installs_host = f"{root}/installs"
    inspect_ssh_host = f"{root}/inspect-ssh"
    entrypoint_host = f"{code}/owner/docker/hermes-profile/entrypoint-fleet.sh"
    inventory_host = f"{root}/inventory"
    scripts_host = f"{root}/scripts"
    volumes = [
        f"{home_dir}:/root:rw",
        f"{hermes_dir}:/root/.hermes:rw",
        f"{tmp_host}:/tmp:rw",
        f"{cache_host}:{DEFAULT_CACHE_CONTAINER}:rw",
        f"{tools_host}:{DEFAULT_TOOLS_CONTAINER}:ro",
        f"{installs_host}:{DEFAULT_INSTALLS_CONTAINER}:rw",
        f"{code}:{DEFAULT_CODE_CONTAINER}:ro",
        f"{inspect_ssh_host}:{DEFAULT_INSPECT_SSH_CONTAINER}:ro",
        f"{inventory_host}:{inventory_host}:ro",
        f"{scripts_host}:{scripts_host}:ro",
        f"{entrypoint_host}:{DEFAULT_ENTRYPOINT_CONTAINER}:ro",
        f"{overlay_host}:{DEFAULT_OVERLAY_CONTAINER}:ro",
    ]
    return {
        "service": service_name,
        "container_name": container_name,
        "image": image,
        "network_mode": "host",
        "ports": [f"127.0.0.1:{port}:{port}"],
        "tmpfs": [DEFAULT_ANSIBLE_TMPFS],
        "environment": {
            "HOME": "/root",
            "HERMES_HOME": "/root/.hermes",
            "HERMES_PROFILE": ldap_uid,
            "HERMES_SUPERVISED_CHILD": "1",
            "HERMES_OVERLAY_PATH": DEFAULT_OVERLAY_CONTAINER,
            "ANSIBLE_CONFIG": DEFAULT_INSPECT_ANSIBLE_CFG_CONTAINER,
            "FEISHU_CONNECTION_MODE": "send_only",
            "API_SERVER_HOST": "0.0.0.0",
            "OPENVIKING_ENDPOINT": DEFAULT_OPENVIKING_ENDPOINT,
        },
        "volumes": volumes,
        "notes": [
            "三层挂载：home→/root + profiles→/root/.hermes（.hermes 叠在 home 上）+ 代码 RO",
            "容器 /tmp 挂载至落盘 tmp/<uid>，共享 cache 挂载至 /data/hermes/cache，消灭 UpperDir 膨胀",
            "共用 Python 3.14.9 tools（RO）与完整 PM installs（RW）；entrypoint-fleet.sh 把 profile 内 tools/installs 链到共用树",
            "巡检 SSH key 独立只读挂到 /etc/hermes/inspect-ssh（配合 ssh_config.d 与 ANSIBLE_CONFIG），容器 ~/.ssh 完整归还用户 /home/<uid>/.ssh",
            "舰队 overlay 只读挂到 /etc/hermes/overlay.yaml，并设 HERMES_OVERLAY_PATH",
            "服务名=<uid>，container_name=hermes-<uid>；实体写在 profiles/<uid>/docker-compose.yml，compose/ 下建软链",
            "禁止照抄「只挂 /home」单挂模板；禁止把共用树直接 bind 到 /root/.hermes/tools|installs",
            "FEISHU_HOME_CHANNEL 由 O2 写 .env，不写进 compose 模板",
            "O3 只生成草稿/写文件；docker compose up 属 O4",
        ],
    }


def render_compose_yaml(
    draft: Mapping[str, Any],
    *,
    compose_project_comment: str = "",
) -> str:
    """把 ``build_compose_service_draft`` 结果渲成可落盘的 compose YAML（单服务）。

    不执行 docker；不含密钥。``network_mode: host`` 时仍保留 ports 注释供对照。
    """
    from owner import yaml_compat as yaml

    svc_name = str(draft.get("service") or "hermes-unknown")
    env = draft.get("environment") or {}
    if not isinstance(env, dict):
        raise FleetAddError("compose.environment 非法")
    volumes = list(draft.get("volumes") or [])
    # 守卫：必须同时有 /root 与 /root/.hermes，且禁止「仅单挂 home」
    dests = [compose_mount_dest(v) for v in volumes]
    has_root = "/root" in dests
    has_hermes = "/root/.hermes" in dests
    has_ro_code = any(":ro" in str(v) for v in volumes)
    has_tools = any(f":{DEFAULT_TOOLS_CONTAINER}:" in str(v) for v in volumes)
    has_installs = any(f":{DEFAULT_INSTALLS_CONTAINER}:" in str(v) for v in volumes)
    has_cache = any(f":{DEFAULT_CACHE_CONTAINER}:" in str(v) for v in volumes)
    has_ops = any(f":{DEFAULT_INSPECT_SSH_CONTAINER}:ro" in str(v) for v in volumes)
    has_entrypoint = any(
        str(v).rstrip().endswith(f":{DEFAULT_ENTRYPOINT_CONTAINER}:ro") for v in volumes
    )
    if not (has_root and has_hermes and has_ro_code):
        raise FleetAddError(
            "compose 必须含三层：代码 RO + home→/root + profiles→/root/.hermes"
        )
    if not (has_tools and has_installs and has_cache and has_entrypoint):
        raise FleetAddError(
            "compose 必须挂共用 tools/installs/cache，并用 owner/docker/hermes-profile/entrypoint-fleet.sh 作入口"
        )
    if not has_ops:
        raise FleetAddError(
            "compose 必须挂独立巡检密钥卷（inspect-ssh→/etc/hermes/inspect-ssh:ro）与运维只读卷"
        )
    # 仅 home→/root、无 profiles 叠挂 → 拒绝
    if has_root and not has_hermes:
        raise FleetAddError("禁止只挂 /home → /root 的单挂模板")

    tmpfs = list(draft.get("tmpfs") or [])
    service_body: dict[str, Any] = {
        "image": draft.get("image") or DEFAULT_COMPOSE_IMAGE,
        "container_name": draft.get("container_name") or f"hermes-{svc_name}",
        "restart": "unless-stopped",
        "network_mode": draft.get("network_mode") or "host",
        "volumes": volumes,
        "environment": {str(k): str(v) for k, v in env.items()},
    }
    if tmpfs:
        # 现网把 tmpfs 放在 volumes 与 environment 之间；dump 顺序随此字典。
        service_body = {
            "image": service_body["image"],
            "container_name": service_body["container_name"],
            "restart": service_body["restart"],
            "network_mode": service_body["network_mode"],
            "volumes": volumes,
            "tmpfs": tmpfs,
            "environment": service_body["environment"],
        }
    doc: dict[str, Any] = {
        "version": "3.8",
        "services": {
            svc_name: service_body,
        },
    }
    header_lines = [
        "# Generated by owner/scripts/fleet_add (O3). 勿手改密钥进仓。",
        "# 三层挂载：代码 RO + home→/root + profiles→/root/.hermes + tmp/<uid>→/tmp",
        "# 另挂共用 cache/tools/installs（Python 3.14.9 + 完整 PM env）与入库 entrypoint-fleet.sh。",
        "# 另挂独立巡检卷 inspect-ssh→/etc/hermes/inspect-ssh:ro（容器 ~/.ssh 归还用户）及 inventory/scripts RO。",
        "# 另挂舰队 overlay.yaml → /etc/hermes/overlay.yaml:ro（HERMES_OVERLAY_PATH）。",
        "# 实体：profiles/<uid>/docker-compose.yml；compose/docker-compose.fleet-<uid>.yml 为软链。",
        "# 服务名=<uid>，container_name=hermes-<uid>。",
        "# 禁止单挂 /home/<name>:/root；禁止 bind 共用树到 /root/.hermes/tools|installs。",
        "# docker compose up 属 O4。",
    ]
    if compose_project_comment:
        header_lines.append(f"# {compose_project_comment}")
    ports = draft.get("ports") or []
    if ports and service_body.get("network_mode") == "host":
        header_lines.append(
            f"# network_mode=host：宿主机直绑端口；对照 ports={ports}"
        )
    body = yaml.safe_dump(
        doc,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    )
    return "\n".join(header_lines) + "\n" + body


def build_seed_plan(
    *,
    ldap_uid: str,
    hermes_dir: str,
    home_dir: str,
    compose_file: str,
    port: int,
    compose_link: str = "",
    hub_home: str = DEFAULT_HUB_HOME,
    code_dir: str = DEFAULT_CODE_DIR,
    hermes_root: str = DEFAULT_HERMES_ROOT,
    plugins_source_dir: Optional[str] = None,
) -> dict[str, Any]:
    """O3 种子计划：profiles 目录骨架 + 可选最小 config/.env + v3 外部插件种子（无真密钥）。"""
    hermes = hermes_dir.rstrip("/")
    home = home_dir.rstrip("/")
    tmp_dir = f"{hermes_root.rstrip('/')}/tmp/{ldap_uid}"
    resolved_plugins_src = (
        plugins_source_dir.rstrip("/")
        if plugins_source_dir
        else f"{hub_home.rstrip('/')}/plugins"
    )
    image_hub_host_src = f"{code_dir.rstrip('/')}/owner/image_hub"
    files: list[dict[str, Any]] = [
        {
            "path": f"{hermes}/config.yaml",
            "kind": "minimal_config",
            "action": "create_if_missing",
            "note": "最小骨架；无 API/飞书密钥。home_channel 由 O2 写入。含 gateway.standalone: true 与 plugins 自动更新关闭。",
        },
        {
            "path": f"{hermes}/.env",
            "kind": "dotenv_stub",
            "action": "create_if_missing",
            "note": (
                "仅占位注释；FEISHU_* 由 O2 apply 写入。"
                "禁止把真实密钥写进仓内模板。"
            ),
        },
        {
            "path": compose_file,
            "kind": "compose_yaml",
            "action": "write",
            "note": "三层挂载 compose 实体（profiles/<uid>/docker-compose.yml）；up 属 O4",
        },
    ]
    if compose_link and compose_link.rstrip("/") != compose_file.rstrip("/"):
        files.append(
            {
                "path": compose_link,
                "kind": "compose_symlink",
                "action": "symlink",
                "target": compose_file,
                "note": "compose/docker-compose.fleet-<uid>.yml → 实体",
            }
        )
    return {
        "ldap_uid": ldap_uid,
        "directories": [
            hermes,
            f"{hermes}/memories",
            f"{hermes}/logs",
            f"{hermes}/plugins",
            tmp_dir,
            f"{home}",
        ],
        "files": files,
        "plugins": {
            "source_dir": resolved_plugins_src,
            "target_dir": f"{hermes}/plugins",
            "metadata_file": DEFAULT_PLUGIN_METADATA_FILE,
            "image_hub_symlink": {
                "name": IMAGE_HUB_PLUGIN_NAME,
                "target": DEFAULT_IMAGE_HUB_CONTAINER,
                "host_source": image_hub_host_src,
            },
            "note": (
                "v3 外部插件（feishu/qqbot/openviking 等）与 .install-metadata.json "
                "从 Hub plugins/ 种子（仅补缺不覆盖，跳过 lock/__pycache__）；"
                f"image-hub 建指向容器内 {DEFAULT_IMAGE_HUB_CONTAINER} 的软链。"
            ),
        },
        "host_commands": [
            {
                "step": "useradd",
                "cmd": (
                    f"id {ldap_uid} >/dev/null 2>&1 || "
                    f"useradd -m -d {home} -s /bin/bash {ldap_uid}"
                ),
                "phase": "O3",
                "requires": "linux+run_useradd",
            },
            {
                "step": "mkdir_home",
                "cmd": f"mkdir -p {home}",
                "phase": "O3",
            },
            {
                "step": "mkdir_profile",
                "cmd": f"mkdir -p {hermes}/memories {hermes}/logs {hermes}/plugins",
                "phase": "O3",
            },
        ],
        "port": port,
        "notes": [
            "增量新人种子；存量 /home/.../.hermes → profiles/ rsync 另开 Ops",
            "v3 外部插件与 .install-metadata.json 由 O3 从 Hub plugins/ 补缺种子；image-hub 建软链",
            "Mac 无 useradd：apply-host 标 unsupported，只写目录+compose",
        ],
    }


def seed_profile_plugins(
    *,
    source_dir: Path,
    target_dir: Path,
    image_hub_target: str = DEFAULT_IMAGE_HUB_CONTAINER,
    image_hub_host_source: Optional[Path] = None,
) -> dict[str, Any]:
    """O3：把 Hub 的 v3 外部插件与 ``.install-metadata.json`` 补缺种子到新 profile。

    - 仅补缺、不覆盖目标已存在的插件或 metadata 文件（幂等）。
    - 跳过 ``.install-metadata.json.lock``、``__pycache__``、``*.pyc``、``.DS_Store``、``.git``。
    - ``image-hub`` 统一建指向容器内 ``/data/hermes/hermes-agent/owner/image_hub`` 的软链，
      不复制 Hub 的旧实体目录。
    - 若 ``source_dir`` 不存在，优雅降级返回 warning（不阻断单测/冷环境）。
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {
        "source_dir": str(source_dir),
        "target_dir": str(target_dir),
        "source_status": "ok",
        "copied": [],
        "skipped": [],
        "metadata": {"file": DEFAULT_PLUGIN_METADATA_FILE, "copied": False},
        "image_hub": {
            "name": IMAGE_HUB_PLUGIN_NAME,
            "path": str(target_dir / IMAGE_HUB_PLUGIN_NAME),
            "target": image_hub_target,
            "created": False,
        },
        "warnings": [],
    }

    has_source_dir = source_dir.is_dir()
    same_dir = False
    if has_source_dir:
        try:
            same_dir = source_dir.resolve() == target_dir.resolve()
        except OSError:
            same_dir = False

    if not has_source_dir:
        result["source_status"] = "missing_source"
        result["warnings"].append(
            f"未找到 Hub 插件源目录 {source_dir}；v3 容器启动前需手工补齐外部插件"
            "（feishu/qqbot/openviking 等与 .install-metadata.json）"
        )
    elif same_dir:
        result["source_status"] = "same_as_target"
    else:
        meta_src = source_dir / DEFAULT_PLUGIN_METADATA_FILE
        meta_dst = target_dir / DEFAULT_PLUGIN_METADATA_FILE
        if meta_src.is_file():
            if not meta_dst.exists() and not meta_dst.is_symlink():
                shutil.copy2(meta_src, meta_dst)
                result["metadata"]["copied"] = True
            else:
                result["metadata"]["skipped"] = "already_exists"
        else:
            result["metadata"]["skipped"] = "source_missing"

        ignore_fn = shutil.ignore_patterns(
            "__pycache__",
            "*.pyc",
            "*.pyo",
            ".DS_Store",
            "*.lock",
            ".git",
        )
        for entry in sorted(source_dir.iterdir(), key=lambda p: p.name):
            name = entry.name
            if (
                name in _PLUGIN_COPY_SKIP_NAMES
                or name == DEFAULT_PLUGIN_METADATA_FILE
                or name == IMAGE_HUB_PLUGIN_NAME
                or name.endswith((".pyc", ".pyo", ".lock"))
            ):
                continue
            dst = target_dir / name
            if dst.exists() or dst.is_symlink():
                result["skipped"].append({"name": name, "reason": "already_exists"})
                continue
            if entry.is_symlink():
                os.symlink(os.readlink(entry), dst)
                result["copied"].append({"name": name, "kind": "symlink"})
            elif entry.is_dir():
                shutil.copytree(entry, dst, symlinks=True, ignore=ignore_fn)
                result["copied"].append({"name": name, "kind": "dir"})

    # image-hub 软链：与现网子容器一致，指向容器内只读代码仓 owner/image_hub
    img_dst = target_dir / IMAGE_HUB_PLUGIN_NAME
    if img_dst.exists() or img_dst.is_symlink():
        result["image_hub"]["skipped"] = "already_exists"
    else:
        has_img_source = (
            (has_source_dir and (
                (source_dir / IMAGE_HUB_PLUGIN_NAME).exists()
                or (source_dir / IMAGE_HUB_PLUGIN_NAME).is_symlink()
            ))
            or (image_hub_host_source is not None and image_hub_host_source.is_dir())
            or Path(image_hub_target).is_dir()
        )
        if has_img_source:
            os.symlink(image_hub_target, img_dst)
            result["image_hub"]["created"] = True
        else:
            result["image_hub"]["skipped"] = "source_missing"

    return result


def minimal_profile_config_yaml() -> str:
    """无密钥的最小 config.yaml 种子。"""
    return (
        "# fleet_add O3 最小种子（无密钥）\n"
        "model:\n"
        "  default: null\n"
        "platforms: {}\n"
        "gateway:\n"
        "  # C05 舰队：该 profile 的网关跑在自己的容器里（容器内 HERMES_HOME=/root/.hermes，\n"
        "  # 自认 root）。宿主默认网关不得把它当成要 serve / cron tick 的子 profile，\n"
        "  # 否则容器路径与宿主路径身份不一致会报 Gateway inaccessible: profile_mismatch。\n"
        "  standalone: true\n"
        "plugins:\n"
        "  auto_apply: false\n"
        "  auto_update_check_hours: 0\n"
    )


def minimal_profile_dotenv_stub() -> str:
    """无密钥的 .env 占位；真 FEISHU_* 由 O2 写。"""
    return (
        "# fleet_add O3 stub — 无真密钥。FEISHU_ALLOWED_USERS / "
        "FEISHU_HOME_CHANNEL 由 O2 apply 写入。\n"
    )


def host_useradd_support() -> dict[str, Any]:
    """探测本机是否可真实执行 useradd（Mac 通常不可）。"""
    import platform
    import shutil

    system = platform.system()
    which = shutil.which("useradd")
    if system == "Darwin" or which is None:
        return {
            "supported": False,
            "system": system,
            "useradd_path": which,
            "status": "unsupported",
            "note": "本机无 Linux useradd；O3 apply-host 跳过真实 useradd，仅列命令",
        }
    return {
        "supported": True,
        "system": system,
        "useradd_path": which,
        "status": "available",
        "note": "须显式 run_useradd=True 才会执行；默认只列命令",
    }



# Hub ALLOW_ALL：现网用 GATEWAY_*；文档旧口径可能写 FEISHU_*。任一为真即跳过 Hub 白名单双写。
_HUB_ALLOW_ALL_ENV_KEYS: tuple[str, ...] = (
    "GATEWAY_ALLOW_ALL_USERS",
    "FEISHU_ALLOW_ALL_USERS",
)


def _env_truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def hub_env_indicates_allow_all(hub_env: Optional[Mapping[str, str]]) -> bool:
    """Hub .env 是否已钉 ALLOW_ALL（写 FEISHU_ALLOWED_USERS 会锁死非名单用户）。"""
    env = hub_env or {}
    return any(_env_truthy(env.get(key)) for key in _HUB_ALLOW_ALL_ENV_KEYS)


def resolve_hub_allow_all(
    *,
    hub_allow_all: bool = False,
    hub_home: str = DEFAULT_HUB_HOME,
    hub_env: Optional[Mapping[str, str]] = None,
) -> tuple[bool, str]:
    """返回 ``(effective_allow_all, reason)``。

    reason: ``flag`` / ``detected_GATEWAY_ALLOW_ALL_USERS`` /
    ``detected_FEISHU_ALLOW_ALL_USERS`` / ``""``。
    """
    if hub_allow_all:
        return True, "flag"
    values = (
        dict(hub_env)
        if hub_env is not None
        else read_dotenv_file(Path(f"{str(hub_home).rstrip('/')}/.env"))
    )
    for key in _HUB_ALLOW_ALL_ENV_KEYS:
        if _env_truthy(values.get(key)):
            return True, f"detected_{key}"
    return False, ""


def build_allowlist_plan(
    *,
    ldap_uid: str,
    open_ids: Sequence[str],
    tenant_user_ids: Sequence[str],
    hermes_dir: str,
    hub_home: str = DEFAULT_HUB_HOME,
    hub_allow_all: bool = False,
) -> dict[str, Any]:
    """O2 将写的 FEISHU_ALLOWED_USERS（目标 + Hub）；O1 只计划。

    Hub 若已钉 ALLOW_ALL（``GATEWAY_ALLOW_ALL_USERS`` 优先，兼容
    ``FEISHU_ALLOW_ALL_USERS``），即使未传 ``hub_allow_all`` 也跳过 Hub
    白名单双写：官方 authz 在白名单非空时会忽略 ``GATEWAY_ALLOW_ALL_USERS``，
    把缺失键 merge 成单用户名单会锁死大多数飞书用户。
    """
    members = _normalize_ids([*open_ids, *tenant_user_ids])
    target_env = f"{hermes_dir.rstrip('/')}/.env"
    hub_env = f"{hub_home.rstrip('/')}/.env"
    effective_allow_all, allow_all_reason = resolve_hub_allow_all(
        hub_allow_all=hub_allow_all,
        hub_home=hub_home,
    )
    plan: dict[str, Any] = {
        "members": members,
        "target_profile_env": {
            "path": target_env,
            "key": "FEISHU_ALLOWED_USERS",
            "value_csv": ",".join(members),
            "action": "set_or_merge",
        },
        "hub_env": {
            "path": hub_env,
            "key": "FEISHU_ALLOWED_USERS",
            "value_csv": ",".join(members),
            "action": "merge_into_existing"
            if not effective_allow_all
            else "skip_hub_allow_all_documented",
            "allow_all_reason": allow_all_reason or None,
            "note": (
                "Hub _admit 在 try_route_inbound_message 之前；"
                "须与 ou 同批写入，禁止等首条私聊被丢弃后再补"
                if not effective_allow_all
                else (
                    "Hub 已钉 GATEWAY_ALLOW_ALL_USERS"
                    "（兼容 FEISHU_ALLOW_ALL_USERS）；跳过双写 Hub allowlist。"
                    "官方 authz：白名单非空时忽略 GATEWAY_ALLOW_ALL_USERS，"
                    "误写单用户名单会锁死大多数飞书用户"
                    + (f"；reason={allow_all_reason}" if allow_all_reason else "")
                )
            ),
        },
    }
    return plan


def build_home_channel_plan(
    *,
    ldap_uid: str,
    home_channel: Optional[str],
    open_ids: Sequence[str],
    hermes_dir: str,
) -> dict[str, Any]:
    """O2 将写 FEISHU_HOME_CHANNEL + platforms.feishu.home_channel。"""
    # 优先 oc_*；否则退到第一个 ou_*（与现网 .env 用法一致）
    channel = (home_channel or "").strip()
    if not channel:
        for oid in open_ids:
            if str(oid).startswith("oc_"):
                channel = str(oid)
                break
        if not channel and open_ids:
            channel = str(open_ids[0])
    return {
        "feishu_home_channel": channel or None,
        "target_env": {
            "path": f"{hermes_dir.rstrip('/')}/.env",
            "key": "FEISHU_HOME_CHANNEL",
            "value": channel or None,
            "action": "set" if channel else "defer_until_dm_chat_id",
        },
        "config_yaml": {
            "path": f"{hermes_dir.rstrip('/')}/config.yaml",
            "key_path": "platforms.feishu.home_channel",
            "value": (
                {"platform": "feishu", "chat_id": channel, "name": "Home"}
                if channel
                else None
            ),
            "action": "set" if channel else "defer_until_dm_chat_id",
            "note": "与 /sethome 真相源对齐；禁止默认指望事后手敲 /sethome",
        },
    }



# ---------------------------------------------------------------------------
# O4：compose up + health（可注入 runner；默认 dry 只列）
# ---------------------------------------------------------------------------

DEFAULT_HEALTH_PATHS: tuple[str, ...] = ("/health", "/")
DEFAULT_HEALTH_TIMEOUT_S = 2.0
DEFAULT_HEALTH_RETRIES = 3
DEFAULT_HEALTH_RETRY_SLEEP_S = 0.4


def health_probe_urls(
    api_base: str,
    *,
    paths: Sequence[str] = DEFAULT_HEALTH_PATHS,
) -> list[str]:
    """由 ``api_server.url`` 生成探活 URL 列表（去重保序）。"""
    base = (api_base or "").strip().rstrip("/")
    if not base:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        p = str(raw or "").strip() or "/"
        if not p.startswith("/"):
            p = "/" + p
        url = base if p == "/" else f"{base}{p}"
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def build_up_plan(
    *,
    compose_file: str,
    service_name: str,
    api_url: str,
    port: int,
    health_paths: Sequence[str] = DEFAULT_HEALTH_PATHS,
) -> dict[str, Any]:
    """O4 dry 计划：将执行的 up / health / 失败回滚说明（不执行）。"""
    compose_path = compose_file or "./docker-compose.fleet-unknown.yml"
    svc = service_name or "hermes-unknown"
    base = (api_url or "").rstrip("/") or (
        f"http://127.0.0.1:{port}" if port else "http://127.0.0.1:<port>"
    )
    probes = health_probe_urls(base, paths=health_paths)
    up_cmd = f"docker compose -f {compose_path} up -d {svc}"
    stop_cmd = f"docker compose -f {compose_path} stop {svc}"
    down_cmd = f"docker compose -f {compose_path} down"
    rollback = [
        "回滚（O4 容器级；overlay/种子文件见 O2/O3 备份）：",
        f"  {stop_cmd}",
        f"  # 若需拆掉网络/匿名卷: {down_cmd}",
        "  # 然后按 O3/O2 rollback 恢复 compose / overlay / .env（若本次一并 apply）",
        "  # 本工具不自动 userdel / 不删 profiles 数据",
    ]
    return {
        "phase": "O4",
        "compose_file": compose_path,
        "service": svc,
        "port": port,
        "api_base": base,
        "up_cmd": up_cmd,
        "stop_cmd": stop_cmd,
        "down_cmd": down_cmd,
        "health": {
            "api_base": base,
            "probe_urls": probes,
            "timeout_s": DEFAULT_HEALTH_TIMEOUT_S,
            "retries": DEFAULT_HEALTH_RETRIES,
            "note": "任一路探活 HTTP 2xx 即通过；超时/非 2xx → 结构化失败 + 回滚文案",
        },
        "rollback": rollback,
        "notes": [
            "默认 dry-run 只列出；--apply-up 才执行（可注入 compose_runner / health_get）",
            "单测勿依赖真 Docker daemon；生产 /data/hermes 须 --allow-production",
        ],
    }


def default_compose_runner(
    argv: Sequence[str],
    *,
    cwd: Optional[str] = None,
) -> dict[str, Any]:
    """真实 ``docker compose …`` 子进程（生产路径）；单测应注入 mock。"""
    try:
        proc = subprocess.run(
            list(argv),
            check=False,
            capture_output=True,
            text=True,
            cwd=cwd,
        )
    except FileNotFoundError as exc:
        return {
            "returncode": 127,
            "argv": list(argv),
            "stdout_tail": "",
            "stderr_tail": f"docker 不可用: {exc}",
            "error": "docker_not_found",
        }
    except OSError as exc:
        return {
            "returncode": 1,
            "argv": list(argv),
            "stdout_tail": "",
            "stderr_tail": str(exc)[-500:],
            "error": "os_error",
        }
    return {
        "returncode": int(proc.returncode),
        "argv": list(argv),
        "stdout_tail": (proc.stdout or "")[-800:],
        "stderr_tail": (proc.stderr or "")[-800:],
    }


def default_health_get(
    url: str,
    *,
    timeout: float = DEFAULT_HEALTH_TIMEOUT_S,
) -> dict[str, Any]:
    """HTTP GET 探活（stdlib urllib）；单测应注入 mock。"""
    import urllib.error
    import urllib.request

    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", None) or resp.getcode())
            body = resp.read(256)
            try:
                snip = body.decode("utf-8", errors="replace")
            except Exception:
                snip = ""
            return {
                "ok": 200 <= status < 300,
                "status": status,
                "url": url,
                "body_snip": snip[:200],
            }
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "status": int(exc.code),
            "url": url,
            "error": "http_error",
            "body_snip": str(exc)[:200],
        }
    except Exception as exc:
        return {
            "ok": False,
            "status": None,
            "url": url,
            "error": type(exc).__name__,
            "body_snip": str(exc)[:200],
        }


def probe_api_health(
    api_base: str,
    *,
    paths: Sequence[str] = DEFAULT_HEALTH_PATHS,
    timeout: float = DEFAULT_HEALTH_TIMEOUT_S,
    retries: int = DEFAULT_HEALTH_RETRIES,
    retry_sleep: float = DEFAULT_HEALTH_RETRY_SLEEP_S,
    health_get: Optional[Callable[..., dict[str, Any]]] = None,
) -> dict[str, Any]:
    """对 ``api_server`` 基址按路径列表探活；可注入 ``health_get(url)`` / ``(url, timeout=)``。"""
    import time

    urls = health_probe_urls(api_base, paths=paths)
    attempts: list[dict[str, Any]] = []
    if not urls:
        return {
            "ok": False,
            "error": "no_probe_urls",
            "message": "缺少 api_server.url，无法探活",
            "attempts": attempts,
        }

    def _call(url: str) -> dict[str, Any]:
        if health_get is None:
            return default_health_get(url, timeout=timeout)
        try:
            return health_get(url, timeout=timeout)
        except TypeError:
            return health_get(url)

    rounds = max(1, int(retries))
    for i in range(rounds):
        for url in urls:
            result = _call(url)
            entry = {"attempt": i + 1, **dict(result)}
            attempts.append(entry)
            if result.get("ok"):
                return {
                    "ok": True,
                    "url": url,
                    "status": result.get("status"),
                    "attempts": attempts,
                }
        if i + 1 < rounds and retry_sleep > 0:
            time.sleep(retry_sleep)
    return {
        "ok": False,
        "error": "health_failed",
        "message": f"探活失败（{rounds} 轮 × {len(urls)} URL）",
        "attempts": attempts,
    }


def build_planned_commands(
    *,
    ldap_uid: str,
    home_dir: str,
    hermes_dir: str,
    service_name: str,
    compose_file: str = "",
    api_url: str = "",
    port: int = 0,
) -> list[dict[str, str]]:
    """将执行的系统命令清单（O1 只列出，不执行）。"""
    compose_path = compose_file or f"./docker-compose.fleet-{ldap_uid}.yml"
    base = (api_url or "").rstrip("/") or (
        f"http://127.0.0.1:{port}" if port else "http://127.0.0.1:<port>"
    )
    return [
        {
            "step": "useradd",
            "cmd": (
                f"id {ldap_uid} >/dev/null 2>&1 || "
                f"useradd -m -d {home_dir} -s /bin/bash {ldap_uid}"
            ),
            "phase": "O3",
            "note": "Linux + --apply-host --run-useradd；Darwin/无二进制 → unsupported",
        },
        {
            "step": "seed_profile",
            "cmd": (
                f"mkdir -p {hermes_dir}/memories {hermes_dir}/logs {home_dir} && "
                f"# 最小 config.yaml / .env stub（无真密钥）"
            ),
            "phase": "O3",
        },
        {
            "step": "write_compose",
            "cmd": f"# 写三层挂载 compose → {compose_path}（服务 {service_name}）",
            "phase": "O3",
        },
        {
            "step": "compose_up",
            "cmd": f"docker compose -f {compose_path} up -d {service_name}",
            "phase": "O4",
        },
        {
            "step": "health",
            "cmd": (
                f"# 探活 {base}/health 或 {base}/ "
                f"（api_server.url；O4 --apply-up 执行）"
            ),
            "phase": "O4",
        },
        {
            "step": "compose_down_on_fail",
            "cmd": (
                f"docker compose -f {compose_path} stop {service_name}  "
                f"# 失败回滚；必要时 down"
            ),
            "phase": "O4",
            "note": "仅健康检查失败或回滚时执行",
        },
    ]


def plan_fleet_add(
    *,
    ldap_uid: str,
    display_name: str,
    open_ids: Sequence[str],
    overlay: Mapping[str, Any],
    tenant_user_ids: Sequence[str] = (),
    home_channel: Optional[str] = None,
    hub_only_feishu: bool = False,
    hub_only_api: bool = False,
    hermes_dir: Optional[str] = None,
    home_dir: Optional[str] = None,
    preferred_port: Optional[int] = None,
    extra_used_ports: Sequence[int] = (),
    app_id: str = "",
    code_dir: str = DEFAULT_CODE_DIR,
    venv_dir: str = DEFAULT_VENV_DIR,
    hermes_root: str = DEFAULT_HERMES_ROOT,
    hub_home: str = DEFAULT_HUB_HOME,
    hub_allow_all: bool = False,
    compose_file: Optional[str] = None,
    plugins_source_dir: Optional[str] = None,
    port_base: int = DEFAULT_PORT_BASE,
    port_ceiling: int = DEFAULT_PORT_CEILING,
) -> dict[str, Any]:
    """生成完整 dry-run 计划（结构化 dict，可供对话回显 / JSON 打印）。

    **零落盘**：不写 overlay、不 docker、不 useradd、不碰真实密钥文件。
    含 O3 种子计划与三层 compose YAML 草稿（仍不落盘）。
    """
    uid = str(ldap_uid or "").strip()
    name = str(display_name or "").strip()
    if not uid:
        raise FleetAddError("ldap_uid 必填")
    if not name:
        raise FleetAddError("display_name 必填")
    uid = validate_ldap_uid(uid)
    # 路径参数白名单（这些会拼进 useradd/compose 计划；apply 边界会重跑同规则）
    if hermes_dir:
        validate_host_path(hermes_dir, field="hermes_dir")
    if home_dir:
        validate_host_path(home_dir, field="home_dir")
    validate_host_path(hermes_root, field="hermes_root")
    validate_host_path(hub_home, field="hub_home")
    validate_host_path(code_dir, field="code_dir")
    validate_host_path(venv_dir, field="venv_dir")
    if compose_file:
        validate_host_path(compose_file, field="compose_file")
    if plugins_source_dir:
        validate_host_path(plugins_source_dir, field="plugins_source_dir")

    oids = _normalize_ids(open_ids)
    tids = _normalize_ids(tenant_user_ids)
    if not oids and not tids:
        raise FleetAddError(
            "至少提供一个飞书 ou_* 或 tenant user_id（冷用户可后补，但 O1 计划须有标识）"
        )

    fleet = pick_fleet_profiles(overlay)
    if uid in fleet:
        raise FleetAddError(f"fleet_profiles 已存在键 {uid!r}，拒绝覆盖")

    routing = pick_user_routing(overlay, app_id=app_id)
    existing_routes = routing.get("user_profile_routes") or {}
    if not isinstance(existing_routes, dict):
        existing_routes = {}
    for oid in oids:
        if oid in existing_routes:
            raise FleetAddError(
                f"user_profile_routes 已占用 {oid!r} → {existing_routes[oid]!r}"
            )

    used = extract_ports_from_fleet(fleet)
    used.extend(int(p) for p in extra_used_ports)
    port = allocate_port(
        used,
        preferred=preferred_port,
        port_base=port_base,
        port_ceiling=port_ceiling,
    )

    key_src, _raw_key = find_shared_api_key_source(fleet)
    api_key_meta = {
        "strategy": "reuse_shared_fleet_key",
        "source_profile": key_src,
        "placeholder": _REDACTED_KEY,
        "note": "舰队共用一把；输出永不回显真实 key；无现网源时 O2 须显式注入夹具/运维密钥",
    }

    resolved_hermes = hermes_dir or default_hermes_dir(uid, hermes_root)
    resolved_home = home_dir or default_home_dir(uid)

    card = build_person_card(
        ldap_uid=uid,
        display_name=name,
        port=port,
        api_key_placeholder=_REDACTED_KEY,
        hermes_dir=resolved_hermes,
        home_dir=resolved_home,
        hub_only_feishu=hub_only_feishu,
        hub_only_api=hub_only_api,
        hermes_root=hermes_root,
    )

    route_additions = {oid: uid for oid in oids}
    compose = build_compose_service_draft(
        ldap_uid=uid,
        port=port,
        hermes_dir=resolved_hermes,
        home_dir=resolved_home,
        code_dir=code_dir,
        venv_dir=venv_dir,
        hermes_root=hermes_root,
    )
    resolved_compose_file = (
        compose_file
        or default_compose_entity_path(
            uid, hermes_dir=resolved_hermes, hermes_root=hermes_root
        )
    )
    resolved_compose_link = default_compose_link_path(uid, hermes_root=hermes_root)
    compose_yaml = render_compose_yaml(
        compose,
        compose_project_comment=f"ldap_uid={uid} port={port}",
    )
    seed = build_seed_plan(
        ldap_uid=uid,
        hermes_dir=resolved_hermes,
        home_dir=resolved_home,
        compose_file=resolved_compose_file,
        port=port,
        compose_link=resolved_compose_link,
        hub_home=hub_home,
        code_dir=code_dir,
        hermes_root=hermes_root,
        plugins_source_dir=plugins_source_dir,
    )
    allowlist = build_allowlist_plan(
        ldap_uid=uid,
        open_ids=oids,
        tenant_user_ids=tids,
        hermes_dir=resolved_hermes,
        hub_home=hub_home,
        hub_allow_all=hub_allow_all,
    )
    home_ch = build_home_channel_plan(
        ldap_uid=uid,
        home_channel=home_channel,
        open_ids=oids,
        hermes_dir=resolved_hermes,
    )
    api_base = f"http://127.0.0.1:{port}"
    commands = build_planned_commands(
        ldap_uid=uid,
        home_dir=resolved_home,
        hermes_dir=resolved_hermes,
        service_name=compose["service"],
        compose_file=resolved_compose_file,
        api_url=api_base,
        port=port,
    )
    up_plan = build_up_plan(
        compose_file=resolved_compose_file,
        service_name=compose["service"],
        api_url=api_base,
        port=port,
    )

    # 叠加后的路由表预览（不修改入参）
    routes_preview = dict(existing_routes)
    routes_preview.update(route_additions)

    return {
        "mode": "dry-run",
        "phase": "O1",
        "ldap_uid": uid,
        "display_name": name,
        "notes": [
            "默认 dry-run：零落盘（不写 overlay / .env / compose，不 useradd，不 docker up）",
            "逻辑主键 = LDAP uid 短名（与现网容器 / HERMES_PROFILE 一致）；全名只作历史回退映射",
            "O2 --apply：人卡 + routes + FEISHU_ALLOWED_USERS（ou±tenant）+ home channel",
            "O3 --apply-host：种子 profiles/ + 三层 compose 实体与 compose/ 软链；useradd 默认只列（Mac unsupported）",
            "O4 --apply-up：docker compose up -d + 探活 api_server.url（可注入 mock；本计划不执行）",
        ],
        "person_card": card,
        "overlay_writes": {
            f"fleet_profiles.{uid}": card,
            "user_profile_routes_additions": route_additions,
            "user_profile_routes_preview": routes_preview,
            "feishu_app_id": app_id or None,
        },
        "api_key": api_key_meta,
        "port": {
            "allocated": port,
            "used_before": sorted(set(used)),
            "url": f"http://127.0.0.1:{port}",
        },
        "feishu_allowed_users": allowlist,
        "feishu_home_channel": home_ch,
        "compose": compose,
        "compose_file": resolved_compose_file,
        "compose_link": resolved_compose_link,
        "compose_yaml": compose_yaml,
        "seed": seed,
        "host_useradd": host_useradd_support(),
        "planned_commands": commands,
        "up": up_plan,
        "hub_only_flags": {
            "feishu": hub_only_feishu,
            "api": hub_only_api,
            "resolved_from_card": list(_hub_only_flags(card)),
        },
    }


def format_plan_text(plan: Mapping[str, Any]) -> str:
    """人类可读回显（对话 / CLI stdout）。"""
    import json

    lines: list[str] = []
    lines.append(f"# fleet_add {plan.get('phase')} · {plan.get('mode')}")
    lines.append(f"ldap_uid: {plan.get('ldap_uid')}")
    lines.append(f"display_name: {plan.get('display_name')}")
    lines.append("")
    for n in plan.get("notes") or []:
        lines.append(f"- {n}")
    lines.append("")
    lines.append("## 人卡草稿 (fleet_profiles)")
    lines.append(json.dumps(plan.get("person_card"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## user_profile_routes 增量")
    lines.append(
        json.dumps(
            (plan.get("overlay_writes") or {}).get("user_profile_routes_additions"),
            ensure_ascii=False,
            indent=2,
        )
    )
    lines.append("")
    lines.append("## 端口")
    lines.append(json.dumps(plan.get("port"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## FEISHU_ALLOWED_USERS 计划")
    lines.append(
        json.dumps(plan.get("feishu_allowed_users"), ensure_ascii=False, indent=2)
    )
    lines.append("")
    lines.append("## FEISHU_HOME_CHANNEL 计划")
    lines.append(
        json.dumps(plan.get("feishu_home_channel"), ensure_ascii=False, indent=2)
    )
    lines.append("")
    lines.append("## compose 三层挂载草稿")
    lines.append(json.dumps(plan.get("compose"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append(f"## compose 实体路径: {plan.get('compose_file')}")
    if plan.get("compose_link"):
        lines.append(f"## compose 软链路径: {plan.get('compose_link')} -> {plan.get('compose_file')}")
    lines.append("## compose YAML 预览")
    lines.append(str(plan.get("compose_yaml") or ""))
    lines.append("")
    lines.append("## O3 种子计划")
    lines.append(json.dumps(plan.get("seed"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## useradd 支持探测")
    lines.append(json.dumps(plan.get("host_useradd"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## O4 up + health 计划（本阶段不执行）")
    lines.append(json.dumps(plan.get("up"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## 将执行的命令（O3/O4；本阶段不执行）")
    for c in plan.get("planned_commands") or []:
        lines.append(f"- [{c.get('phase')}/{c.get('step')}] {c.get('cmd')}")
    lines.append("")
    lines.append("## api_key 策略（已脱敏）")
    lines.append(json.dumps(plan.get("api_key"), ensure_ascii=False, indent=2))
    return "\n".join(lines) + "\n"


def load_overlay_yaml(path: str) -> dict[str, Any]:
    """读 overlay YAML 为 dict；缺文件 → {}。不缓存、不写回。"""
    from pathlib import Path

    from owner import yaml_compat as yaml

    p = Path(path)
    if not p.is_file():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def merge_fixture_overlay(
    base: Mapping[str, Any],
    fixture: Mapping[str, Any],
) -> dict[str, Any]:
    """浅合并顶层键；``fleet_profiles`` / 路由深合并，便于测试夹具。"""
    out: dict[str, Any] = copy.deepcopy(dict(base))
    for k, v in fixture.items():
        if k == "fleet_profiles" and isinstance(v, dict):
            fp = out.setdefault("fleet_profiles", {})
            if not isinstance(fp, dict):
                fp = {}
                out["fleet_profiles"] = fp
            fp.update(copy.deepcopy(v))
        elif k == "feishu" and isinstance(v, dict):
            out["feishu"] = _deep_merge_dict(
                out.get("feishu") if isinstance(out.get("feishu"), dict) else {},
                v,
            )
        else:
            out[k] = copy.deepcopy(v)
    return out


def _deep_merge_dict(
    a: MutableMapping[str, Any], b: Mapping[str, Any]
) -> dict[str, Any]:
    result: dict[str, Any] = copy.deepcopy(dict(a))
    for k, v in b.items():
        if (
            k in result
            and isinstance(result[k], dict)
            and isinstance(v, dict)
        ):
            result[k] = _deep_merge_dict(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result



# ---------------------------------------------------------------------------
# O2 apply：写 overlay + allowlist + home（仍不 docker / useradd）
# ---------------------------------------------------------------------------

PathLike = str | Path

_PRODUCTION_ROOT_PREFIXES = (
    "/data/hermes",
)


def _ts_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def is_production_path(path: PathLike) -> bool:
    """粗判是否落在现网 ``/data/hermes`` 树（拒绝默认 apply）。"""
    try:
        resolved = str(Path(path).expanduser().resolve())
    except OSError:
        resolved = str(Path(path).expanduser())
    for prefix in _PRODUCTION_ROOT_PREFIXES:
        if resolved == prefix or resolved.startswith(prefix + os.sep):
            return True
    # 未存在的路径 resolve 仍可能落在 /data/hermes/...
    raw = str(path)
    for prefix in _PRODUCTION_ROOT_PREFIXES:
        if raw == prefix or raw.startswith(prefix + "/"):
            return True
    return False


def backup_file(path: Path, *, stamp: Optional[str] = None) -> Optional[str]:
    """若文件存在则复制为 ``.bak-fleet-add-<stamp>``；返回备份路径或 None。"""
    if not path.is_file():
        return None
    st = stamp or _ts_stamp()
    bak = path.with_name(path.name + f".bak-fleet-add-{st}")
    shutil.copy2(path, bak)
    return str(bak)


def read_dotenv_file(path: Path) -> dict[str, str]:
    """简易 .env 解析（不处理 export / 多行）；缺文件 → {}。"""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        val = value.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        values[key.strip()] = val
    return values


def merge_csv_ids(existing: str, additions: Sequence[str]) -> str:
    """CSV 去重合并，保序（先已有，后新增）。"""
    seen: set[str] = set()
    out: list[str] = []
    for part in str(existing or "").split(","):
        s = part.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    for a in additions:
        s = str(a or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return ",".join(out)


def upsert_dotenv_key(path: Path, key: str, value: str) -> dict[str, Any]:
    """设置或替换 .env 中的 ``key=value``；保留其它行与注释。缺文件则创建。

    返回 ``{path, key, created, changed}``。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    created = not path.is_file()
    lines: list[str] = []
    if not created:
        lines = path.read_text(encoding="utf-8").splitlines()
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    new_line = f"{key}={value}"
    found = False
    changed = created
    out_lines: list[str] = []
    for line in lines:
        if key_re.match(line):
            if line != new_line:
                changed = True
            out_lines.append(new_line)
            found = True
        else:
            out_lines.append(line)
    if not found:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append(new_line)
        changed = True
    text = "\n".join(out_lines)
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text, encoding="utf-8")
    return {"path": str(path), "key": key, "created": created, "changed": changed}


def deep_set_yaml(data: MutableMapping[str, Any], dotted: str, value: Any) -> None:
    """按 ``a.b.c`` 路径写入；中间缺省建 dict。"""
    parts = [p for p in dotted.split(".") if p]
    if not parts:
        raise FleetAddError("空 key_path")
    cur: MutableMapping[str, Any] = data
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = copy.deepcopy(value)


def load_yaml_dict(path: Path) -> dict[str, Any]:
    from owner import yaml_compat as yaml

    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def dump_yaml_dict(path: Path, data: Mapping[str, Any]) -> None:
    from owner import yaml_compat as yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(
        dict(data),
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    )
    path.write_text(text, encoding="utf-8")


def resolve_shared_api_key(
    overlay: Mapping[str, Any],
    *,
    explicit: Optional[str] = None,
) -> tuple[str, Optional[str]]:
    """返回 ``(api_key, source_uid)``；无源且无显式 → 报错。"""
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip(), None
    fleet = pick_fleet_profiles(overlay)
    src, key = find_shared_api_key_source(fleet)
    if key:
        return key, src
    raise FleetAddError(
        "apply 需要舰队共用 api_key：overlay 无人卡密钥且未传 shared_api_key"
    )


def _ensure_user_routing_slot(
    overlay: MutableMapping[str, Any],
    *,
    app_id: str = "",
) -> tuple[dict[str, Any], str]:
    """确保 ``user_routing`` dict 可写，返回 ``(user_routing, location_desc)``。"""
    feishu = overlay.setdefault("feishu", {})
    if not isinstance(feishu, dict):
        raise FleetAddError("overlay.feishu 不是 mapping，拒绝 apply")
    bots = feishu.get("bots")
    if isinstance(bots, dict) and bots:
        if app_id:
            bot = bots.setdefault(app_id, {})
            if not isinstance(bot, dict):
                raise FleetAddError(f"feishu.bots.{app_id} 不是 mapping")
            ur = bot.setdefault("user_routing", {})
            if not isinstance(ur, dict):
                raise FleetAddError(f"feishu.bots.{app_id}.user_routing 不是 mapping")
            return ur, f"feishu.bots.{app_id}.user_routing"
        if len(bots) == 1:
            only_id, only = next(iter(bots.items()))
            if not isinstance(only, dict):
                raise FleetAddError(f"feishu.bots.{only_id} 不是 mapping")
            ur = only.setdefault("user_routing", {})
            if not isinstance(ur, dict):
                raise FleetAddError(
                    f"feishu.bots.{only_id}.user_routing 不是 mapping"
                )
            return ur, f"feishu.bots.{only_id}.user_routing"
        raise FleetAddError("多 bot overlay 须指定 app_id 才能写 user_profile_routes")
    ur = feishu.setdefault("user_routing", {})
    if not isinstance(ur, dict):
        raise FleetAddError("feishu.user_routing 不是 mapping")
    return ur, "feishu.user_routing"


def apply_fleet_add(
    plan: Mapping[str, Any],
    *,
    overlay_path: PathLike,
    overlay: Optional[Mapping[str, Any]] = None,
    shared_api_key: Optional[str] = None,
    allow_production: bool = False,
    stamp: Optional[str] = None,
) -> dict[str, Any]:
    """按 O1 计划落盘（O2）：overlay + allowlist + home；不 docker、不 useradd。

    ``plan`` 须来自 ``plan_fleet_add``（或等价结构）。
    写盘前备份已有文件；结果含 ``rollback`` 说明。stdout/返回值中 api_key 脱敏。
    """
    uid = str(plan.get("ldap_uid") or "").strip()
    if not uid:
        raise FleetAddError("plan 缺少 ldap_uid")
    # apply 边界重验：plan 经对话/JSON 往返，不得信任 plan_fleet_add 已做过的校验
    uid = validate_ldap_uid(uid)
    _validate_person_docker_paths(plan.get("person_card"))

    overlay_p = Path(
        validate_host_path(overlay_path, field="overlay_path")
    ).expanduser()
    writes_meta = plan.get("overlay_writes") or {}
    allow = plan.get("feishu_allowed_users") or {}
    home_ch = plan.get("feishu_home_channel") or {}

    target_env_path = Path(
        validate_host_path(
            (allow.get("target_profile_env") or {}).get("path")
            or f"{DEFAULT_HERMES_ROOT}/profiles/{uid}/.env",
            field="plan.feishu_allowed_users.target_profile_env.path",
        )
    )
    hub_env_path = Path(
        validate_host_path(
            (allow.get("hub_env") or {}).get("path") or f"{DEFAULT_HUB_HOME}/.env",
            field="plan.feishu_allowed_users.hub_env.path",
        )
    )
    config_path = Path(
        validate_host_path(
            (home_ch.get("config_yaml") or {}).get("path")
            or f"{DEFAULT_HERMES_ROOT}/profiles/{uid}/config.yaml",
            field="plan.feishu_home_channel.config_yaml.path",
        )
    )

    paths_to_check = [overlay_p, target_env_path, hub_env_path, config_path]
    if not allow_production:
        bad = [str(p) for p in paths_to_check if is_production_path(p)]
        if bad:
            raise FleetAddError(
                "拒绝 apply 到疑似生产路径（/data/hermes/...）。"
                "请改用 temp/fixture 路径，或显式 allow_production=True / --allow-production。"
                f" 命中: {bad}"
            )

    base_overlay = (
        copy.deepcopy(dict(overlay))
        if overlay is not None
        else load_yaml_dict(overlay_p)
    )
    # 再跑冲突检查：以当前盘面为准
    replan_routes = pick_user_routing(
        base_overlay, app_id=str(writes_meta.get("feishu_app_id") or "")
    )
    existing_routes = replan_routes.get("user_profile_routes") or {}
    if not isinstance(existing_routes, dict):
        existing_routes = {}
    additions = writes_meta.get("user_profile_routes_additions") or {}
    if not isinstance(additions, dict):
        raise FleetAddError("plan.overlay_writes.user_profile_routes_additions 非法")
    for oid, target in additions.items():
        if oid in existing_routes and existing_routes[oid] != target:
            raise FleetAddError(
                f"apply 时 user_profile_routes 冲突 {oid!r} → "
                f"已有 {existing_routes[oid]!r}，计划 {target!r}"
            )
    fleet_now = pick_fleet_profiles(base_overlay)
    if uid in fleet_now:
        raise FleetAddError(f"apply 时 fleet_profiles 已存在键 {uid!r}，拒绝覆盖")

    api_key, key_src = resolve_shared_api_key(
        base_overlay, explicit=shared_api_key
    )

    person = copy.deepcopy(plan.get("person_card") or {})
    if not isinstance(person, dict):
        raise FleetAddError("plan.person_card 非法")
    api_server = person.setdefault("api_server", {})
    if not isinstance(api_server, dict):
        raise FleetAddError("person_card.api_server 非法")
    api_server["api_key"] = api_key

    st = stamp or _ts_stamp()
    backups: dict[str, Optional[str]] = {}
    written: list[dict[str, Any]] = []

    # --- overlay ---
    backups["overlay"] = backup_file(overlay_p, stamp=st)
    mut = copy.deepcopy(base_overlay)
    fp = mut.setdefault("fleet_profiles", {})
    if not isinstance(fp, dict):
        raise FleetAddError("overlay.fleet_profiles 不是 mapping")
    fp[uid] = person
    ur, ur_loc = _ensure_user_routing_slot(
        mut, app_id=str(writes_meta.get("feishu_app_id") or "")
    )
    routes = ur.setdefault("user_profile_routes", {})
    if not isinstance(routes, dict):
        raise FleetAddError(f"{ur_loc}.user_profile_routes 不是 mapping")
    routes.update({str(k): str(v) for k, v in additions.items()})
    dump_yaml_dict(overlay_p, mut)
    written.append(
        {
            "kind": "overlay",
            "path": str(overlay_p),
            "fleet_profiles_key": uid,
            "routes_added": dict(additions),
            "user_routing_at": ur_loc,
        }
    )

    # --- allowlist .env（目标 + Hub）---
    members = list(allow.get("members") or [])
    target_action = (allow.get("target_profile_env") or {}).get("action")
    if members and target_action != "skip":
        backups["target_env"] = backup_file(target_env_path, stamp=st)
        existing = read_dotenv_file(target_env_path).get("FEISHU_ALLOWED_USERS", "")
        merged = merge_csv_ids(existing, members)
        meta = upsert_dotenv_key(target_env_path, "FEISHU_ALLOWED_USERS", merged)
        meta["kind"] = "target_allowlist"
        meta["value_csv"] = merged
        written.append(meta)

    hub_info = allow.get("hub_env") or {}
    hub_action = hub_info.get("action")
    if members and hub_action == "merge_into_existing":
        # 安全网：计划未标 skip 时再读 Hub .env；ALLOW_ALL 则绝不创建/改写白名单
        live_hub = read_dotenv_file(hub_env_path)
        if hub_env_indicates_allow_all(live_hub):
            detected = [
                key
                for key in _HUB_ALLOW_ALL_ENV_KEYS
                if _env_truthy(live_hub.get(key))
            ]
            written.append(
                {
                    "kind": "hub_allowlist",
                    "path": str(hub_env_path),
                    "skipped": True,
                    "reason": "hub_allow_all_detected_at_apply",
                    "detected_keys": detected,
                }
            )
        else:
            backups["hub_env"] = backup_file(hub_env_path, stamp=st)
            existing = live_hub.get("FEISHU_ALLOWED_USERS", "")
            merged = merge_csv_ids(existing, members)
            meta = upsert_dotenv_key(hub_env_path, "FEISHU_ALLOWED_USERS", merged)
            meta["kind"] = "hub_allowlist"
            meta["value_csv"] = merged
            written.append(meta)
    elif hub_action == "skip_hub_allow_all_documented":
        written.append(
            {
                "kind": "hub_allowlist",
                "path": str(hub_env_path),
                "skipped": True,
                "reason": hub_info.get("allow_all_reason") or "hub_allow_all",
            }
        )

    # --- home channel：.env + config.yaml ---
    channel = home_ch.get("feishu_home_channel")
    env_action = (home_ch.get("target_env") or {}).get("action")
    if channel and env_action == "set":
        if "target_env" not in backups:
            backups["target_env"] = backup_file(target_env_path, stamp=st)
        meta = upsert_dotenv_key(
            target_env_path, "FEISHU_HOME_CHANNEL", str(channel)
        )
        meta["kind"] = "target_home_channel_env"
        meta["value"] = str(channel)
        written.append(meta)

    cfg_action = (home_ch.get("config_yaml") or {}).get("action")
    cfg_value = (home_ch.get("config_yaml") or {}).get("value")
    if channel and cfg_action == "set" and cfg_value:
        backups["target_config"] = backup_file(config_path, stamp=st)
        cfg = load_yaml_dict(config_path)
        deep_set_yaml(cfg, "platforms.feishu.home_channel", cfg_value)
        dump_yaml_dict(config_path, cfg)
        written.append(
            {
                "kind": "target_home_channel_config",
                "path": str(config_path),
                "key_path": "platforms.feishu.home_channel",
                "value": copy.deepcopy(cfg_value),
            }
        )

    rollback_steps = [
        "回滚（O2 文件级；不涉及容器）：",
    ]
    for label, bak in backups.items():
        if bak:
            # 原路径映射
            orig = {
                "overlay": str(overlay_p),
                "target_env": str(target_env_path),
                "hub_env": str(hub_env_path),
                "target_config": str(config_path),
            }.get(label, "?")
            rollback_steps.append(f"  cp {bak} {orig}")
        else:
            # 新文件：删掉本次新增键 / 文件
            if label == "overlay":
                rollback_steps.append(
                    f"  # overlay 原先不存在：可删 {overlay_p} 或手删 fleet_profiles.{uid} 与新增 routes"
                )
            elif label == "target_env":
                rollback_steps.append(
                    f"  # 目标 .env 原先不存在：可删 {target_env_path} 或手删 FEISHU_* 键"
                )
            elif label == "hub_env":
                rollback_steps.append(
                    f"  # Hub .env 无备份：从 FEISHU_ALLOWED_USERS 去掉 {members}"
                )
            elif label == "target_config":
                rollback_steps.append(
                    f"  # config.yaml 原先不存在：可删 {config_path} 或去掉 platforms.feishu.home_channel"
                )
    rollback_steps.append(
        "  # O2 未起容器 / 未 useradd；无需 docker compose down 或 userdel"
    )

    # 脱敏人卡预览
    card_preview = copy.deepcopy(person)
    if isinstance(card_preview.get("api_server"), dict):
        card_preview["api_server"]["api_key"] = _REDACTED_KEY

    return {
        "mode": "apply",
        "phase": "O2",
        "ldap_uid": uid,
        "display_name": plan.get("display_name"),
        "stamp": st,
        "backups": backups,
        "written": written,
        "rollback": rollback_steps,
        "person_card_written": card_preview,
        "api_key": {
            "strategy": "reuse_shared_fleet_key",
            "source_profile": key_src,
            "placeholder": _REDACTED_KEY,
            "note": "真实 key 已写入 overlay 人卡；本结果永不回显",
        },
        "notes": [
            "O2 已写 overlay + allowlist + home；未 compose up、未 useradd",
            "Hub 改 allowlist 后通常需 reload/重启 gateway 才生效（见设计 F3）",
        ],
    }


def format_apply_text(result: Mapping[str, Any]) -> str:
    """apply 结果人类可读回显（密钥已脱敏）。"""
    import json

    lines: list[str] = []
    lines.append(f"# fleet_add {result.get('phase')} · {result.get('mode')}")
    lines.append(f"ldap_uid: {result.get('ldap_uid')}")
    lines.append(f"display_name: {result.get('display_name')}")
    lines.append(f"stamp: {result.get('stamp')}")
    lines.append("")
    for n in result.get("notes") or []:
        lines.append(f"- {n}")
    lines.append("")
    lines.append("## 已写文件")
    lines.append(json.dumps(result.get("written"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## 备份")
    lines.append(json.dumps(result.get("backups"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## 回滚")
    for step in result.get("rollback") or []:
        lines.append(step if str(step).startswith(" ") or str(step).startswith("回滚") else f"- {step}")
    lines.append("")
    lines.append("## 人卡（脱敏）")
    lines.append(
        json.dumps(result.get("person_card_written"), ensure_ascii=False, indent=2)
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# O3：宿主机种子 + 三层 compose 文件（默认 dry；--apply-host 落盘；不上容器）
# ---------------------------------------------------------------------------


def apply_fleet_add_host(
    plan: Mapping[str, Any],
    *,
    allow_production: bool = False,
    run_useradd: bool = False,
    stamp: Optional[str] = None,
    mock_useradd: bool = False,
) -> dict[str, Any]:
    """O3：按计划种子 ``profiles/<uid>``、写三层 compose 文件；可选 useradd。

    - 默认仍应先经 CLI dry-run 看计划；本函数才真正写目录/文件。
    - 拒绝 ``/data/hermes`` 除非 ``allow_production=True``。
    - ``useradd``：仅当 ``run_useradd=True`` 且本机支持时执行；Darwin / 无二进制 →
      ``status=unsupported``；``mock_useradd=True`` 时在结果里记模拟成功（单测用）。
    - **不** ``docker compose up``（O4）。
    """
    uid = str(plan.get("ldap_uid") or "").strip()
    if not uid:
        raise FleetAddError("plan 缺少 ldap_uid")
    # apply 边界重验（plan 可能经对话/JSON 往返）
    uid = validate_ldap_uid(uid)

    seed = plan.get("seed") or {}
    if not isinstance(seed, dict):
        raise FleetAddError("plan.seed 非法")
    compose_file = str(plan.get("compose_file") or seed.get("files", [{}])[-1].get("path") or "")
    if not compose_file:
        raise FleetAddError("plan 缺少 compose_file")
    compose_link = str(plan.get("compose_link") or "")
    if not compose_link:
        for f in seed.get("files") or []:
            if isinstance(f, dict) and f.get("kind") == "compose_symlink" and f.get("path"):
                compose_link = str(f["path"])
                break
    compose_yaml = str(plan.get("compose_yaml") or "")
    if not compose_yaml.strip():
        # 容错：从 draft 重渲
        draft = plan.get("compose") or {}
        if not isinstance(draft, dict):
            raise FleetAddError("plan.compose / compose_yaml 皆缺")
        compose_yaml = render_compose_yaml(draft)

    # 守卫：禁止单挂 home
    vols = list((plan.get("compose") or {}).get("volumes") or [])
    if vols:
        has_hermes = any("/root/.hermes" in str(v) for v in vols)
        has_root = any(str(v).rstrip().endswith(":/root") for v in vols)
        if has_root and not has_hermes:
            raise FleetAddError("拒绝单挂 /home→/root 的 compose（须三层）")

    dirs = [str(d) for d in (seed.get("directories") or [])]
    # apply 边界重验：所有将写盘/进命令的路径过白名单（拒注入，先于任何写盘）
    compose_file = validate_host_path(compose_file, field="plan.compose_file")
    if compose_link:
        compose_link = validate_host_path(compose_link, field="plan.compose_link")
    for i, d in enumerate(dirs):
        validate_host_path(d, field=f"plan.seed.directories[{i}]")
    plugins_plan = seed.get("plugins") if isinstance(seed.get("plugins"), dict) else None
    plugins_src_path: Optional[str] = None
    plugins_dst_path: Optional[str] = None
    image_hub_target = DEFAULT_IMAGE_HUB_CONTAINER
    image_hub_host_src: Optional[str] = None
    if plugins_plan:
        if plugins_plan.get("source_dir"):
            plugins_src_path = validate_host_path(
                plugins_plan["source_dir"], field="plan.seed.plugins.source_dir"
            )
        if plugins_plan.get("target_dir"):
            plugins_dst_path = validate_host_path(
                plugins_plan["target_dir"], field="plan.seed.plugins.target_dir"
            )
        img_cfg = plugins_plan.get("image_hub_symlink")
        if isinstance(img_cfg, dict):
            if img_cfg.get("target"):
                image_hub_target = validate_host_path(
                    img_cfg["target"],
                    field="plan.seed.plugins.image_hub_symlink.target",
                )
            if img_cfg.get("host_source"):
                image_hub_host_src = validate_host_path(
                    img_cfg["host_source"],
                    field="plan.seed.plugins.image_hub_symlink.host_source",
                )
    paths_to_check = [Path(compose_file), *[Path(d) for d in dirs]]
    if compose_link:
        paths_to_check.append(Path(compose_link))
    if plugins_dst_path:
        paths_to_check.append(Path(plugins_dst_path))
    # 也检查 person_card docker paths
    person = plan.get("person_card") or {}
    docker = person.get("docker") if isinstance(person, dict) else {}
    if isinstance(docker, dict):
        _validate_person_docker_paths(person)
        for k in ("hermes_dir", "home_dir"):
            if docker.get(k):
                paths_to_check.append(Path(str(docker[k])))

    if not allow_production:
        bad = [str(p) for p in paths_to_check if is_production_path(p)]
        if bad:
            raise FleetAddError(
                "拒绝 apply-host 到疑似生产路径（/data/hermes/...）。"
                "请改用 temp/fixture 路径，或显式 allow_production=True / --allow-production。"
                f" 命中: {bad}"
            )

    st = stamp or _ts_stamp()
    created_dirs: list[str] = []
    written: list[dict[str, Any]] = []
    backups: dict[str, Optional[str]] = {}

    for d in dirs:
        p = Path(d)
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
            created_dirs.append(str(p))
        else:
            p.mkdir(parents=True, exist_ok=True)

    # 最小种子文件（create_if_missing）
    hermes_dir = ""
    if isinstance(docker, dict):
        hermes_dir = str(docker.get("hermes_dir") or "")
    if not hermes_dir:
        for d in dirs:
            if "/profiles/" in d.replace("\\", "/") and not d.rstrip("/").endswith(
                ("memories", "logs", "plugins")
            ):
                # 取最短的 profiles 路径当 hermes_dir
                if not hermes_dir or len(d) < len(hermes_dir):
                    hermes_dir = d

    config_path = Path(hermes_dir) / "config.yaml" if hermes_dir else None
    env_path = Path(hermes_dir) / ".env" if hermes_dir else None

    if config_path is not None:
        if not config_path.is_file():
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(minimal_profile_config_yaml(), encoding="utf-8")
            written.append(
                {
                    "kind": "minimal_config",
                    "path": str(config_path),
                    "created": True,
                }
            )
        else:
            written.append(
                {
                    "kind": "minimal_config",
                    "path": str(config_path),
                    "created": False,
                    "skipped": "already_exists",
                }
            )

    if env_path is not None:
        if not env_path.is_file():
            env_path.parent.mkdir(parents=True, exist_ok=True)
            env_path.write_text(minimal_profile_dotenv_stub(), encoding="utf-8")
            written.append(
                {
                    "kind": "dotenv_stub",
                    "path": str(env_path),
                    "created": True,
                }
            )
        else:
            written.append(
                {
                    "kind": "dotenv_stub",
                    "path": str(env_path),
                    "created": False,
                    "skipped": "already_exists",
                }
            )

    # v3 外部插件 + image-hub 软链种子（幂等补缺，不覆盖已有）
    plugins_result: Optional[dict[str, Any]] = None
    if hermes_dir or plugins_dst_path:
        resolved_dst = Path(plugins_dst_path) if plugins_dst_path else (Path(hermes_dir) / "plugins")
        resolved_src = (
            Path(plugins_src_path)
            if plugins_src_path
            else (Path(DEFAULT_HUB_HOME) / "plugins")
        )
        plugins_result = seed_profile_plugins(
            source_dir=resolved_src,
            target_dir=resolved_dst,
            image_hub_target=image_hub_target,
            image_hub_host_source=Path(image_hub_host_src) if image_hub_host_src else None,
        )

    # compose 实体
    compose_p = Path(compose_file)
    backups["compose"] = backup_file(compose_p, stamp=st)
    compose_p.parent.mkdir(parents=True, exist_ok=True)
    compose_p.write_text(compose_yaml, encoding="utf-8")
    written.append(
        {
            "kind": "compose_yaml",
            "path": str(compose_p),
            "service": (plan.get("compose") or {}).get("service"),
            "volumes": list((plan.get("compose") or {}).get("volumes") or []),
        }
    )

    # compose/ 下软链指向实体（与现网 13 人布局一致）
    link_p: Optional[Path] = Path(compose_link) if compose_link else None
    if link_p is not None and str(link_p) != str(compose_p):
        link_p.parent.mkdir(parents=True, exist_ok=True)
        target_s = str(compose_p.resolve()) if not compose_p.is_absolute() else str(compose_p)
        if link_p.is_symlink():
            cur = os.readlink(link_p)
            if cur != target_s:
                link_p.unlink()
                os.symlink(target_s, link_p)
                written.append(
                    {
                        "kind": "compose_symlink",
                        "path": str(link_p),
                        "target": target_s,
                        "replaced": cur,
                        "created": True,
                    }
                )
            else:
                written.append(
                    {
                        "kind": "compose_symlink",
                        "path": str(link_p),
                        "target": target_s,
                        "created": False,
                        "skipped": "already_points_to_target",
                    }
                )
        elif link_p.exists():
            backups["compose_link"] = backup_file(link_p, stamp=st)
            link_p.unlink()
            os.symlink(target_s, link_p)
            written.append(
                {
                    "kind": "compose_symlink",
                    "path": str(link_p),
                    "target": target_s,
                    "created": True,
                    "replaced_file": True,
                }
            )
        else:
            os.symlink(target_s, link_p)
            written.append(
                {
                    "kind": "compose_symlink",
                    "path": str(link_p),
                    "target": target_s,
                    "created": True,
                }
            )

    # useradd：argv 由已重验的 uid/home_dir 重建（shell=False）。
    # 不执行、也不回显 plan 回传的 seed.host_commands 展示字符串（可能被篡改）。
    support = host_useradd_support()
    home_dir_u = str(docker.get("home_dir") or "") if isinstance(docker, dict) else ""
    useradd_result: dict[str, Any] = {
        "step": "useradd",
        "cmd": (
            f"id {uid} >/dev/null 2>&1 || "
            f"useradd -m -d {home_dir_u or '<home_dir>'} -s /bin/bash {uid}"
        ),
        "run_useradd_requested": bool(run_useradd),
        "mock": bool(mock_useradd),
        **support,
    }
    if mock_useradd:
        useradd_result["status"] = "mocked"
        useradd_result["executed"] = False
        useradd_result["note"] = "单测/夹具模拟：未调用真实 useradd"
    elif not run_useradd:
        useradd_result["status"] = "skipped_flag_off"
        useradd_result["executed"] = False
        useradd_result["note"] = "未传 run_useradd；仅列出命令（安全默认）"
    elif not support.get("supported"):
        useradd_result["status"] = "unsupported"
        useradd_result["executed"] = False
    elif not home_dir_u:
        useradd_result["status"] = "error"
        useradd_result["executed"] = False
        useradd_result["error"] = (
            "plan 缺少 person_card.docker.home_dir，无法安全重建 useradd argv"
        )
    else:
        check_argv = ["id", uid]
        useradd_argv = ["useradd", "-m", "-d", home_dir_u, "-s", "/bin/bash", uid]
        useradd_result["argv"] = list(useradd_argv)
        try:
            # 先 id 探测，不存在才 useradd（等价旧 `id … || useradd …`，shell=False）
            proc = subprocess.run(
                check_argv,
                check=False,
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0:
                useradd_result["already_exists"] = True
            else:
                proc = subprocess.run(
                    useradd_argv,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                useradd_result["already_exists"] = False
            useradd_result["executed"] = True
            useradd_result["returncode"] = proc.returncode
            useradd_result["status"] = "ok" if proc.returncode == 0 else "failed"
            if proc.returncode == 0 and os.path.isdir(home_dir_u):
                try:
                    import pwd as _pwd
                    pw = _pwd.getpwnam(uid)
                    if os.stat(home_dir_u).st_uid == 0:
                        os.chown(home_dir_u, pw.pw_uid, pw.pw_gid)
                        useradd_result["home_chowned"] = True
                except (ImportError, KeyError, OSError):
                    pass
            # 不回显可能含路径外的噪声过大 stderr 截断
            err = (proc.stderr or "").strip()
            if err:
                useradd_result["stderr_tail"] = err[-500:]
        except OSError as exc:
            useradd_result["executed"] = False
            useradd_result["status"] = "error"
            useradd_result["error"] = str(exc)

    rollback = [
        "回滚（O3 宿主机文件级；不 down 容器——本阶段未 up）：",
    ]
    if backups.get("compose"):
        rollback.append(f"  cp {backups['compose']} {compose_p}")
    else:
        rollback.append(f"  rm -f {compose_p}")
    if compose_link:
        if backups.get("compose_link"):
            rollback.append(f"  cp {backups['compose_link']} {compose_link}")
        else:
            rollback.append(f"  rm -f {compose_link}")
    for d in created_dirs:
        rollback.append(f"  # 本次新建目录（确认无其它数据后）: rm -rf {d}")
    for w in written:
        if w.get("kind") in ("minimal_config", "dotenv_stub") and w.get("created"):
            rollback.append(f"  rm -f {w['path']}")
    if plugins_result and (
        plugins_result.get("copied")
        or (plugins_result.get("metadata") or {}).get("copied")
        or (plugins_result.get("image_hub") or {}).get("created")
    ):
        rollback.append(
            f"  # 本次种子 plugins（确认无自定义插件后）: rm -rf {plugins_result['target_dir']}"
        )
    rollback.append(
        "  # useradd：若曾 --run-useradd 成功，需运维审慎 userdel（本工具不自动删用户）"
    )
    rollback.append("  # O3 未 docker compose up；无需 compose down")

    return {
        "mode": "apply-host",
        "phase": "O3",
        "ldap_uid": uid,
        "display_name": plan.get("display_name"),
        "stamp": st,
        "created_directories": created_dirs,
        "written": written,
        "plugins": plugins_result,
        "backups": backups,
        "useradd": useradd_result,
        "compose_file": str(compose_p),
        "compose_link": compose_link or None,
        "rollback": rollback,
        "notes": [
            "O3 已种子目录 + v3 外部插件 + 三层 compose 文件；未 docker up（O4）",
            "useradd 默认跳过；Linux 需 --run-useradd；Mac 为 unsupported",
            "禁止把真实密钥写入 compose / 种子模板",
        ],
    }


def format_host_apply_text(result: Mapping[str, Any]) -> str:
    """O3 apply-host 结果人类可读回显。"""
    import json

    lines: list[str] = []
    lines.append(f"# fleet_add {result.get('phase')} · {result.get('mode')}")
    lines.append(f"ldap_uid: {result.get('ldap_uid')}")
    lines.append(f"display_name: {result.get('display_name')}")
    lines.append(f"stamp: {result.get('stamp')}")
    lines.append(f"compose_file: {result.get('compose_file')}")
    if result.get("compose_link"):
        lines.append(f"compose_link: {result.get('compose_link')}")
    lines.append("")
    for n in result.get("notes") or []:
        lines.append(f"- {n}")
    lines.append("")
    lines.append("## 新建目录")
    lines.append(json.dumps(result.get("created_directories"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## 已写文件")
    lines.append(json.dumps(result.get("written"), ensure_ascii=False, indent=2))
    lines.append("")
    if result.get("plugins") is not None:
        lines.append("## plugins 种子")
        lines.append(json.dumps(result.get("plugins"), ensure_ascii=False, indent=2))
        lines.append("")
    lines.append("## useradd")
    lines.append(json.dumps(result.get("useradd"), ensure_ascii=False, indent=2))
    lines.append("")
    lines.append("## 回滚")
    for step in result.get("rollback") or []:
        lines.append(
            step
            if str(step).startswith(" ") or str(step).startswith("回滚")
            else f"- {step}"
        )
    return "\n".join(lines) + "\n"



# ---------------------------------------------------------------------------
# O4 apply：compose up + health（门闩 execute；可注入 mock）
# ---------------------------------------------------------------------------


def apply_fleet_add_up(
    plan: Mapping[str, Any],
    *,
    allow_production: bool = False,
    execute: bool = False,
    compose_runner: Optional[Callable[..., dict[str, Any]]] = None,
    health_get: Optional[Callable[..., dict[str, Any]]] = None,
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT_S,
    health_retries: int = DEFAULT_HEALTH_RETRIES,
    health_retry_sleep: float = DEFAULT_HEALTH_RETRY_SLEEP_S,
    health_paths: Sequence[str] = DEFAULT_HEALTH_PATHS,
    stamp: Optional[str] = None,
    require_compose_file: bool = True,
) -> dict[str, Any]:
    """O4：按计划 ``docker compose up -d`` + 探活 ``api_server.url``。

    - ``execute=False``（默认）：只返回将执行的 up/health/回滚说明（零副作用）。
    - ``execute=True``：经 ``compose_runner`` 起容器，再 ``health_get`` 探活。
      未注入时用真实 docker / urllib（单测务必注入 mock，勿依赖本机 daemon）。
    - 拒绝 ``/data/hermes`` 除非 ``allow_production=True``。
    - 健康失败：``ok=False`` + 结构化 ``error`` + 回滚步骤；并尝试 ``stop`` 服务
      （同样经 runner）。
    """
    uid = str(plan.get("ldap_uid") or "").strip()
    if not uid:
        raise FleetAddError("plan 缺少 ldap_uid")
    # apply 边界重验（plan 可能经对话/JSON 往返）
    uid = validate_ldap_uid(uid)
    _validate_person_docker_paths(plan.get("person_card"))

    up = plan.get("up")
    if not isinstance(up, dict) or not up.get("up_cmd"):
        # 容错：从 plan 字段重建
        compose_file = str(plan.get("compose_file") or "")
        draft = plan.get("compose") or {}
        service = str((draft.get("service") if isinstance(draft, dict) else None) or uid)
        port_info = plan.get("port") or {}
        port = int((port_info.get("allocated") if isinstance(port_info, dict) else None) or 0)
        person = plan.get("person_card") or {}
        api = person.get("api_server") if isinstance(person, dict) else {}
        api_url = ""
        if isinstance(api, dict):
            api_url = str(api.get("url") or "")
        if not api_url and isinstance(port_info, dict):
            api_url = str(port_info.get("url") or "")
        if not compose_file:
            raise FleetAddError("plan 缺少 compose_file / up")
        up = build_up_plan(
            compose_file=compose_file,
            service_name=service,
            api_url=api_url,
            port=port,
            health_paths=health_paths,
        )

    compose_file = str(up.get("compose_file") or plan.get("compose_file") or "")
    service = str(up.get("service") or uid)
    # apply 边界重验：compose 文件路径与服务名白名单（service 会进 docker argv）
    if compose_file:
        compose_file = validate_host_path(
            compose_file, field="plan.up.compose_file"
        )
    if not _SERVICE_TOKEN_RE.fullmatch(service):
        raise FleetAddError(
            f"plan 服务名含非法字符（白名单 ^[A-Za-z0-9_.-]+$）: {service!r}"
        )
    api_base = str(up.get("api_base") or "")
    port = int(up.get("port") or 0)
    up_cmd = str(up.get("up_cmd") or f"docker compose -f {compose_file} up -d {service}")
    stop_cmd = str(up.get("stop_cmd") or f"docker compose -f {compose_file} stop {service}")
    down_cmd = str(up.get("down_cmd") or f"docker compose -f {compose_file} down")
    rollback = list(up.get("rollback") or [])
    if not rollback:
        rollback = [
            "回滚（O4 容器级）：",
            f"  {stop_cmd}",
            f"  # 必要时: {down_cmd}",
        ]

    paths_to_check: list[Path] = []
    if compose_file:
        paths_to_check.append(Path(compose_file))
    person = plan.get("person_card") or {}
    docker = person.get("docker") if isinstance(person, dict) else {}
    if isinstance(docker, dict):
        for k in ("hermes_dir", "home_dir"):
            if docker.get(k):
                paths_to_check.append(Path(str(docker[k])))

    if not allow_production:
        bad = [str(p) for p in paths_to_check if is_production_path(p)]
        if bad:
            raise FleetAddError(
                "拒绝 apply-up 到疑似生产路径（/data/hermes/...）。"
                "请改用 temp/fixture 路径，或显式 allow_production=True / --allow-production。"
                f" 命中: {bad}"
            )

    st = stamp or _ts_stamp()
    planned = {
        "up_cmd": up_cmd,
        "health_probe_urls": list((up.get("health") or {}).get("probe_urls") or health_probe_urls(api_base)),
        "stop_cmd": stop_cmd,
        "down_cmd": down_cmd,
    }

    if not execute:
        return {
            "mode": "dry-run-up",
            "phase": "O4",
            "ok": True,
            "executed": False,
            "ldap_uid": uid,
            "display_name": plan.get("display_name"),
            "stamp": st,
            "compose_file": compose_file,
            "service": service,
            "port": port,
            "api_base": api_base,
            "planned": planned,
            "compose": None,
            "health": None,
            "rollback": rollback,
            "notes": [
                "O4 dry-run：未执行 docker / 未探活；见 planned 与 rollback",
                "加 --apply-up（execute=True）并注入/使用 runner 才会起容器",
            ],
            "error": None,
        }

    compose_p = Path(compose_file) if compose_file else None
    if require_compose_file and (compose_p is None or not compose_p.is_file()):
        err = {
            "code": "compose_file_missing",
            "message": f"compose 文件不存在: {compose_file!r}（先 O3 --apply-host）",
        }
        return {
            "mode": "apply-up",
            "phase": "O4",
            "ok": False,
            "executed": False,
            "ldap_uid": uid,
            "display_name": plan.get("display_name"),
            "stamp": st,
            "compose_file": compose_file,
            "service": service,
            "port": port,
            "api_base": api_base,
            "planned": planned,
            "compose": None,
            "health": None,
            "rollback": rollback,
            "notes": ["O4 中止：缺少 compose 文件"],
            "error": err,
        }

    runner = compose_runner or default_compose_runner
    # argv 形态：docker compose -f <file> up -d <service>
    up_argv = ["docker", "compose", "-f", compose_file, "up", "-d", service]
    try:
        compose_result = runner(up_argv)
    except TypeError:
        # 允许 mock(argv=...) 或 mock(cmd_str)
        try:
            compose_result = runner(up_cmd)
        except TypeError:
            compose_result = runner(list(up_argv))
    if not isinstance(compose_result, dict):
        compose_result = {"returncode": 1, "error": "invalid_runner_result", "raw": str(compose_result)[:200]}

    # 脱敏：不把可能的环境密钥塞进结果
    safe_compose = {
        "returncode": compose_result.get("returncode"),
        "argv": compose_result.get("argv") or up_argv,
        "stdout_tail": str(compose_result.get("stdout_tail") or "")[-800:],
        "stderr_tail": str(compose_result.get("stderr_tail") or "")[-800:],
    }
    if compose_result.get("error"):
        safe_compose["error"] = compose_result.get("error")

    _rc = safe_compose.get("returncode")
    if _rc is None or int(_rc) != 0:
        err = {
            "code": "compose_up_failed",
            "message": "docker compose up 失败",
            "returncode": safe_compose.get("returncode"),
            "stderr_tail": safe_compose.get("stderr_tail"),
        }
        return {
            "mode": "apply-up",
            "phase": "O4",
            "ok": False,
            "executed": True,
            "ldap_uid": uid,
            "display_name": plan.get("display_name"),
            "stamp": st,
            "compose_file": compose_file,
            "service": service,
            "port": port,
            "api_base": api_base,
            "planned": planned,
            "compose": safe_compose,
            "health": None,
            "rollback": rollback,
            "notes": [
                "O4 compose up 失败；未做健康探活",
                "按 rollback 停止残留容器（若有）",
            ],
            "error": err,
        }

    health = probe_api_health(
        api_base,
        paths=health_paths,
        timeout=health_timeout,
        retries=health_retries,
        retry_sleep=health_retry_sleep,
        health_get=health_get,
    )

    if health.get("ok"):
        return {
            "mode": "apply-up",
            "phase": "O4",
            "ok": True,
            "executed": True,
            "ldap_uid": uid,
            "display_name": plan.get("display_name"),
            "stamp": st,
            "compose_file": compose_file,
            "service": service,
            "port": port,
            "api_base": api_base,
            "planned": planned,
            "compose": safe_compose,
            "health": health,
            "rollback": rollback,
            "notes": [
                "O4 已 compose up 且探活通过",
                "回滚说明见 rollback（正常成功路径无需执行）",
            ],
            "error": None,
        }

    # 健康失败 → 尝试 stop
    stop_argv = ["docker", "compose", "-f", compose_file, "stop", service]
    try:
        stop_result = runner(stop_argv)
    except TypeError:
        try:
            stop_result = runner(stop_cmd)
        except TypeError:
            stop_result = {"returncode": 1, "error": "stop_runner_type"}
    if not isinstance(stop_result, dict):
        stop_result = {"returncode": 1, "raw": str(stop_result)[:200]}
    safe_stop = {
        "returncode": stop_result.get("returncode"),
        "argv": stop_result.get("argv") or stop_argv,
        "stderr_tail": str(stop_result.get("stderr_tail") or "")[-400:],
    }

    err = {
        "code": "health_failed",
        "message": health.get("message") or "探活失败",
        "health_error": health.get("error"),
        "attempts_tail": (health.get("attempts") or [])[-4:],
        "auto_stop": safe_stop,
    }
    rb = list(rollback)
    rb.insert(1, f"  # 已尝试自动: {' '.join(stop_argv)} → rc={safe_stop.get('returncode')}")
    return {
        "mode": "apply-up",
        "phase": "O4",
        "ok": False,
        "executed": True,
        "ldap_uid": uid,
        "display_name": plan.get("display_name"),
        "stamp": st,
        "compose_file": compose_file,
        "service": service,
        "port": port,
        "api_base": api_base,
        "planned": planned,
        "compose": safe_compose,
        "health": health,
        "rollback": rb,
        "notes": [
            "O4 探活失败；已尝试 compose stop",
            "请按 rollback 文案确认容器已停，再查 O2/O3 配置",
        ],
        "error": err,
    }


def format_up_apply_text(result: Mapping[str, Any]) -> str:
    """O4 apply-up / dry-run-up 结果人类可读回显。"""
    import json

    lines: list[str] = []
    lines.append(f"# fleet_add {result.get('phase')} · {result.get('mode')}")
    lines.append(f"ok: {result.get('ok')}")
    lines.append(f"executed: {result.get('executed')}")
    lines.append(f"ldap_uid: {result.get('ldap_uid')}")
    lines.append(f"display_name: {result.get('display_name')}")
    lines.append(f"stamp: {result.get('stamp')}")
    lines.append(f"compose_file: {result.get('compose_file')}")
    if result.get("compose_link"):
        lines.append(f"compose_link: {result.get('compose_link')}")
    lines.append(f"service: {result.get('service')}")
    lines.append(f"api_base: {result.get('api_base')}")
    lines.append("")
    for n in result.get("notes") or []:
        lines.append(f"- {n}")
    lines.append("")
    lines.append("## 计划命令")
    lines.append(json.dumps(result.get("planned"), ensure_ascii=False, indent=2))
    lines.append("")
    if result.get("compose") is not None:
        lines.append("## compose 执行")
        lines.append(json.dumps(result.get("compose"), ensure_ascii=False, indent=2))
        lines.append("")
    if result.get("health") is not None:
        lines.append("## health")
        lines.append(json.dumps(result.get("health"), ensure_ascii=False, indent=2))
        lines.append("")
    if result.get("error") is not None:
        lines.append("## error")
        lines.append(json.dumps(result.get("error"), ensure_ascii=False, indent=2))
        lines.append("")
    lines.append("## 回滚")
    for step in result.get("rollback") or []:
        lines.append(
            step
            if str(step).startswith(" ") or str(step).startswith("回滚")
            else f"- {step}"
        )
    return "\n".join(lines) + "\n"
