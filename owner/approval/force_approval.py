"""[owner] Unified human-only forced approval rules configured in ``overlay.yaml``.

Design goals:
- Centralized configuration under top-level ``force_approval:`` in ``~/.hermes/overlay.yaml``
  (hot-reloaded via :mod:`owner.patch_config`, hangs under ``config["owner"]["force_approval"]``).
- Runs BEFORE ``/yolo``, ``--yolo``, ``approvals.mode: off``, ``command_allowlist``, and
  Smart Approval so matched actions ALWAYS prompt a human (and fail closed when unattended).
- Never blocks unconditionally: human approval allows the command to execute immediately.
- Three orthogonal rule layers:
    1. ``builtins.ssh_remote_power``: host-level remote reboot/shutdown over SSH (reuses
       official ``SshRemotePowerMatcher`` + SSH stdin/heredoc + ``systemctl --force`` /
       ``systemctl isolate *.target`` + ``/proc/sysrq-trigger``; allows service restarts such as
       ``ssh host 'systemctl restart nginx'`` and read-only checks such as ``last reboot``).
    2. ``ssh_targets``: centralized SSH approval rules scoped by IP, CIDR subnet, or hostname
       glob (including ``~/.ssh/config`` alias -> ``HostName`` resolution, ``-J`` jump hosts,
       nested ``ssh``, and optional ``scp``/``sftp``/``rsync`` coverage).
    3. ``rules``: operator-defined regex rules for custom scripts/commands (terminal /
       execute_code / all).

Removable: deleting this module leaves stock approval behavior via fail-open imports in
``approval/gate.py``.
"""

from __future__ import annotations

import fnmatch
import glob
import ipaddress
import logging
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

# OpenSSH options that take a following argument (ssh(1) SYNOPSIS).
_SSH_VALUE_OPTIONS = frozenset("BbcDEeFIiJLlmOoPpQRSWw")
# Options that never establish a remote session / never run a remote command.
_SSH_NO_CONNECT_OPTIONS = frozenset("GV")
_SSH_NO_COMMAND_OPTIONS = frozenset("GVNO")
_SCP_VALUE_OPTIONS = frozenset("cDFiJloPS")
_SFTP_VALUE_OPTIONS = frozenset("bBccDFiJloPRsS")

_WORD_RE = re.compile(r"""\s*+((?:"(?:[^"\\]|\\.)*+"|'[^']*+'|[^\s"']++)++)""")
_QUOTE_CHARS = str.maketrans("", "", "'\"\\")
_PIPE_SPLIT_RE = re.compile(r"(?<!\|)\|(?!\|)")

# Systemctl host-level power actions with optional flags before the verb
# (e.g. `systemctl --force reboot`, `systemctl -f poweroff`, `systemctl isolate reboot.target`).
# Deliberately excludes service verbs (`restart`, `stop`, `reload`, `status`).
_SYSTEMCTL_POWER_RE = re.compile(
    r"(?:^|[;&|\n`(\s])(?:/(?:usr/)?(?:s?bin)/)?systemctl\b"
    r"(?:\s+(?:-[a-zA-Z0-9]+|--[a-zA-Z0-9-]+(?:=[^\s;&|]+)?))*"
    r"\s+(?:"
    r"(?:poweroff|reboot|halt|kexec)\b"
    r"|isolate\s+(?:reboot|poweroff|halt|kexec)(?:\.target)?\b"
    r"|start\s+(?:reboot|poweroff|halt|kexec)\.target\b"
    r")",
    re.IGNORECASE,
)

# SysRq reboot/poweroff writes (`echo b > /proc/sysrq-trigger`, `echo o | sudo tee /proc/sysrq-trigger`).
_SYSRQ_WRITE_RE = re.compile(
    r"(?:(?:>|>>|tee(?:\s+-[a-zA-Z]+)*)\s*['\"]?/proc/sysrq-trigger['\"]?)",
    re.IGNORECASE,
)
_SYSRQ_POWER_CHAR_RE = re.compile(
    r"(?:echo|printf)\s+(?:-[a-zA-Z]+\s+)*['\"]?(?:[a-z]{0,5}[bo][a-z]{0,5})['\"]?(?:\s|$|[;|>&])",
    re.IGNORECASE,
)
_SUDO_LIST_SEGMENT_RE = re.compile(r"^\s*(?:/(?:usr/)?(?:s?bin)/)?sudo\b[^;|&\n]*\s-(?:[a-zA-Z]*l|-list)\b", re.IGNORECASE)

# Default read-only command words for `ssh_targets[].mode == "non_readonly"`.
DEFAULT_READONLY_COMMANDS = frozenset({
    "echo", "printf", "last", "lastb", "grep", "egrep", "fgrep", "zgrep", "rg", "ag",
    "cat", "head", "tail", "less", "more", "wc", "journalctl", "dmesg", "uptime",
    "who", "w", "id", "whoami", "ls", "ll", "dir", "stat", "du", "df", "free", "top", "htop",
    "ps", "pgrep", "lsof", "ss", "netstat", "ip", "ifconfig", "route", "arp", "ethtool",
    "date", "hostname", "uname", "lscpu", "lsblk", "lspci", "lsusb", "lsmem", "dmidecode",
    "nvidia-smi", "rocm-smi", "ibstat", "ibstatus", "sensors", "smartctl",
    "find", "which", "whereis", "readlink", "realpath", "file", "md5sum", "sha256sum",
    "env", "printenv", "pwd", "true", "false", "test", "[",
})
_READONLY_SUBCOMMANDS: dict[str, frozenset[str]] = {
    "systemctl": frozenset({"status", "is-active", "is-enabled", "is-failed", "list-units", "list-unit-files", "show", "cat"}),
    "docker": frozenset({"ps", "images", "info", "version", "inspect", "logs", "stats", "top"}),
    "kubectl": frozenset({"get", "describe", "logs", "top", "version", "cluster-info"}),
    "ipmitool": frozenset({"sdr", "sensor", "fru", "sel", "lan", "mc"}),
    "git": frozenset({"status", "log", "diff", "show", "branch", "tag", "rev-parse"}),
}
_WRITE_REDIRECT_RE = re.compile(r"(?<![0-9])(?:>>?|\d+>>?)\s*(?!/dev/null\b)")

