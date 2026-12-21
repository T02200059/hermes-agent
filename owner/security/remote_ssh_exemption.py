"""[owner] C34: Remote-SSH gateway lifecycle exemption.

``ssh <remote-host> 'systemctl restart hermes-gateway'`` restarts a gateway
that is NOT this process's supervisor: SIGTERM only travels down the local
process tree. The guard still fails closed for ssh to localhost / this host,
for ProxyCommand/LocalCommand (both execute locally), and for any local
segment left on the same command line.
"""

from __future__ import annotations

import ast
import ipaddress
import os
import platform
import re
import shlex
import socket
from typing import Optional

_SSH_OPTIONS_WITH_VALUE = frozenset({
    "-b", "-c", "-D", "-e", "-E", "-F", "-i", "-I", "-J", "-L", "-l", "-m",
    "-O", "-o", "-p", "-Q", "-R", "-S", "-W", "-w",
})
_WRAPPER_COMMANDS = frozenset({
    "sudo", "env", "nohup", "time", "timeout", "command", "exec", "nice",
    "ionice", "stdbuf",
})
_PIPE_TO_LOCAL_SHELL_RE = re.compile(r"\|\s*(?:bash|sh|zsh|dash|ksh|fish)\b", re.IGNORECASE)

_LOCAL_HOST_NAMES: Optional[frozenset] = None


def _local_host_names() -> frozenset:
    """Names that resolve to this machine, for ssh-target comparison."""
    global _LOCAL_HOST_NAMES
    if _LOCAL_HOST_NAMES is None:
        names = {"localhost", "localhost.localdomain", "ip6-localhost"}
        for raw in (socket.gethostname(), platform.node()):
            host = (raw or "").strip().lower().rstrip(".")
            if host:
                names.add(host)
                names.add(host.split(".")[0])
        _LOCAL_HOST_NAMES = frozenset(names)
    return _LOCAL_HOST_NAMES


def _is_local_ssh_target(target: str) -> bool:
    """True when *target* is this machine (or a loopback alias) — never exempt."""
    host = (target or "").strip().lower().rstrip(".")
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    if host.startswith("["):
        host = host[1:host.index("]")] if "]" in host else host.strip("[]")
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    if not host or host in _local_host_names():
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host.split(".")[0] in _local_host_names()
    return address.is_loopback or address.is_unspecified


def _split_shell_segments(command: str) -> list[str]:
    """Split on ; && || | and newlines, ignoring separators inside quotes."""
    segments: list[str] = []
    buffer: list[str] = []
    quote: Optional[str] = None
    index, length = 0, len(command)
    while index < length:
        char = command[index]
        if quote is not None:
            buffer.append(char)
            if char == "\\" and quote == '"' and index + 1 < length:
                buffer.append(command[index + 1])
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char == "\\" and index + 1 < length:
            buffer.append(char)
            buffer.append(command[index + 1])
            index += 2
            continue
        if char in "'\"":
            quote = char
            buffer.append(char)
            index += 1
            continue
        if command[index:index + 2] in ("&&", "||"):
            segments.append("".join(buffer))
            buffer = []
            index += 2
            continue
        if char in ";|\n":
            segments.append("".join(buffer))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    segments.append("".join(buffer))
    return [segment.strip() for segment in segments if segment.strip()]


def _strip_command_wrappers(argv: list[str]) -> list[str]:
    """Drop leading sudo/env/timeout/... wrappers so argv[0] can be inspected."""
    index = 0
    while index < len(argv):
        executable = os.path.basename(argv[index])
        if executable not in _WRAPPER_COMMANDS:
            return argv[index:]
        index += 1
        while index < len(argv):
            argument = argv[index]
            if executable == "env" and "=" in argument and not argument.startswith("-"):
                index += 1
                continue
            if executable == "timeout" and not argument.startswith("-"):
                index += 1
                break
            if executable in ("nice", "ionice", "stdbuf") and (
                argument.startswith("-") or argument.isdigit()
            ):
                index += 1
                continue
            if executable == "sudo" and argument in ("-n", "-E", "-H", "-S", "-k", "-b"):
                index += 1
                continue
            if executable == "sudo" and argument in (
                "-u", "-g", "-p", "-C", "-h", "-r", "-t", "-U"
            ):
                index += 2
                continue
            break
    return []


