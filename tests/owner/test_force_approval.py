"""[owner] Tests for overlay.yaml ``force_approval`` human-only approval engine.

Covers:
- Builtin ``ssh_remote_power`` (standard, obfuscated, jump/nested ssh, systemctl --force /
  isolate, /proc/sysrq-trigger, ssh stdin pipe / here-string / heredoc)
- False-positive exemptions (``ssh host 'systemctl restart <svc>'``, ``last reboot``,
  ``journalctl | grep reboot``, ``sudo -l``, ``cat /proc/sysrq-trigger``)
- ``ssh_targets`` (IPv4/IPv6 CIDR, hostname glob, ``~/.ssh/config`` alias + Include resolution,
  ``-J`` / nested jump hosts, ``all`` / ``non_readonly`` / ``matching``, ``include_file_transfer``,
  ``once_only: false`` with ``session_scope: rule | host``)
- Strictest-rule-wins conflict resolution (approved subnet session does NOT wave through reboot)
- Custom ``rules`` (terminal / execute_code / malformed regex resilience)
- End-to-end ``approval.gate`` enforcement (cannot be bypassed by ``/yolo``, ``approvals.mode: off``,
  ``command_allowlist``, Smart Approval LLM, or unattended/cron/subagent auto-approve)
"""

from __future__ import annotations

import threading
import pytest

from owner.approval.force_approval import (
    match_forced_command_approval,
    match_forced_execute_code_approval,
    resolve_ssh_hostname,
)

_DEFAULT_POWER_CFG = {
    "enabled": True,
    "default_once_only": True,
    "resolve_ssh_config": True,
    "builtins": {
        "ssh_remote_power": {
            "enabled": True,
            "once_only": True,
            "include_ssh_stdin": True,
            "include_sysrq": True,
            "reason": "远程物理机重启/关机（SSH 强制人工审批）",
        }
    },
    "ssh_targets": [],
    "rules": [],
}


# ── Layer 1: Builtin ssh_remote_power ───────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "ssh node01 'sudo reboot'",
        "ssh -p 2222 -i ~/.ssh/id root@10.10.1.5 poweroff",
        "ssh -J bastion node02 'sudo shutdown -r now'",
        "ssh node01 'sudo init 6'",
        "ssh node01 'telinit 0'",
        "ssh node01 'sudo systemctl reboot'",
        "ssh node01 'systemctl poweroff'",
        "ssh node01 'systemctl halt'",
        "ssh node01 'systemctl kexec'",
        "ssh node01 're\"b\"oot'",
        "timeout 10 /usr/bin/ssh root@node01 'echo bye; sudo -n /sbin/reboot -f'",
        "ssh jump \"ssh 10.10.200.15 'sudo reboot'\"",
        "ssh node01 -tt -- sudo systemctl --force reboot",
        "ssh node01 'sudo systemctl -f --no-wall poweroff'",
        "ssh node01 'sudo systemctl isolate reboot.target'",
        "ssh node01 'sudo systemctl start poweroff.target'",
        "ssh node01 'echo b > /proc/sysrq-trigger'",
        "ssh node01 'echo o | sudo tee /proc/sysrq-trigger'",
        "ssh node01 'sudo sh -c \"echo b > /proc/sysrq-trigger\"'",
        "echo 'sudo reboot' | ssh node01",
        "echo 'sudo reboot' | tee /tmp/cmd.log | ssh node01",
        "printf 'sudo systemctl poweroff\\n' | ssh node01 bash -s",
        "ssh node01 <<< 'sudo reboot'",
        "ssh node01 <<'EOF'\necho ok\nsudo reboot\nEOF",
        "cat <<EOF | ssh node01\ninit 6\nEOF",
    ],
)
def test_ssh_remote_power_matches_all_host_reboot_forms(command):
    match = match_forced_command_approval(command, config_override=_DEFAULT_POWER_CFG)
    assert match is not None, f"Expected forced approval match for: {command}"
    assert match.once_only is True
    assert "builtin:ssh_remote_power" in match.rule_ids