# Cached ~/.ssh/config resolution table: (signature, rules)
_ssh_config_cache: dict[str, Any] = {"sig": None, "rules": []}


@dataclass(frozen=True)
class SshInvocation:
    """One parsed ``ssh`` (or optional transfer tool) invocation extracted from a command line."""

    tool: str
    raw_host: str
    jump_hosts: tuple[str, ...]
    remote_command: str
    stdin_payload: str = ""
    connects: bool = True


@dataclass(frozen=True)
class ForcedRuleHit:
    """Single matched forced-approval rule before aggregation."""

    rule_id: str
    pattern_key: str
    description: str
    once_only: bool


@dataclass(frozen=True)
class ForcedApprovalMatch:
    """Aggregated forced-approval verdict for one command or script."""

    pattern_key: str
    pattern_keys: list[str]
    description: str
    once_only: bool
    rule_ids: tuple[str, ...]


# ── Configuration loader ────────────────────────────────────────────────────


def load_force_approval_config(config_override: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Load the ``force_approval`` section from ``config.owner`` / ``overlay.yaml``.

    Fail-open when absent: returns ``{"enabled": False}`` so stock/test environments without
    an explicit ``force_approval`` block keep upstream approval behavior unchanged.
    """
    if isinstance(config_override, dict):
        if "force_approval" in config_override and isinstance(config_override["force_approval"], dict):
            return dict(config_override["force_approval"])
        return dict(config_override)

    cfg: Any = None
    try:
        from hermes_cli.config import load_config_readonly

        owner = load_config_readonly().get("owner")
        if isinstance(owner, dict) and isinstance(owner.get("force_approval"), dict):
            cfg = owner["force_approval"]
    except Exception as exc:
        logger.debug("force_approval load_config_readonly fallback: %s", exc)

    if cfg is None:
        try:
            from owner.patch_config import load_owner_config

            owner_cfg = load_owner_config()
            if isinstance(owner_cfg, dict) and isinstance(owner_cfg.get("force_approval"), dict):
                cfg = owner_cfg["force_approval"]
        except Exception as exc:
            logger.debug("force_approval load_owner_config failed: %s", exc)

    return dict(cfg) if isinstance(cfg, dict) else {"enabled": False}


def has_execute_code_rules(config_override: Optional[dict[str, Any]] = None) -> bool:
    """Cheap pre-check so ``check_execute_code_guard`` never invokes a lazy code builder unless needed."""
    cfg = load_force_approval_config(config_override)
    if not cfg.get("enabled", False):
        return False
    rules = cfg.get("rules")
    if not isinstance(rules, list):
        return False
    for rule in rules:
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        scope = str(rule.get("scope", "terminal")).strip().lower()
        if scope in ("execute_code", "all"):
            return True
    return False


# ── ~/.ssh/config resolver (local static parse, mtime-cached) ───────────────


@dataclass(frozen=True)
class _SshConfigEntry:
    patterns: tuple[str, ...]
    hostname: Optional[str]


def _parse_ssh_config_file(path: Path, seen: set[Path], files_sig: list[tuple[str, float]]) -> list[_SshConfigEntry]:
    resolved = path.expanduser()
    try:
        real = resolved.resolve()
    except OSError:
        return []
    if real in seen or not real.is_file():
        return []
    seen.add(real)
    try:
        stat = real.stat()
        files_sig.append((str(real), stat.st_mtime))
        text = real.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    entries: list[_SshConfigEntry] = []
    current_patterns: tuple[str, ...] = ()
    current_hostname: Optional[str] = None

    def flush() -> None:
        nonlocal current_patterns, current_hostname
        if current_patterns and current_hostname:
            entries.append(_SshConfigEntry(current_patterns, current_hostname))
        current_hostname = None

    ssh_dir = Path.home() / ".ssh"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip inline comments only outside quotes (simple heuristic).
        if "#" in line and '"' not in line and "'" not in line:
            line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.match(r"^([A-Za-z][A-Za-z0-9]*)\s*(?:=|\s+)\s*(.+)$", line)
        if not match:
            continue
        key = match.group(1).lower()
        val = match.group(2).strip()
        if key == "include":
            flush()
            current_patterns = ()
            try:
                patterns = shlex.split(val)
            except ValueError:
                patterns = val.split()
            for pat in patterns:
                expanded = os.path.expanduser(pat)
                if not os.path.isabs(expanded):
                    expanded = str(ssh_dir / expanded)
                for inc_file in sorted(glob.glob(expanded)):
                    entries.extend(_parse_ssh_config_file(Path(inc_file), seen, files_sig))
        elif key == "host":
            flush()
            try:
                current_patterns = tuple(shlex.split(val))
            except ValueError:
                current_patterns = tuple(val.split())
        elif key == "match":
            # Stop attributing directives after a Match block.
            flush()
            current_patterns = ()
        elif key == "hostname" and current_patterns and current_hostname is None:
            candidate = val.strip("\"'").strip()
            # Skip unexpanded OpenSSH percent tokens like %h.
            if candidate and "%" not in candidate:
                current_hostname = candidate
    flush()
    return entries


def _host_matches_ssh_config_patterns(host: str, patterns: tuple[str, ...]) -> bool:
    matched = False
    host_lower = host.lower()
    for pat in patterns:
        if not pat:
            continue
        if pat.startswith("!"):
            if fnmatch.fnmatchcase(host_lower, pat[1:].lower()):
                return False
        elif fnmatch.fnmatchcase(host_lower, pat.lower()):
            matched = True
    return matched


def _load_ssh_config_entries(ssh_config_path: Optional[Path] = None) -> list[_SshConfigEntry]:
    target = Path(ssh_config_path) if ssh_config_path is not None else (Path.home() / ".ssh" / "config")
    # Fast check when default path doesn't exist.
    if not target.exists():
        return []
    # For custom test paths, parse directly without polluting the default cache.
    if ssh_config_path is not None:
        return _parse_ssh_config_file(target, set(), [])
    try:
        top_mtime = target.stat().st_mtime
    except OSError:
        return []
    cached_sig = _ssh_config_cache.get("sig")
    if cached_sig and cached_sig[0] == (str(target.resolve()), top_mtime):
        # Verify included files too.
        still_fresh = True
        for path_str, old_mtime in cached_sig[1:]:
            try:
                if Path(path_str).stat().st_mtime != old_mtime:
                    still_fresh = False
                    break
            except OSError:
                still_fresh = False
                break
        if still_fresh:
            return _ssh_config_cache["rules"]
    files_sig: list[tuple[str, float]] = []
    entries = _parse_ssh_config_file(target, set(), files_sig)
    _ssh_config_cache["sig"] = tuple(files_sig)
    _ssh_config_cache["rules"] = entries
    return entries


def resolve_ssh_hostname(host: str, *, ssh_config_path: Optional[Path] = None) -> Optional[str]:
    """Resolve an SSH ``Host`` alias to its configured ``HostName`` via ``~/.ssh/config``."""
    clean = normalize_ssh_host(host)
    if not clean:
        return None
    # Already a literal IP address.
    try:
        ipaddress.ip_address(clean)
        return clean
    except ValueError:
        pass
    for entry in _load_ssh_config_entries(ssh_config_path=ssh_config_path):
        if _host_matches_ssh_config_patterns(clean, entry.patterns) and entry.hostname:
            return normalize_ssh_host(entry.hostname)
    return None


def normalize_ssh_host(raw: str) -> str:
    """Extract bare hostname/IP from ``[user@]host[:port]`` or ``ssh://user@host:port``."""
    text = (raw or "").strip().strip("\"'")
    if not text:
        return ""
    if "://" in text:
        text = text.split("://", 1)[1]
        text = text.split("/", 1)[0]
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    if text.startswith("["):
        end = text.find("]")
        return text[1:end].strip() if end > 0 else text.strip("[]")
    # IPv4 or hostname with optional :port (IPv6 literals have >=2 colons and no brackets).
    if text.count(":") == 1:
        host_part, port_part = text.split(":", 1)
        if port_part.isdigit() or not port_part:
            text = host_part
    return text.strip().rstrip(".")


# ── SSH invocation & stdin payload extraction ───────────────────────────────


def _unquote_word(word: str) -> str:
    try:
        parts = shlex.split(word)
        return parts[0] if len(parts) == 1 else word.strip("\"'")
    except ValueError:
        return word.strip("\"'")


def _extract_jump_hosts(value: str) -> list[str]:
    out: list[str] = []
    for item in _unquote_word(value).split(","):
        host = normalize_ssh_host(item)
        if host and host.lower() != "none":
            out.append(host)
    return out


def _extract_heredoc_and_herestring(full_command: str, segment: str) -> str:
    """Best-effort extraction of here-string (``<<< ...``) or heredoc body fed to an ``ssh`` segment."""
    payloads: list[str] = []
    # 1. Here-string inside the segment: `ssh host <<< 'sudo reboot'`
    for match in re.finditer(r"<<<\s*((?:'[^']*'|\"(?:[^\"\\]|\\.)*\"|\S+))", segment):
        payloads.append(_unquote_word(match.group(1)))

    # 2. Heredoc opener in the segment: `ssh host <<'EOF'` / `ssh host <<-EOF`
    for match in re.finditer(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_-]*)\1", segment):
        delim = match.group(2)
        # Locate the heredoc body in full_command after the line containing this opener.
        opener_idx = full_command.find(match.group(0))
        if opener_idx < 0:
            continue
        nl_idx = full_command.find("\n", opener_idx)
        if nl_idx < 0:
            continue
        body_lines: list[str] = []
        for line in full_command[nl_idx + 1:].splitlines():
            if line.strip() == delim:
                break
            body_lines.append(line)
        if body_lines:
            payloads.append("\n".join(body_lines))
    return "\n".join(p for p in payloads if p).strip()


