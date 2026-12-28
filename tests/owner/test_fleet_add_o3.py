"""C05 fleet_add O3：宿主机种子 + 三层挂载 compose（tmp；默认不 useradd / 不上容器）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from owner import yaml_compat as yaml

from owner.scripts import fleet_add as fleet_add_cli
from owner.scripts.fleet_add_lib import (
    FleetAddError,
    apply_fleet_add_host,
    build_compose_service_draft,
    host_useradd_support,
    plan_fleet_add,
    render_compose_yaml,
)

FIXTURE = Path(__file__).parent / "fixtures" / "fleet_add_overlay.yaml"


@pytest.fixture
def fixture_overlay() -> dict:
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.fixture
def staged(tmp_path, fixture_overlay):
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(
        yaml.safe_dump(fixture_overlay, allow_unicode=True),
        encoding="utf-8",
    )
    hermes_dir = tmp_path / "profiles" / "alice"
    home_dir = tmp_path / "home" / "alice"
    compose_file = hermes_dir / "docker-compose.yml"
    compose_link = tmp_path / "compose" / "docker-compose.fleet-alice.yml"
    return {
        "overlay_path": overlay_path,
        "hermes_dir": hermes_dir,
        "home_dir": home_dir,
        "compose_file": compose_file,
        "compose_link": compose_link,
        "tmp_path": tmp_path,
        "hermes_root": tmp_path,
        "code_dir": tmp_path / "code",
        "venv_dir": tmp_path / "venv-docker",
    }


def _plan(fixture_overlay, staged, **kwargs):
    return plan_fleet_add(
        ldap_uid=kwargs.get("ldap_uid", "alice"),
        display_name=kwargs.get("display_name", "爱丽丝"),
        open_ids=kwargs.get("open_ids", ["ou_alice"]),
        overlay=fixture_overlay,
        app_id="cli_fixture_app",
        hermes_dir=str(staged["hermes_dir"]),
        home_dir=str(staged["home_dir"]),
        hermes_root=str(staged["hermes_root"]),
        code_dir=str(staged["code_dir"]),
        venv_dir=str(staged["venv_dir"]),
        compose_file=str(staged["compose_file"]),
        hub_home=str(staged["tmp_path"] / "hub"),
    )


def test_compose_draft_three_layer_not_single_home():
    draft = build_compose_service_draft(
        ldap_uid="alice",
        port=26029,
        hermes_dir="/tmp/fa/profiles/alice",
        home_dir="/tmp/fa/home/alice",
        code_dir="/tmp/fa/code",
        venv_dir="/tmp/fa/venv-docker",
    )
    vols = draft["volumes"]
    assert any(v.endswith(":/data/hermes/hermes-agent:ro") for v in vols)
    assert not any(v.endswith(":/data/hermes/hermes-agent/venv:ro") for v in vols)
    assert any(v.endswith(":/data/hermes/cache:rw") and "/cache:" in v for v in vols)
    assert any(v.endswith(":/tmp:rw") and "/tmp/alice:" in v for v in vols)
    assert any(v.endswith(":/data/hermes/tools:ro") and "/tools:" in v for v in vols)
    assert any(v.endswith(":/data/hermes/installs:rw") and "/installs:" in v for v in vols)
    assert any(v.endswith(":/entrypoint.sh:ro") and "owner/docker/hermes-profile/entrypoint-fleet.sh" in v for v in vols)
    assert any(v.endswith(":/root:rw") and "home/alice" in v for v in vols)
    assert any(v.endswith(":/root/.hermes:rw") and "profiles/alice" in v for v in vols)
    assert any(v.endswith("/etc/hermes/overlay.yaml:ro") for v in vols)
    assert any(v.endswith(":/etc/hermes/inspect-ssh:ro") for v in vols)
    assert not any(v.endswith("/root/.ssh:ro") for v in vols)
    assert not any(v.endswith("/root/.ansible.cfg:ro") for v in vols)
    assert any("/inventory:" in v and v.endswith(":ro") for v in vols)
    assert any("/scripts:" in v and v.endswith(":ro") for v in vols)
    assert not any("/cron:" in v for v in vols)
    assert draft["tmpfs"] == ["/run/ansible-cp"]
    assert draft["service"] == "alice"
    assert draft["container_name"] == "hermes-alice"
    assert draft["environment"]["HERMES_OVERLAY_PATH"] == "/etc/hermes/overlay.yaml"
    assert draft["environment"]["ANSIBLE_CONFIG"] == "/etc/hermes/inspect-ssh/ansible.cfg"
    assert draft["environment"]["HERMES_SUPERVISED_CHILD"] == "1"
    assert draft["environment"]["API_SERVER_HOST"] == "0.0.0.0"
    assert draft["environment"]["OPENVIKING_ENDPOINT"] == "http://host.docker.internal:1933"
    assert "FEISHU_HOME_CHANNEL" not in draft["environment"]
    # tools/installs 必须在 profile 叠挂之后，且不要直接盖到 /root/.hermes/tools
    assert not any(":/root/.hermes/tools:" in v or ":/root/.hermes/installs:" in v for v in vols)
    # .hermes 必须排在 home 之后（叠挂）
    idx_root = next(i for i, v in enumerate(vols) if v.endswith(":/root:rw"))
    idx_hermes = next(i for i, v in enumerate(vols) if v.endswith(":/root/.hermes:rw"))
    assert idx_hermes > idx_root
    # 禁止「只有 home」语义
    assert len([v for v in vols if ":/root" in v]) >= 2


def test_render_compose_yaml_guards_single_home():
    draft = build_compose_service_draft(
        ldap_uid="alice",
        port=26029,
        hermes_dir="/tmp/p/alice",
        home_dir="/tmp/h/alice",
    )
    yaml_text = render_compose_yaml(draft)
    assert "profiles" in yaml_text or "/root/.hermes" in yaml_text
    assert ":ro" in yaml_text
    assert "FEISHU_CONNECTION_MODE: send_only" in yaml_text or "send_only" in yaml_text
    doc = yaml.safe_load(yaml_text)
    svc = doc["services"]["alice"]
    assert svc["container_name"] == "hermes-alice"
    vols = svc["volumes"]
    assert any("/root/.hermes" in v for v in vols)
    assert any(v.endswith(":/etc/hermes/inspect-ssh:ro") for v in vols)
    assert svc["tmpfs"] == ["/run/ansible-cp"]

    bad = dict(draft)
    bad["volumes"] = ["/tmp/h/alice:/root"]
    with pytest.raises(FleetAddError, match="三层|单挂"):
        render_compose_yaml(bad)


def test_plan_includes_seed_and_compose_yaml(fixture_overlay, staged):
    plan = _plan(fixture_overlay, staged)
    assert plan["compose_file"] == str(staged["compose_file"])
    assert plan["compose_link"] == str(staged["compose_link"])
    assert "services:" in plan["compose_yaml"]
    assert "/root/.hermes" in plan["compose_yaml"]
    assert "alice:" in plan["compose_yaml"]
    assert "hermes-alice" in plan["compose_yaml"]
    assert "standalone: true" in plan["seed"]["files"][0]["note"] or any(
        f.get("kind") == "minimal_config" for f in plan["seed"]["files"]
    )
    seed = plan["seed"]
    assert str(staged["hermes_dir"]) in seed["directories"]
    assert plan["host_useradd"]["status"] in {"unsupported", "available"}
    assert "fixture-shared-key" not in json.dumps(plan)


def test_apply_host_writes_dirs_and_compose(fixture_overlay, staged):
    plan = _plan(fixture_overlay, staged)
    result = apply_fleet_add_host(plan, stamp="o3t1", mock_useradd=True)
    assert result["mode"] == "apply-host"
    assert result["phase"] == "O3"
    assert staged["compose_file"].is_file()
    text = staged["compose_file"].read_text(encoding="utf-8")
    assert "/root/.hermes" in text
    assert ":ro" in text
    assert str(staged["home_dir"]) in text
    assert staged["hermes_dir"].is_dir()
    assert (staged["hermes_dir"] / "memories").is_dir()
    assert (staged["hermes_dir"] / "config.yaml").is_file()
    assert (staged["hermes_dir"] / ".env").is_file()
    env = (staged["hermes_dir"] / ".env").read_text(encoding="utf-8")
    assert "fixture-shared-key" not in env
    assert "FEISHU_APP_SECRET" not in env
    assert result["useradd"]["status"] == "mocked"
    assert result["useradd"]["executed"] is False
    cfg_text = (staged["hermes_dir"] / "config.yaml").read_text(encoding="utf-8")
    assert "standalone: true" in cfg_text
    cfg_doc = yaml.safe_load(cfg_text)
    assert cfg_doc["plugins"]["auto_apply"] is False
    assert cfg_doc["plugins"]["auto_update_check_hours"] == 0
    link = staged["compose_link"]
    assert link.is_symlink()
    assert Path(os.readlink(link)).name == "docker-compose.yml"
    assert Path(os.readlink(link)) == staged["compose_file"] or Path(os.readlink(link)).resolve() == staged["compose_file"].resolve()
    doc = yaml.safe_load(text)
    assert "alice" in doc["services"]
    assert doc["services"]["alice"]["container_name"] == "hermes-alice"
    vols = doc["services"]["alice"]["volumes"]
    assert any(v.endswith(":/etc/hermes/inspect-ssh:ro") for v in vols)
    assert (staged["hermes_root"] / "tmp" / "alice").is_dir()
    assert "OPENVIKING_ENDPOINT" in text
    # 无生产密钥泄漏
    assert "fixture-shared-key" not in json.dumps(result)


def test_apply_host_skips_useradd_by_default(fixture_overlay, staged):
    plan = _plan(fixture_overlay, staged)
    result = apply_fleet_add_host(plan, stamp="o3t2", run_useradd=False)
    assert result["useradd"]["executed"] is False
    assert result["useradd"]["status"] in {
        "skipped_flag_off",
        "unsupported",
    }


def test_apply_host_refuses_production(fixture_overlay):
    plan = plan_fleet_add(
        ldap_uid="alice",
        display_name="爱丽丝",
        open_ids=["ou_alice"],
        overlay=fixture_overlay,
        app_id="cli_fixture_app",
    )
    with pytest.raises(FleetAddError, match="生产路径"):
        apply_fleet_add_host(plan, allow_production=False)


def test_apply_host_idempotent_seed(fixture_overlay, staged):
    plan = _plan(fixture_overlay, staged)
    apply_fleet_add_host(plan, stamp="a", mock_useradd=True)
    # 预写非 stub 内容，第二次不得覆盖
    cfg = staged["hermes_dir"] / "config.yaml"
    cfg.write_text("model:\n  default: keep-me\n", encoding="utf-8")
    result = apply_fleet_add_host(plan, stamp="b", mock_useradd=True)
    assert "keep-me" in cfg.read_text(encoding="utf-8")
    skipped = [w for w in result["written"] if w.get("kind") == "minimal_config"]
    assert skipped and skipped[0].get("skipped") == "already_exists"


def test_cli_apply_host_on_tmp(staged, fixture_overlay):
    rc = fleet_add_cli.main(
        [
            "--ldap-uid",
            "alice",
            "--display-name",
            "爱丽丝",
            "--open-id",
            "ou_alice",
            "--overlay",
            str(staged["overlay_path"]),
            "--hermes-dir",
            str(staged["hermes_dir"]),
            "--home-dir",
            str(staged["home_dir"]),
            "--compose-file",
            str(staged["compose_file"]),
            "--hermes-root",
            str(staged["hermes_root"]),
            "--code-dir",
            str(staged["code_dir"]),
            "--venv-dir",
            str(staged["venv_dir"]),
            "--hub-home",
            str(staged["tmp_path"] / "hub"),
            "--app-id",
            "cli_fixture_app",
            "--apply-host",
            "--json",
        ]
    )
    assert rc == 0
    assert staged["compose_file"].is_file()
    doc = yaml.safe_load(staged["compose_file"].read_text(encoding="utf-8"))
    svc = doc["services"]["alice"]
    assert svc["container_name"] == "hermes-alice"
    vols = svc["volumes"]
    assert any("/root/.hermes" in v for v in vols)
    assert any(v.endswith(":/etc/hermes/inspect-ssh:ro") for v in vols)
    assert svc["tmpfs"] == ["/run/ansible-cp"]
    assert any(v.endswith(":ro") for v in vols)


def test_cli_dry_run_still_default_no_host_writes(staged, fixture_overlay):
    rc = fleet_add_cli.main(
        [
            "--ldap-uid",
            "alice",
            "--display-name",
            "爱丽丝",
            "--open-id",
            "ou_alice",
            "--overlay",
            str(staged["overlay_path"]),
            "--hermes-dir",
            str(staged["hermes_dir"]),
            "--home-dir",
            str(staged["home_dir"]),
            "--compose-file",
            str(staged["compose_file"]),
            "--app-id",
            "cli_fixture_app",
        ]
    )
    assert rc == 0
    assert not staged["compose_file"].exists()
    assert not staged["compose_link"].exists()
    assert not staged["hermes_dir"].exists()


def test_host_useradd_support_reports_platform():
    info = host_useradd_support()
    assert "system" in info
    assert info["status"] in {"unsupported", "available"}


def test_apply_host_seeds_v3_plugins_and_image_hub_symlink(fixture_overlay, staged):
    """v3 O3：从 Hub plugins/ 拷贝锁定版外部插件与 .install-metadata.json，
    跳过 lock/__pycache__，并将 image-hub 建为指向容器内代码仓 owner/image_hub 的软链。
    """
    hub_plugins = staged["tmp_path"] / "hub" / "plugins"
    (hub_plugins / "feishu" / "__pycache__").mkdir(parents=True)
    (hub_plugins / "feishu" / "adapter.py").write_text("# feishu\n", encoding="utf-8")
    (hub_plugins / "feishu" / "__pycache__" / "adapter.cpython-314.pyc").write_bytes(b"pyc")
    (hub_plugins / "openviking").mkdir(parents=True)
    (hub_plugins / "openviking" / "plugin.yaml").write_text("name: openviking\n", encoding="utf-8")
    # Hub 上的旧实体 image-hub 目录：O3 不应整目录拷贝，而应建指向容器内 owner/image_hub 的软链
    (hub_plugins / "image-hub").mkdir(parents=True)
    (hub_plugins / "image-hub" / "stale.txt").write_text("old", encoding="utf-8")
    (hub_plugins / ".install-metadata.json").write_text('{"feishu": {"pinned": true}}', encoding="utf-8")
    (hub_plugins / ".install-metadata.json.lock").write_text("", encoding="utf-8")
    (staged["code_dir"] / "owner" / "image_hub").mkdir(parents=True)

    plan = _plan(fixture_overlay, staged)
    assert str(staged["hermes_dir"] / "plugins") in plan["seed"]["directories"]
    assert plan["seed"]["plugins"]["source_dir"] == str(hub_plugins)

    result = apply_fleet_add_host(plan, stamp="plug1", mock_useradd=True)
    plug_res = result["plugins"]
    assert plug_res["source_status"] == "ok"
    assert plug_res["metadata"]["copied"] is True
    assert {c["name"] for c in plug_res["copied"]} == {"feishu", "openviking"}
    assert plug_res["image_hub"]["created"] is True

    dst_plugins = staged["hermes_dir"] / "plugins"
    assert (dst_plugins / "feishu" / "adapter.py").is_file()
    assert not (dst_plugins / "feishu" / "__pycache__").exists()
    assert (dst_plugins / "openviking" / "plugin.yaml").is_file()
    assert (dst_plugins / ".install-metadata.json").read_text(encoding="utf-8") == '{"feishu": {"pinned": true}}'
    assert not (dst_plugins / ".install-metadata.json.lock").exists()
    img_link = dst_plugins / "image-hub"
    assert img_link.is_symlink()
    assert os.readlink(img_link) == "/data/hermes/hermes-agent/owner/image_hub"

    # 幂等性：修改已有插件与 metadata 后二次执行，不得覆盖
    (dst_plugins / "feishu" / "adapter.py").write_text("# custom\n", encoding="utf-8")
    (dst_plugins / ".install-metadata.json").write_text('{"custom": true}', encoding="utf-8")
    result2 = apply_fleet_add_host(plan, stamp="plug2", mock_useradd=True)
    assert (dst_plugins / "feishu" / "adapter.py").read_text(encoding="utf-8") == "# custom\n"
    assert (dst_plugins / ".install-metadata.json").read_text(encoding="utf-8") == '{"custom": true}'
    assert result2["plugins"]["metadata"]["skipped"] == "already_exists"
    assert result2["plugins"]["image_hub"]["skipped"] == "already_exists"
    assert {s["name"] for s in result2["plugins"]["skipped"]} == {"feishu", "openviking"}


def test_apply_host_missing_plugins_source_warns_without_failing(fixture_overlay, staged):
    """Hub plugins/ 源目录不存在时优雅降级并输出 warning，不阻断 O3。"""
    plan = _plan(fixture_overlay, staged)
    result = apply_fleet_add_host(plan, stamp="plug_miss", mock_useradd=True)
    plug_res = result["plugins"]
    assert plug_res["source_status"] == "missing_source"
    assert plug_res["warnings"]
    assert (staged["hermes_dir"] / "plugins").is_dir()
