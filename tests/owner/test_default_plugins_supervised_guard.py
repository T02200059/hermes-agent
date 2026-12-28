"""守卫容器化子 profile（HERMES_SUPERVISED_CHILD=1 + HERMES_PROFILE）跳过 default_plugins 后台自安装。"""

from __future__ import annotations

from hermes_cli import default_plugins, default_plugins_ensure


def test_supervised_profile_child_skips_default_plugins(monkeypatch):
    monkeypatch.setenv("HERMES_SUPERVISED_CHILD", "1")
    monkeypatch.setenv("HERMES_PROFILE", "yangtb")

    assert default_plugins.refresh_in_background() is False
    assert default_plugins.spawn_install() is False
    step_res = default_plugins.step_install_default_plugins()
    assert step_res == {"ok": True, "skipped": "supervised-profile-child"}

    rc, payload = default_plugins_ensure.ensure_defaults(timeout=1.0)
    assert rc == default_plugins_ensure.ENSURE_EXIT_SKIPPED
    assert payload["state"] == "skipped"