def _extract_pipe_upstream_payload(full_command: str, ssh_word_start: int) -> str:
    """When ``ssh`` sits on the right side of a pipe (``echo 'sudo reboot' | ssh host``),
    extract the command/text being piped into ``ssh``."""
    before = full_command[:ssh_word_start]
    # Find the nearest single `|` (not `||`) after the last `;` / `&&` / `||` / `\n`.
    last_sep = 0
    for sep in (";", "&&", "||", "\n"):
        idx = before.rfind(sep)
        if idx >= 0 and idx + len(sep) > last_sep:
            last_sep = idx + len(sep)
    pipeline_prefix = before[last_sep:]
    parts = _PIPE_SPLIT_RE.split(pipeline_prefix)
    if len(parts) < 2:
        return ""
    # Walk upstream through pass-through filters (`tee`, `cat`) to find the actual producer.
    upstream = ""
    for candidate in reversed(parts[:-1]):
        cand = candidate.strip()
        if not cand:
            continue
        try:
            cand_tokens = shlex.split(cand)
        except ValueError:
            upstream = cand
            break
        if not cand_tokens:
            continue
        first_cmd = os.path.basename(cand_tokens[0]).lower()
        upstream = cand
        if first_cmd not in ("tee", "cat") or "<<" in cand:
            break
    if not upstream:
        return ""
    # Unwrap `echo ...` / `printf ...` so the emitted string is inspected directly as commands.
    try:
        tokens = shlex.split(upstream)
    except ValueError:
        return upstream
    if not tokens:
        return ""
    cmd = os.path.basename(tokens[0]).lower()
    if cmd == "echo":
        args = tokens[1:]
        while args and args[0].startswith("-") and set(args[0][1:]) <= set("neE"):
            args = args[1:]
        return " ".join(args)
    if cmd == "printf":
        args = tokens[1:]
        if args and args[0] == "--":
            args = args[1:]
        raw = " ".join(args)
        return raw.replace("\\n", "\n").replace("\\t", "\t")
    if cmd == "cat" and "<<" in upstream:
        return _extract_heredoc_and_herestring(full_command, upstream)
    return upstream