@pytest.mark.parametrize(
    "command",
    [
        "ssh node01 'systemctl restart nginx'",
        "ssh node01 'sudo systemctl restart docker.service'",
        "ssh node01 'systemctl reload sshd'",
        "ssh node01 'systemctl stop myapp'",
        "ssh node01 'systemctl status reboot.target'",
        "ssh node01 'systemctl isolate multi-user.target'",
        "ssh node01 'last reboot'",
        "ssh node01 'journalctl -b -1 | grep -i reboot'",
        "ssh node01 'sudo -n -l /usr/bin/systemctl poweroff'",
        "ssh node01 'sudo -l systemctl reboot'",
        "ssh node01 'cat /proc/sysrq-trigger'",
        "ssh node01 'echo s > /proc/sysrq-trigger'",
        "ssh reboot-box uptime",
        "echo 'systemctl restart nginx' | ssh node01",
        "echo 'last reboot' | ssh node01",
        "ssh node01 <<'EOF'\nsystemctl restart docker\ngrep reboot /var/log/syslog\nEOF",
        "echo reboot | grep reboot",
        "ssh -G node01 sudo reboot",
        "ssh -V",
    ],
)
def test_ssh_remote_power_allows_service_restarts_and_readonly_queries(command):
    match = match_forced_command_approval(command, config_override=_DEFAULT_POWER_CFG)
    assert match is None, f"Unexpected forced approval match for: {command} -> {match}"


# ── Layer 2: ssh_targets (IP / CIDR / hostname glob / ~/.ssh/config) ────────


def test_ssh_targets_cidr_and_ssh_config_resolution(tmp_path):
    inc_dir = tmp_path / "conf.d"
    inc_dir.mkdir()
    (inc_dir / "gpu.conf").write_text(
        "Host gpu-*\n"
        "  HostName 10.10.200.88\n",
        encoding="utf-8",
    )
    ssh_cfg = tmp_path / "config"
    ssh_cfg.write_text(
        f"Include {inc_dir}/*.conf\n"
        "Host prod-db !prod-db-test\n"
        "  HostName 10.10.200.50\n"
        "Host dev-box\n"
        "  HostName 192.168.1.20\n",
        encoding="utf-8",
    )

    assert resolve_ssh_hostname("gpu-01", ssh_config_path=ssh_cfg) == "10.10.200.88"
    assert resolve_ssh_hostname("prod-db", ssh_config_path=ssh_cfg) == "10.10.200.50"
    assert resolve_ssh_hostname("prod-db-test", ssh_config_path=ssh_cfg) is None

    cfg = {
        "enabled": True,
        "resolve_ssh_config": True,
        "builtins": {"ssh_remote_power": {"enabled": True}},
        "ssh_targets": [
            {
                "id": "prod-subnet",
                "targets": ["10.10.200.0/24", "fd00:10::/32"],
                "mode": "all",
                "once_only": True,
                "reason": "生产物理机网段需人工审批",
            }
        ],
    }

    # Direct IP inside CIDR
    m1 = match_forced_command_approval("ssh root@10.10.200.15 uptime", config_override=cfg, ssh_config_path=ssh_cfg)
    assert m1 is not None and "ssh_target:prod-subnet" in m1.rule_ids

    # Resolved via ~/.ssh/config Include
    m2 = match_forced_command_approval("ssh gpu-01 'nvidia-smi'", config_override=cfg, ssh_config_path=ssh_cfg)
    assert m2 is not None and "gpu-01 → 10.10.200.88" in m2.description

    # IPv6 CIDR match
    m3 = match_forced_command_approval("ssh root@[fd00:10::5] uptime", config_override=cfg, ssh_config_path=ssh_cfg)
    assert m3 is not None

    # Jump host (-J) inside CIDR
    m4 = match_forced_command_approval("ssh -J 10.10.200.1 dev-box uptime", config_override=cfg, ssh_config_path=ssh_cfg)
    assert m4 is not None

    # Nested ssh inside CIDR
    m5 = match_forced_command_approval("ssh dev-box \"ssh 10.10.200.99 ls\"", config_override=cfg, ssh_config_path=ssh_cfg)
    assert m5 is not None

    # Outside CIDR
    assert match_forced_command_approval("ssh dev-box uptime", config_override=cfg, ssh_config_path=ssh_cfg) is None
    assert match_forced_command_approval("ssh 10.10.201.15 uptime", config_override=cfg, ssh_config_path=ssh_cfg) is None