def _ssh_target_host(argv: list[str]) -> Optional[str]:
    """The destination of an ssh argv (skipping options), else None."""
    index = 1
    while index < len(argv):
        argument = argv[index]
        if argument == "--":
            index += 1
            break
        if not argument.startswith("-") or argument == "-":
            break
        flag = argument.split("=", 1)[0]
        index += 2 if flag in _SSH_OPTIONS_WITH_VALUE and "=" not in argument else 1
    return argv[index] if index < len(argv) else None


def _remote_ssh_host(segment: str) -> Optional[str]:
    """Host of *segment* when it is an ssh invocation against a remote machine."""
    try:
        argv = shlex.split(segment, comments=False, posix=True)
    except ValueError:
        return None
    argv = _strip_command_wrappers(argv)
    if not argv or os.path.basename(argv[0]) != "ssh":
        return None
    lowered = " ".join(argv).lower()
    if "proxycommand" in lowered or "localcommand" in lowered:
        return None
    target = _ssh_target_host(argv)
    if not target or _is_local_ssh_target(target):
        return None
    return target


def command_without_remote_ssh_segments(command: str) -> Optional[str]:
    """*command* minus its remote-ssh segments, or None when nothing local remains."""
    if not isinstance(command, str) or not command.strip():
        return command
    if _PIPE_TO_LOCAL_SHELL_RE.search(command):
        return command
    remote: list[str] = []
    local: list[str] = []
    for segment in _split_shell_segments(command):
        if segment.lstrip().startswith("#"):
            continue
        if _remote_ssh_host(segment):
            remote.append(segment)
        else:
            local.append(segment)
    if not remote:
        return command
    if not local:
        return None
    return " && ".join(local)


_SUBPROCESS_CALL_NAMES = frozenset({"run", "call", "check_call", "check_output", "Popen"})


def _call_exec_argv(node: ast.Call) -> Optional[list[str]]:
    """Literal argv of a subprocess/os exec call, or None when not statically known."""
    function = node.func
    if isinstance(function, ast.Attribute):
        owner = function.value.id if isinstance(function.value, ast.Name) else ""
        if owner == "subprocess":
            if function.attr not in _SUBPROCESS_CALL_NAMES:
                return None
        elif owner == "os":
            if function.attr not in ("system", "popen"):
                return None
        else:
            return None
    elif isinstance(function, ast.Name):
        if function.id not in ("system", "popen"):
            return None
    else:
        return None
    if not node.args:
        return None
    first = node.args[0]
    if isinstance(first, (ast.List, ast.Tuple)):
        values: list[str] = []
        for element in first.elts:
            if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
                return None
            values.append(element.value)
        return values
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        try:
            return shlex.split(first.value, comments=False, posix=True)
        except ValueError:
            return None
    return None


def _call_is_remote_ssh(node: ast.Call) -> bool:
    argv = _call_exec_argv(node)
    if not argv or os.path.basename(argv[0]) != "ssh":
        return False
    lowered = " ".join(argv).lower()
    if "proxycommand" in lowered or "localcommand" in lowered:
        return False
    target = _ssh_target_host(argv)
    return bool(target and not _is_local_ssh_target(target))


def _blank_source_span(lines: list[str], node: ast.Call) -> None:
    """Blank *node*'s source span with spaces, keeping newlines (UTF-8 offsets)."""
    first = node.lineno - 1
    last = (node.end_lineno or node.lineno) - 1
    for row in range(first, min(last, len(lines) - 1) + 1):
        line = lines[row]
        encoded = line.encode("utf-8")
        start_byte = node.col_offset if row == first else 0
        end_byte = node.end_col_offset if row == last else len(encoded)
        start = len(encoded[:start_byte].decode("utf-8", "ignore"))
        end = len(encoded[:end_byte].decode("utf-8", "ignore"))
        if end <= start:
            continue
        chars = list(line)
        blanked = ["\n" if char == "\n" else " " for char in chars[start:end]]
        lines[row] = "".join(chars[:start] + blanked + chars[end:])


def code_without_remote_ssh_calls(code: str) -> str:
    """*code* with remote-ssh subprocess/os call spans blanked, for text scanning."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return code
    lines = code.splitlines(keepends=True)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_is_remote_ssh(node):
            _blank_source_span(lines, node)
    return "".join(lines)