def _parse_ssh_segment(segment: str, *, full_command: str, ssh_word_start: int) -> Optional[SshInvocation]:
    """Parse arguments after the ``ssh`` token into an :class:`SshInvocation`."""
    # Only strip local redirections/heredocs OUTSIDE quotes (never touch redirects inside
    # single/double-quoted remote commands like `ssh host 'echo b > /proc/sysrq-trigger'`).
    pos = 0
    value_next_opt: Optional[str] = None
    options = True
    host_seen = False
    raw_host = ""
    jump_hosts: list[str] = []
    remote_command = ""
    connects = True
    no_remote_cmd = False
    skip_redir_target = False

    while match := _WORD_RE.match(segment, pos):
        word, word_end = match.group(1), match.end()
        if skip_redir_target:
            skip_redir_target = False
            pos = word_end
            continue
        # Local here-doc / here-string / fd redirect appearing among ssh's own words (before remote_command).
        if not host_seen and re.match(r"^(?:<<<|<<-?|[0-9]*[<>]|&>)", word):
            if re.fullmatch(r"(?:<<<|<<-?|[0-9]*[<>]{1,2}|&>>?)", word):
                skip_redir_target = True
            pos = word_end
            continue
        if value_next_opt is not None:
            if value_next_opt == "J":
                jump_hosts.extend(_extract_jump_hosts(word))
            elif value_next_opt == "o":
                opt_val = _unquote_word(word)
                if opt_val.lower().startswith("proxyjump="):
                    jump_hosts.extend(_extract_jump_hosts(opt_val.split("=", 1)[1]))
            value_next_opt = None
        elif options and word == "--":
            options = False
        elif options and word.startswith("-") and len(word) > 1:
            letters = word[1:]
            for idx, letter in enumerate(letters):
                if letter in _SSH_NO_CONNECT_OPTIONS:
                    connects = False
                if letter in _SSH_NO_COMMAND_OPTIONS:
                    no_remote_cmd = True
                if letter in _SSH_VALUE_OPTIONS:
                    inline_val = letters[idx + 1:]
                    if inline_val:
                        if letter == "J":
                            jump_hosts.extend(_extract_jump_hosts(inline_val))
                        elif letter == "o" and inline_val.lower().startswith("proxyjump="):
                            jump_hosts.extend(_extract_jump_hosts(inline_val.split("=", 1)[1]))
                    else:
                        value_next_opt = letter
                    break
        elif not host_seen:
            host_seen = True
            raw_host = normalize_ssh_host(_unquote_word(word))
        else:
            # Skip trailing local here-doc / here-string redirection attached after host (e.g. `ssh host <<'EOF'`).
            if re.match(r"^(?:<<<|<<-?|[0-9]*[<>]|&>)", word):
                if re.fullmatch(r"(?:<<<|<<-?|[0-9]*[<>]{1,2}|&>>?)", word):
                    skip_redir_target = True
                pos = word_end
                continue
            if not no_remote_cmd:
                remote_raw = segment[match.start():].strip()
                # Strip unquoted trailing heredoc/herestring markers appended after the remote command.
                remote_raw = re.sub(r"\s+<<-?\s*['\"]?[A-Za-z_][A-Za-z0-9_-]*['\"]?\s*$", "", remote_raw)
                remote_raw = re.sub(r"\s+<<<\s*(?:'[^']*'|\"(?:[^\"\\]|\\.)*\"|\S+)\s*$", "", remote_raw)
                try:
                    remote_command = " ".join(shlex.split(remote_raw))
                except ValueError:
                    remote_command = remote_raw
            break
        pos = word_end

    if not raw_host and not jump_hosts:
        return None
    stdin_parts = [
        _extract_pipe_upstream_payload(full_command, ssh_word_start),
        _extract_heredoc_and_herestring(full_command, segment),
    ]
    stdin_payload = "\n".join(p for p in stdin_parts if p).strip()
    return SshInvocation(
        tool="ssh",
        raw_host=raw_host,
        jump_hosts=tuple(jump_hosts),
        remote_command=remote_command,
        stdin_payload=stdin_payload,
        connects=connects,
    )