def test_ssh_targets_modes_and_file_transfer():
    cfg = {
        "enabled": True,
        "resolve_ssh_config": False,
        "builtins": {"ssh_remote_power": {"enabled": False}},
        "ssh_targets": [
            {
                "id": "prod-readonly-exempt",
                "targets": ["10.10.200.0/24"],
                "mode": "non_readonly",
                "include_file_transfer": True,
                "once_only": False,
                "session_scope": "host",
                "reason": "生产网段写操作需审批",
            },
            {
                "id": "staging-matching",
                "targets": ["staging-*"],
                "mode": "matching",
                "include_commands": [r"\bsystemctl\s+restart\b"],
                "exclude_commands": [r"\bnginx\b"],
                "once_only": True,
                "reason": "预发环境服务重启需审批",
            },
        ],
    }

    # non_readonly: read-only commands pass
    assert match_forced_command_approval("ssh 10.10.200.10 'uptime && df -h && nvidia-smi'", config_override=cfg) is None
    assert match_forced_command_approval("ssh 10.10.200.10 'systemctl status docker'", config_override=cfg) is None

    # non_readonly: mutating command / redirect / interactive login / scp trigger
    m_mut = match_forced_command_approval("ssh 10.10.200.10 'systemctl restart docker'", config_override=cfg)
    assert m_mut is not None
    assert m_mut.once_only is False
    assert m_mut.pattern_key == "force_approval:ssh_target:prod-readonly-exempt:10.10.200.10"

    assert match_forced_command_approval("ssh 10.10.200.10 'echo x > /etc/hosts'", config_override=cfg) is not None
    assert match_forced_command_approval("ssh 10.10.200.10", config_override=cfg) is not None
    assert match_forced_command_approval("scp foo.conf root@10.10.200.10:/etc/", config_override=cfg) is not None
    assert match_forced_command_approval("rsync -av ./ 10.10.200.10:/data/", config_override=cfg) is not None
    assert match_forced_command_approval("scp foo.conf root@10.10.201.10:/etc/", config_override=cfg) is None

    # matching mode with exclude_commands
    assert match_forced_command_approval("ssh staging-01 'systemctl restart nginx'", config_override=cfg) is None
    assert match_forced_command_approval("ssh staging-01 'systemctl restart postgres'", config_override=cfg) is not None
    assert match_forced_command_approval("ssh staging-01 'uptime'", config_override=cfg) is None


# ── Layer 3: Custom rules & malformed regex resilience ──────────────────────


def test_custom_rules_terminal_execute_code_and_bad_regex():
    cfg = {
        "enabled": True,
        "builtins": {"ssh_remote_power": {"enabled": False}},
        "rules": [
            {
                "id": "broken-regex",
                "pattern": "[unclosed",
                "reason": "should not crash",
            },
            {
                "id": "internal-reboot-script",
                "pattern": r"\b(?:gpu-node-reset\.sh|ipmitool\b.*\bpower\s+(?:reset|cycle|off))\b",
                "exclude_pattern": r"(?:^|\s)--help(?:\s|$)|\bpower\s+status\b",
                "scope": "all",
                "once_only": True,
                "reason": "内部重启脚本需审批",
            },
        ],
    }

    assert match_forced_command_approval("./gpu-node-reset.sh --node 12", config_override=cfg) is not None
    assert match_forced_command_approval("./gpu-node-reset.sh --help", config_override=cfg) is None
    assert match_forced_command_approval("ipmitool -H 10.0.0.1 power reset", config_override=cfg) is not None
    assert match_forced_command_approval("ipmitool -H 10.0.0.1 power status", config_override=cfg) is None

    # execute_code scope match
    code_match = match_forced_execute_code_approval(
        "import subprocess\nsubprocess.run(['./gpu-node-reset.sh', '--node', '12'])",
        config_override=cfg,
    )
    assert code_match is not None and "rule:internal-reboot-script" in code_match.rule_ids


# ── End-to-End integration with approval.gate ───────────────────────────────