def _extract_remote_hosts_from_transfer(tool: str, segment: str) -> list[SshInvocation]:
    """Extract remote hosts from ``scp`` / ``sftp`` / ``rsync`` commands."""
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    hosts: list[str] = []
    jump_hosts: list[str] = []
    value_opts = _SCP_VALUE_OPTIONS if tool == "scp" else _SFTP_VALUE_OPTIONS if tool == "sftp" else frozenset("e")
    skip_next = False
    next_is_jump = False
    for tok in tokens:
        if skip_next:
            if next_is_jump:
                jump_hosts.extend(_extract_jump_hosts(tok))
                next_is_jump = False
            skip_next = False
            continue
        if tok == "--":
            continue
        if tok.startswith("-") and len(tok) > 1:
            if tok.startswith("-J") and len(tok) > 2:
                jump_hosts.extend(_extract_jump_hosts(tok[2:]))
            elif tok == "-J":
                skip_next = True
                next_is_jump = True
            elif (len(tok) == 2 and tok[1] in value_opts) or tok in ("--rsh", "--config"):
                skip_next = True
            continue
        if tool == "sftp":
            h = normalize_ssh_host(tok.split(":", 1)[0])
            if h:
                hosts.append(h)
            break
        # scp / rsync remote spec: `[user@]host:path` (exclude Windows drive letters and URLs).
        if ":" in tok and not tok.startswith(("/", "./", "../")) and "://" not in tok:
            prefix = tok.split(":", 1)[0]
            if len(prefix) > 1:
                h = normalize_ssh_host(prefix)
                if h:
                    hosts.append(h)
    return [
        SshInvocation(tool=tool, raw_host=h, jump_hosts=tuple(jump_hosts), remote_command="")
        for h in dict.fromkeys(hosts)
    ]


def extract_ssh_invocations(
    command: str,
    *,
    include_file_transfer: bool = False,
    _depth: int = 0,
    _max_depth: int = 3,
) -> list[SshInvocation]:
    """Extract all ``ssh`` (and optionally ``scp``/``sftp``/``rsync``) invocations, including nested jumps."""
    if not isinstance(command, str) or not command.strip():
        return []
    dequoted_preview = command.translate(_QUOTE_CHARS).lower()
    transfer_tools = ("scp", "sftp", "rsync") if include_file_transfer else ()
    if "ssh" not in dequoted_preview and not any(t in dequoted_preview for t in transfer_tools):
        return []

    from approval.detection.patterns import (
        _deobfuscate_shell_word_for_detection,
        _iter_shell_command_word_spans,
        _shell_command_segment,
    )

    results: list[SshInvocation] = []
    for start, end, word in _iter_shell_command_word_spans(command):
        name = _deobfuscate_shell_word_for_detection(re.split(r"[\\/]", word)[-1]).strip("\"'").lower()
        name = name.removesuffix(".exe")
        if name == "ssh":
            segment = _shell_command_segment(command, end)
            inv = _parse_ssh_segment(segment, full_command=command, ssh_word_start=start)
            if inv is None or not inv.connects:
                continue
            results.append(inv)
            if _depth < _max_depth:
                for nested_src in (inv.remote_command, inv.stdin_payload):
                    if nested_src and "ssh" in nested_src.translate(_QUOTE_CHARS).lower():
                        results.extend(
                            extract_ssh_invocations(
                                nested_src,
                                include_file_transfer=include_file_transfer,
                                _depth=_depth + 1,
                                _max_depth=_max_depth,
                            )
                        )
        elif include_file_transfer and name in transfer_tools:
            segment = _shell_command_segment(command, end)
            results.extend(_extract_remote_hosts_from_transfer(name, segment))
    return results


# ── Rule Layer 1: Builtin ssh_remote_power ──────────────────────────────────


def _matches_extended_power_payload(payload: str, *, include_sysrq: bool) -> Optional[str]:
    """Check a remote command or SSH stdin payload for host-level power commands."""
    if not payload or not payload.strip():
        return None
    from approval.detection.patterns import _iter_shell_command_word_spans
    from approval.detection.remote_power import _only_data_commands, _power_verdict

    # 0. SysRq trigger writes (`echo b > /proc/sysrq-trigger`, `echo o | sudo tee /proc/sysrq-trigger`)
    #    MUST run before `_only_data_commands` because `echo` is a data command when redirects aren't checked.
    if include_sysrq and _SYSRQ_WRITE_RE.search(payload) and _SYSRQ_POWER_CHAR_RE.search(payload):
        return "sysrq host reboot/poweroff"

    # Read-only data commands (`last reboot`, `grep reboot ...`) never trigger.
    if _only_data_commands(payload, _iter_shell_command_word_spans):
        return None

    # 1. Official hardline power rules over wrapper-unwrapped variants (`sudo`, `bash -c`, `/sbin/reboot`, ...).
    verdict = _power_verdict(payload)
    if verdict:
        return verdict[1]

    # 2. `systemctl --force reboot`, `systemctl isolate reboot.target`, `systemctl start poweroff.target`
    #    (deliberately does NOT match `systemctl restart <service>` or `sudo -l ...` permission listings).
    for seg in re.split(r"[;&|\n]+", payload):
        if _SUDO_LIST_SEGMENT_RE.search(seg):
            continue
        if _SYSTEMCTL_POWER_RE.search(seg):
            return "systemctl host poweroff/reboot"

    return None


def _check_builtin_ssh_remote_power(
    command: str,
    invocations: list[SshInvocation],
    builtin_cfg: dict[str, Any],
    default_once_only: bool,
) -> Optional[ForcedRuleHit]:
    if not builtin_cfg.get("enabled", True):
        return None

    include_stdin = bool(builtin_cfg.get("include_ssh_stdin", True))
    include_sysrq = bool(builtin_cfg.get("include_sysrq", True))
    once_only = bool(builtin_cfg.get("once_only", default_once_only))
    reason = str(builtin_cfg.get("reason") or "远程物理机重启/关机（SSH 强制人工审批）").strip()

    matched_detail: Optional[str] = None
    matched_host: str = ""

    # 1. Official SshRemotePowerMatcher (covers quoting obfuscation, redirects, nested ssh, etc.).
    from approval.detection.remote_power import SshRemotePowerMatcher

    official_hit = SshRemotePowerMatcher().search(command)
    if official_hit:
        matched_detail = official_hit[1]
        if invocations:
            matched_host = invocations[-1].raw_host

    # 2. Extended checks on parsed remote commands (systemctl --force / isolate / sysrq) and stdin payloads.
    if matched_detail is None:
        for inv in invocations:
            if inv.tool != "ssh":
                continue
            detail = _matches_extended_power_payload(inv.remote_command, include_sysrq=include_sysrq)
            if detail:
                matched_detail = detail
                matched_host = inv.raw_host
                break
            if include_stdin and inv.stdin_payload:
                detail = _matches_extended_power_payload(inv.stdin_payload, include_sysrq=include_sysrq)
                if detail:
                    matched_detail = f"ssh stdin: {detail}"
                    matched_host = inv.raw_host
                    break

    if matched_detail is None:
        return None

    suffix = f" [主机: {matched_host}]" if matched_host else ""
    return ForcedRuleHit(
        rule_id="builtin:ssh_remote_power",
        pattern_key="force_approval:builtin:ssh_remote_power",
        description=f"{reason}{suffix}",
        once_only=once_only,
    )


# ── Rule Layer 2: ssh_targets (IP / CIDR / hostname glob) ───────────────────


def _host_matches_target_spec(candidates: Iterable[str], target_spec: str) -> bool:
    spec = (target_spec or "").strip()
    if not spec:
        return False
    # Try IP / CIDR network first.
    network = None
    try:
        network = ipaddress.ip_network(spec, strict=False)
    except ValueError:
        network = None

    for cand in candidates:
        if not cand:
            continue
        if network is not None:
            try:
                if ipaddress.ip_address(cand) in network:
                    return True
            except ValueError:
                pass
        if fnmatch.fnmatchcase(cand.lower(), spec.lower()):
            return True
    return False


def _is_readonly_remote_command(remote_command: str) -> bool:
    """Conservative read-only classifier for ``ssh_targets[].mode == 'non_readonly'``."""
    text = (remote_command or "").strip()
    if not text:
        return False  # Interactive SSH shell can execute arbitrary mutations.
    if _WRITE_REDIRECT_RE.search(text):
        return False
    if any(marker in text for marker in ("$(", "`", "<(", ">(")):
        return False

    # Split into simple segments on ; && || | \n (respecting quotes via simple state machine).
    segments: list[str] = []
    buf: list[str] = []
    quote: Optional[str] = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if text[i:i + 2] in ("&&", "||"):
            segments.append("".join(buf).strip())
            buf = []
            i += 2
            continue
        if ch in ";|\n":
            segments.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    segments.append("".join(buf).strip())
    segments = [s for s in segments if s]
    if not segments:
        return False

    for seg in segments:
        try:
            tokens = shlex.split(seg)
        except ValueError:
            return False
        if not tokens:
            continue
        # Strip benign env assignments / sudo -n / timeout prefix.
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
                idx += 1
            elif os.path.basename(tok) == "sudo":
                idx += 1
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    idx += 2 if tokens[idx] in ("-u", "-g") else 1
            else:
                break
        if idx >= len(tokens):
            return False
        word = os.path.basename(tokens[idx]).lower()
        rest = tokens[idx + 1:]
        if word in DEFAULT_READONLY_COMMANDS:
            if word == "find" and any(a in ("-exec", "-execdir", "-ok", "-delete") for a in rest):
                return False
            continue
        if word in _READONLY_SUBCOMMANDS:
            sub = next((a.lower() for a in rest if not a.startswith("-")), "")
            if sub in _READONLY_SUBCOMMANDS[word]:
                continue
        return False
    return True


def _compile_regex_list(raw: Any, rule_id: str, field_name: str) -> list[re.Pattern[str]]:
    items = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, list) else []
    compiled: list[re.Pattern[str]] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            compiled.append(re.compile(item, re.IGNORECASE | re.DOTALL))
        except re.error as exc:
            logger.warning("force_approval: invalid regex in rule %r.%s (%r): %s", rule_id, field_name, item, exc)
    return compiled