def test_gate_enforces_human_approval_even_under_yolo_mode_off_and_smart(monkeypatch):
    from approval import context as approval_ctx
    from approval import gate
    from approval import smart as approval_smart
    from owner.approval import force_approval

    session_key = "test-force-approval-yolo"
    gate.clear_session(session_key)
    token = approval_ctx.set_current_session_key(session_key)
    cli_token = approval_ctx.set_hermes_interactive_context(True)

    smart_calls: list[str] = []
    monkeypatch.setattr(approval_smart, "_smart_approve", lambda cmd, desc: (smart_calls.append(cmd), "approve")[1])
    monkeypatch.setattr(force_approval, "load_force_approval_config", lambda override=None: _DEFAULT_POWER_CFG)
    monkeypatch.setattr(approval_ctx, "_get_approval_mode", lambda: "smart")

    prompt_calls: list[tuple[str, str, dict]] = []

    def fake_cb(cmd, desc, **kwargs):
        prompt_calls.append((cmd, desc, kwargs))
        return "once"

    try:
        # 1. Enable /yolo on this session — MUST NOT bypass ssh remote reboot.
        gate.enable_session_yolo(session_key)

        res1 = gate.check_all_command_guards("ssh node01 'sudo reboot'", "local", approval_callback=fake_cb)
        assert res1["approved"] is True
        assert res1.get("user_approved") is True
        assert len(prompt_calls) == 1
        assert prompt_calls[0][2].get("allow_session") is False
        assert prompt_calls[0][2].get("allow_permanent") is False
        assert smart_calls == []  # Smart LLM was completely bypassed

        # 2. Second invocation MUST prompt again (once_only=True, no session cache).
        res2 = gate.check_all_command_guards("ssh node02 'sudo reboot'", "local", approval_callback=fake_cb)
        assert res2["approved"] is True
        assert len(prompt_calls) == 2

        # 3. User denial blocks execution.
        deny_res = gate.check_all_command_guards(
            "ssh node03 'sudo poweroff'", "local", approval_callback=lambda c, d, **kw: "deny"
        )
        assert deny_res["approved"] is False
        assert deny_res.get("outcome") == "denied"

        # 4. approvals.mode: off MUST NOT bypass either.
        monkeypatch.setattr(approval_ctx, "_get_approval_mode", lambda: "off")
        res3 = gate.check_all_command_guards("ssh node01 'systemctl reboot'", "local", approval_callback=fake_cb)
        assert res3["approved"] is True
        assert len(prompt_calls) == 3

        # 5. Service restart (`systemctl restart xxx`) IS allowed under /yolo without prompting.
        svc_res = gate.check_all_command_guards(
            "ssh node01 'systemctl restart nginx'", "local", approval_callback=fake_cb
        )
        assert svc_res["approved"] is True
        assert len(prompt_calls) == 3  # No prompt fired

        # 6. Local host reboot remains hardline-blocked (cannot be approved).
        local_res = gate.check_all_command_guards("sudo reboot", "local", approval_callback=fake_cb)
        assert local_res["approved"] is False
        assert local_res.get("hardline") is True
        assert len(prompt_calls) == 3
    finally:
        gate.clear_session(session_key)
        approval_ctx.reset_hermes_interactive_context(cli_token)
        approval_ctx.reset_current_session_key(token)


def test_gate_strictest_rule_wins_when_subnet_approved_in_session(monkeypatch):
    """Approving a subnet rule (`once_only: false`) for a session MUST NOT wave through reboot."""
    from approval import context as approval_ctx
    from approval import gate
    from owner.approval import force_approval

    cfg = {
        "enabled": True,
        "resolve_ssh_config": False,
        "builtins": {"ssh_remote_power": {"enabled": True, "once_only": True}},
        "ssh_targets": [
            {
                "id": "prod",
                "targets": ["10.10.200.0/24"],
                "mode": "all",
                "once_only": False,
                "session_scope": "rule",
                "reason": "生产网段 SSH",
            }
        ],
    }

    session_key = "test-force-approval-strictest"
    gate.clear_session(session_key)
    token = approval_ctx.set_current_session_key(session_key)
    cli_token = approval_ctx.set_hermes_interactive_context(True)
    monkeypatch.setattr(force_approval, "load_force_approval_config", lambda override=None: cfg)
    monkeypatch.setattr(approval_ctx, "_get_approval_mode", lambda: "manual")

    prompts: list[str] = []

    def approve_session_cb(cmd, desc, **kwargs):
        prompts.append(cmd)
        return "session"

    try:
        gate.enable_session_yolo(session_key)
        # First ordinary command in subnet prompts and stores session grant for `prod`.
        r1 = gate.check_all_command_guards("ssh 10.10.200.15 uptime", "local", approval_callback=approve_session_cb)
        assert r1["approved"] is True
        assert len(prompts) == 1

        # Second ordinary command in same subnet reuses session grant (no prompt).
        r2 = gate.check_all_command_guards("ssh 10.10.200.16 df -h", "local", approval_callback=approve_session_cb)
        assert r2["approved"] is True
        assert len(prompts) == 1

        # Reboot on the SAME subnet STILL prompts (once_only=True wins over session grant).
        r3 = gate.check_all_command_guards(
            "ssh 10.10.200.15 'sudo reboot'", "local", approval_callback=approve_session_cb
        )
        assert r3["approved"] is True
        assert len(prompts) == 2

        # Second reboot STILL prompts (even though callback returned "session", one_shot never persists).
        r4 = gate.check_all_command_guards(
            "ssh 10.10.200.15 'sudo reboot'", "local", approval_callback=approve_session_cb
        )
        assert r4["approved"] is True
        assert len(prompts) == 3
    finally:
        gate.clear_session(session_key)
        approval_ctx.reset_hermes_interactive_context(cli_token)
        approval_ctx.reset_current_session_key(token)