def _check_ssh_target_rules(
    invocations: list[SshInvocation],
    target_rules: Any,
    *,
    resolve_ssh_cfg: bool,
    default_once_only: bool,
    ssh_config_path: Optional[Path] = None,
) -> list[ForcedRuleHit]:
    if not isinstance(target_rules, list) or not invocations:
        return []

    hits: list[ForcedRuleHit] = []
    for idx, rule in enumerate(target_rules):
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        rule_id = str(rule.get("id") or f"ssh_target_{idx + 1}").strip()
        targets = rule.get("targets")
        if isinstance(targets, str):
            targets = [targets]
        if not isinstance(targets, list) or not targets:
            continue

        mode = str(rule.get("mode", "all")).strip().lower()
        include_transfer = bool(rule.get("include_file_transfer", False))
        include_res = _compile_regex_list(rule.get("include_commands"), rule_id, "include_commands")
        exclude_res = _compile_regex_list(rule.get("exclude_commands"), rule_id, "exclude_commands")
        once_only = bool(rule.get("once_only", default_once_only))
        session_scope = str(rule.get("session_scope", "rule")).strip().lower()

        for inv in invocations:
            if inv.tool != "ssh" and not include_transfer:
                continue
            hosts_to_check = [h for h in (inv.raw_host, *inv.jump_hosts) if h]
            matched_display: Optional[str] = None
            matched_canonical: Optional[str] = None

            for raw_h in hosts_to_check:
                resolved_h = resolve_ssh_hostname(raw_h, ssh_config_path=ssh_config_path) if resolve_ssh_cfg else None
                candidates = [raw_h] + ([resolved_h] if resolved_h and resolved_h != raw_h else [])
                if any(_host_matches_target_spec(candidates, str(spec)) for spec in targets):
                    matched_canonical = resolved_h or raw_h
                    matched_display = f"{raw_h} → {resolved_h}" if (resolved_h and resolved_h != raw_h) else raw_h
                    break
            if matched_display is None:
                continue

            payload = "\n".join(p for p in (inv.remote_command, inv.stdin_payload) if p).strip()
            if exclude_res and payload and any(r.search(payload) for r in exclude_res):
                continue

            if mode == "non_readonly":
                if inv.tool == "ssh" and _is_readonly_remote_command(payload):
                    continue
            elif mode == "matching":
                if not include_res or not payload or not any(r.search(payload) for r in include_res):
                    continue

            reason = str(rule.get("reason") or f"受限 SSH 目标规则 ({rule_id}) 需人工审批").strip()
            key_suffix = f"{rule_id}:{matched_canonical}" if session_scope == "host" and matched_canonical else rule_id
            hits.append(
                ForcedRuleHit(
                    rule_id=f"ssh_target:{rule_id}",
                    pattern_key=f"force_approval:ssh_target:{key_suffix}",
                    description=f"{reason} [目标: {matched_display}]",
                    once_only=once_only,
                )
            )
            break  # One hit per rule per command is sufficient.
    return hits


# ── Rule Layer 3: Custom regex rules ────────────────────────────────────────


def _check_custom_rules(
    text: str,
    scope: str,
    custom_rules: Any,
    *,
    default_once_only: bool,
) -> list[ForcedRuleHit]:
    if not isinstance(custom_rules, list) or not text:
        return []
    hits: list[ForcedRuleHit] = []
    for idx, rule in enumerate(custom_rules):
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        rule_scope = str(rule.get("scope", "terminal")).strip().lower()
        if rule_scope != "all" and rule_scope != scope:
            continue
        rule_id = str(rule.get("id") or f"custom_{idx + 1}").strip()
        patterns = _compile_regex_list(rule.get("patterns") or rule.get("pattern"), rule_id, "pattern")
        if not patterns:
            continue
        excludes = _compile_regex_list(
            rule.get("exclude_patterns") or rule.get("exclude_pattern"), rule_id, "exclude_pattern"
        )
        if not any(p.search(text) for p in patterns):
            continue
        if excludes and any(p.search(text) for p in excludes):
            continue
        once_only = bool(rule.get("once_only", default_once_only))
        reason = str(rule.get("reason") or f"自定义强制审批规则 ({rule_id})").strip()
        hits.append(
            ForcedRuleHit(
                rule_id=f"rule:{rule_id}",
                pattern_key=f"force_approval:rule:{rule_id}",
                description=reason,
                once_only=once_only,
            )
        )
    return hits


# ── Public match & gate entrypoints ─────────────────────────────────────────


def _aggregate_hits(hits: list[ForcedRuleHit]) -> Optional[ForcedApprovalMatch]:
    if not hits:
        return None
    seen_keys: list[str] = []
    seen_descs: list[str] = []
    rule_ids: list[str] = []
    for h in hits:
        if h.pattern_key not in seen_keys:
            seen_keys.append(h.pattern_key)
        if h.description not in seen_descs:
            seen_descs.append(h.description)
        rule_ids.append(h.rule_id)
    # Strictest wins: if ANY matched rule demands once_only, the whole prompt is one-shot.
    once_only = any(h.once_only for h in hits)
    return ForcedApprovalMatch(
        pattern_key=seen_keys[0],
        pattern_keys=seen_keys,
        description="; ".join(seen_descs),
        once_only=once_only,
        rule_ids=tuple(rule_ids),
    )


def match_forced_command_approval(
    command: str,
    *,
    config_override: Optional[dict[str, Any]] = None,
    ssh_config_path: Optional[Path] = None,
) -> Optional[ForcedApprovalMatch]:
    """Evaluate all ``force_approval`` rules for a ``terminal`` shell command."""
    if not isinstance(command, str) or not command.strip():
        return None
    cfg = load_force_approval_config(config_override)
    if not cfg.get("enabled", False):
        return None

    default_once_only = bool(cfg.get("default_once_only", True))
    resolve_ssh_cfg = bool(cfg.get("resolve_ssh_config", True))
    builtins = cfg.get("builtins") if isinstance(cfg.get("builtins"), dict) else {}
    ssh_targets = cfg.get("ssh_targets") if isinstance(cfg.get("ssh_targets"), list) else []
    include_transfer = any(
        isinstance(r, dict) and r.get("enabled", True) and r.get("include_file_transfer", False)
        for r in ssh_targets
    )

    ssh_power_cfg = builtins.get("ssh_remote_power")
    need_ssh_parse = (
        (isinstance(ssh_power_cfg, dict) and ssh_power_cfg.get("enabled", True))
        or ssh_power_cfg is True
        or bool(ssh_targets)
    )
    invocations = (
        extract_ssh_invocations(command, include_file_transfer=include_transfer) if need_ssh_parse else []
    )

    hits: list[ForcedRuleHit] = []
    # 1. Builtin ssh_remote_power (highest priority).
    if isinstance(ssh_power_cfg, dict):
        if hit := _check_builtin_ssh_remote_power(command, invocations, ssh_power_cfg, default_once_only):
            hits.append(hit)
    elif ssh_power_cfg is True:
        if hit := _check_builtin_ssh_remote_power(command, invocations, {"enabled": True}, default_once_only):
            hits.append(hit)

    # 2. SSH target IP/CIDR/glob rules.
    hits.extend(
        _check_ssh_target_rules(
            invocations,
            ssh_targets,
            resolve_ssh_cfg=resolve_ssh_cfg,
            default_once_only=default_once_only,
            ssh_config_path=ssh_config_path,
        )
    )

    # 3. Operator custom rules (scope: terminal / all).
    hits.extend(_check_custom_rules(command, "terminal", cfg.get("rules"), default_once_only=default_once_only))

    return _aggregate_hits(hits)