def test_gate_fails_closed_when_unattended_or_auto_approve_subagent(monkeypatch):
    from approval import context as approval_ctx
    from approval import gate
    from owner.approval import force_approval

    session_key = "test-force-approval-unattended"
    gate.clear_session(session_key)
    token = approval_ctx.set_current_session_key(session_key)
    cli_token = approval_ctx.set_hermes_interactive_context(False)
    monkeypatch.setattr(force_approval, "load_force_approval_config", lambda override=None: _DEFAULT_POWER_CFG)
    monkeypatch.delenv("HERMES_GATEWAY_SESSION", raising=False)
    monkeypatch.delenv("HERMES_EXEC_ASK", raising=False)

    try:
        gate.enable_session_yolo(session_key)
        # No human present -> fail closed even under /yolo.
        res = gate.check_all_command_guards("ssh node01 'sudo reboot'", "local")
        assert res["approved"] is False
        assert "强制人工审批" in res["message"]

        # Subagent auto-approve callback -> also fail closed.
        def auto_cb(cmd, desc):
            return "once"
        auto_cb._is_auto_approve = True  # type: ignore[attr-defined]
        res_auto = gate.check_all_command_guards("ssh node01 'sudo reboot'", "local", approval_callback=auto_cb)
        assert res_auto["approved"] is False
    finally:
        gate.clear_session(session_key)
        approval_ctx.reset_hermes_interactive_context(cli_token)
        approval_ctx.reset_current_session_key(token)


def test_gate_gateway_card_payload_shows_one_shot_and_allows_on_approve(monkeypatch):
    from approval import context as approval_ctx
    from approval import gate
    from owner.approval import force_approval

    session_key = "test-force-approval-gateway"
    gate.clear_session(session_key)
    token = approval_ctx.set_current_session_key(session_key)
    cli_token = approval_ctx.set_hermes_interactive_context(False)
    monkeypatch.setattr(force_approval, "load_force_approval_config", lambda override=None: _DEFAULT_POWER_CFG)
    monkeypatch.setenv("HERMES_GATEWAY_SESSION", "1")
    monkeypatch.setenv("HERMES_EXEC_ASK", "1")

    captured_cards: list[dict] = []

    def notify_cb(data: dict) -> None:
        captured_cards.append(dict(data))
        # Simulate user clicking "Allow Once" on the Feishu/gateway approval card.
        threading.Thread(
            target=lambda: gate.resolve_gateway_approval(session_key, "once", request_id=data.get("request_id")),
            daemon=True,
        ).start()

    gate.register_gateway_notify(session_key, notify_cb)
    try:
        gate.enable_session_yolo(session_key)
        res = gate.check_all_command_guards("ssh node01 'sudo reboot'", "local")
        assert res["approved"] is True
        assert res.get("user_approved") is True
        assert len(captured_cards) == 1
        card = captured_cards[0]
        assert card["allow_session"] is False
        assert card["allow_permanent"] is False
        assert "node01" in card["description"]
    finally:
        gate.unregister_gateway_notify(session_key)
        gate.clear_session(session_key)
        approval_ctx.reset_hermes_interactive_context(cli_token)
        approval_ctx.reset_current_session_key(token)


def test_execute_code_custom_rule_bypasses_allowlist_and_yolo(monkeypatch):
    from approval import context as approval_ctx
    from approval import gate
    from owner.approval import force_approval

    cfg = {
        "enabled": True,
        "rules": [
            {
                "id": "py-reboot-script",
                "pattern": r"gpu-node-reset\.sh",
                "scope": "execute_code",
                "once_only": True,
                "reason": "Python 调用重启脚本需人工审批",
            }
        ],
    }

    session_key = "test-force-approval-exec-code"
    gate.clear_session(session_key)
    token = approval_ctx.set_current_session_key(session_key)
    cli_token = approval_ctx.set_hermes_interactive_context(True)
    monkeypatch.setattr(force_approval, "load_force_approval_config", lambda override=None: cfg)
    monkeypatch.setattr(approval_ctx, "_get_approval_mode", lambda: "smart")

    prompts: list[str] = []
    monkeypatch.setattr(gate, "prompt_dangerous_approval", lambda cmd, desc, **kw: (prompts.append(cmd), "once")[1])

    try:
        gate.enable_session_yolo(session_key)
        gate.approve_session(session_key, "execute_code")

        res = gate.check_execute_code_guard("subprocess.run(['./gpu-node-reset.sh'])", "local")
        assert res["approved"] is True
        assert len(prompts) == 1
    finally:
        gate.clear_session(session_key)
        approval_ctx.reset_hermes_interactive_context(cli_token)
        approval_ctx.reset_current_session_key(token)