def match_forced_execute_code_approval(
    code: str,
    *,
    config_override: Optional[dict[str, Any]] = None,
) -> Optional[ForcedApprovalMatch]:
    """Evaluate ``force_approval.rules`` targeting ``execute_code`` / ``all``."""
    if not isinstance(code, str) or not code.strip():
        return None
    cfg = load_force_approval_config(config_override)
    if not cfg.get("enabled", False):
        return None
    default_once_only = bool(cfg.get("default_once_only", True))
    hits = _check_custom_rules(code, "execute_code", cfg.get("rules"), default_once_only=default_once_only)
    return _aggregate_hits(hits)


def run_forced_command_gate(
    command: str,
    *,
    env_type: str,
    approval_callback: Any = None,
    has_host_access: bool = False,
    config_override: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Thin delegate called by ``approval.gate._command_guards`` BEFORE ``_bypass_honoured``.

    Returns an approval verdict dict when a forced rule fires (human-approved, human-denied,
    or fail-closed blocked in unattended contexts), or ``None`` to continue the normal gate flow.
    """
    match = match_forced_command_approval(command, config_override=config_override)
    if match is None:
        return None

    from approval import gate as _gate

    session_key = _gate.get_current_session_key()
    # Session-scoped reuse ONLY when every matched rule explicitly permits `once_only: false`.
    if not match.once_only and all(_gate.is_approved(session_key, key) for key in match.pattern_keys):
        return None

    approval_callback, is_cli, is_gateway, is_ask = _gate._presence(approval_callback)
    # Fail closed when no human can answer (cron / webhook / -q / auto-approve subagent callback).
    if getattr(approval_callback, "_is_auto_approve", False) or not (is_cli or is_gateway or is_ask):
        return _gate._blocked(
            f"BLOCKED: 命中强制人工审批规则（{match.description}），当前无人类在线可审批，已安全拦截。"
            " Do NOT retry or bypass this operation; ask the user to approve or execute it manually.",
            pattern_key=match.pattern_key,
            description=match.description,
        )

    description = match.description
    try:
        from tools.user_device.binding import current_machine_id

        if machine_id := current_machine_id():
            description = f"[machine: {machine_id}] {description}"
    except Exception:
        pass

    return _gate._human_decision(
        _gate._COMMAND_GATE,
        command=command,
        description=description,
        pattern_key=match.pattern_key,
        pattern_keys=match.pattern_keys,
        session_key=session_key,
        approval_callback=approval_callback,
        is_cli=is_cli,
        is_gateway=is_gateway,
        is_ask=is_ask,
        smart=False,
        once_only=match.once_only,
        runs_on=env_type,
        boundary=lambda: _gate._boundary_for(env_type, has_host_access),
    )


def run_forced_execute_code_gate(
    code: Any,
    *,
    env_type: str,
    has_host_access: bool = False,
    tool: str = "execute_code",
    config_override: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Thin delegate called by ``approval.gate.check_execute_code_guard`` BEFORE ``_bypass_honoured``."""
    if not has_execute_code_rules(config_override=config_override):
        return None
    script = code if isinstance(code, str) else code()
    match = match_forced_execute_code_approval(script, config_override=config_override)
    if match is None:
        return None

    from agent.redact import redact_approval_display
    from approval import gate as _gate

    session_key = _gate.get_current_session_key()
    if not match.once_only and all(_gate.is_approved(session_key, key) for key in match.pattern_keys):
        return None

    approval_callback, is_cli, is_gateway, is_ask = _gate._presence()
    if getattr(approval_callback, "_is_auto_approve", False) or not (is_cli or is_gateway or is_ask):
        return _gate._blocked(
            f"BLOCKED: {tool} 命中强制人工审批规则（{match.description}），当前无人类在线可审批，已安全拦截。",
            pattern_key=match.pattern_key,
            description=match.description,
        )

    gate_spec, _ = _gate._CODE_GATES[tool]
    command = f"{tool} <<'PY'\n{script}\nPY"
    return _gate._human_decision(
        gate_spec,
        command=command,
        description=match.description,
        pattern_key=match.pattern_key,
        pattern_keys=match.pattern_keys,
        session_key=session_key,
        approval_callback=approval_callback,
        is_cli=is_cli,
        is_gateway=is_gateway,
        is_ask=is_ask,
        smart=False,
        once_only=match.once_only,
        pending_body=lambda: f"**Code:**\n```python\n{redact_approval_display(script)}\n```",
        runs_on=env_type,
        boundary=lambda: _gate._boundary_for(env_type, has_host_access),
    )
