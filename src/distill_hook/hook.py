from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .android_setup import JDK_READER, android_setup_target
from .docker_gradle import freeze_guide_setup
from .executor import ShellSpec
from .filters.android import GRADLE_COMMAND, KTLINT_COMMAND
from .router import normalize_command, select_filter
from .stats import record

SHELL_TOOL_NAMES = {"shell_command", "Bash", "PowerShell", "Shell"}
UNSAFE_META_RE = re.compile(r"(?:\$\(|`|\n|\r|&&|\|\||[;|&<>])")
SAFE_PERMISSION_MODES = {"dontAsk", "bypassPermissions"}

SAFE_START_RE = re.compile(
    r"^(?:(?:[^\s=]+=[^\s]+\s+)*)"
    r"(?:"
    r"(?:[^\s/\\]+[/\\])*?(?:pytest|py\.test|jest|vitest|ruff|eslint|mypy|pyright|tsc)\b|"
    r"cargo\s+(?:test|nextest|build|check|clippy)\b|"
    r"go\s+test\b|"
    r"(?:npm|pnpm)\s+(?:test|build|run\s+(?:test|build))\b|"
    r"yarn\s+(?:test|build)\b|"
    r"git\s+(?:status|log|diff)\b|gh\s+pr\s+diff\b|"
    r"(?:make|cmake|mvn)\b|docker\s+(?:build|logs)\b|"
    r"terraform\s+plan\b|kubectl\s+logs\b|journalctl\b|"
    r"(?:rg|grep|find|fd|ls|tree)\b|tail\s+-n\b|cat\s+[^\s]+\.log\b"
    r")",
    re.IGNORECASE,
)

_JDK_PATH = r"""(?:'/[\w./ +@-]+'|"/[\w./ +@-]+"|/[\w./+@-]+)"""
_JAVA_SETUP = re.compile(
    rf"^(?:export[ \t]+JAVA_HOME=(?:{_JDK_PATH}|{JDK_READER})[ \t]*(?:&&|;|\n)[ \t]*"
    rf"|JAVA_HOME={JDK_READER}[ \t]+)"
)

_LOG_COMMAND_RE = re.compile(r"^(?:docker\s+logs|kubectl\s+logs|journalctl|tail\s+-n)\b", re.I)
_FOLLOW_FLAG_RE = re.compile(r"(?:^|\s)(?:-f|-F|--follow(?:=\S+)?)(?=\s|$)", re.I)
_WATCH_FLAG_RE = re.compile(r"(?:^|\s)--watch(?:All)?(?:=\S+)?(?=\s|$)", re.I)
_DISTILL_HOOK_HANDLER_RE = re.compile(
    r"(?:^|[/\\])distill-hook(?:\.exe)?(?:['\"])?\s+codex-hook\s*$",
    re.IGNORECASE,
)
_READ_ONLY_SED_PRELUDE_RE = re.compile(
    r"""^\s*
    (?P<prelude>
        (?:/usr/bin/|/bin/)?sed
        \s+-n
        \s+(?:'[^'\r\n]*'|"[^"]*"|[^\s;&|<>\r\n]+)
        \s+(?:'[^'\r\n]*'|"[^"]*"|[^\s;&|<>\r\n]+)
    )
    \s+&&\s+
    (?P<tail>.+?)
    \s*$""",
    re.VERBOSE,
)


def encode_command(command: str) -> str:
    return base64.urlsafe_b64encode(command.encode("utf-8")).decode("ascii").rstrip("=")


def decode_command(encoded: str) -> str:
    padded = encoded + "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")


def _config_path() -> Path:
    return codex_home() / "distill-hook" / "config.json"


def _read_config() -> dict[str, Any]:
    try:
        data = json.loads(_config_path().read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def allow_default_mode() -> bool:
    override = os.environ.get("DISTILL_HOOK_ALLOW_DEFAULT_MODE")
    if override is not None:
        return override.strip().lower() in {"1", "true", "yes", "on"}
    return _read_config().get("allow_default_mode") is True


def _is_long_running_mode(command: str) -> bool:
    if _WATCH_FLAG_RE.search(command):
        return True
    return bool(_LOG_COMMAND_RE.search(command) and _FOLLOW_FLAG_RE.search(command))


def _skip_reason(command: str, *, posix: bool = True) -> str | None:
    stripped = command.strip()
    if not stripped or "distill-hook run-encoded" in stripped:
        return "empty_or_wrapped"
    # Inspect only the final invocation. The original compound command must
    # run in one shell so its non-exported variables still resolve.
    if posix:
        stripped = android_setup_target(stripped) or stripped
    elif re.match(r"docker\s+(?:run|exec)\b", stripped):
        return "unsupported"
    if UNSAFE_META_RE.search(stripped):
        if ">" in stripped or "<" in stripped:
            return "redirection"
        if "$(" in stripped or "`" in stripped:
            return "substitution"
        if "|" in stripped and "||" not in stripped:
            return "pipeline"
        return "shell_syntax"
    normalized = normalize_command(stripped)
    if GRADLE_COMMAND.match(normalized):
        if re.search(r"(?:^|\s)(?:--continuous|-t)(?:\s|$)", normalized):
            return "long_running"
        if re.search(
            r"(?:\s|:)(?:tasks|properties|dependencies|dependencyInsight|projects|help|"
            r"buildEnvironment|signingReport|--dry-run|-m)(?=\s|$)", normalized,
        ):
            return "requested_report"
    elif KTLINT_COMMAND.match(normalized):
        if re.search(r"(?:^|\s)(?:--format|-F)(?:\s|=|$)", normalized):
            return "mutating"
    elif not SAFE_START_RE.search(normalized):
        return "unsupported"
    if _is_long_running_mode(normalized):
        return "long_running"
    if re.search(r"\bfind\b.*\s-(?:exec|delete|execdir|ok)\b", normalized):
        return "mutating"
    return None if select_filter(normalized) is not None else "unsupported"


def should_rewrite(command: str) -> bool:
    return _skip_reason(command) is None


def _split_java_setup(command: str) -> tuple[str, str] | None:
    match = _JAVA_SETUP.match(command)
    if not match:
        return None
    tail = command[match.end():]
    if UNSAFE_META_RE.search(tail):
        return None
    target = normalize_command(tail)
    if not (GRADLE_COMMAND.match(target) or KTLINT_COMMAND.match(target)):
        return None
    return match.group(), tail


def _split_safe_read_only_prelude(command: str) -> tuple[str, str] | None:
    match = _READ_ONLY_SED_PRELUDE_RE.match(command)
    if match is None:
        return None

    prelude = match.group("prelude")
    tail = match.group("tail")
    if UNSAFE_META_RE.search(prelude):
        return None
    try:
        args = shlex.split(prelude, posix=True)
    except ValueError:
        return None

    if len(args) != 4 or Path(args[0]).name != "sed" or args[1] != "-n":
        return None
    if re.fullmatch(r"\d+(?:,\d+)?p", args[2]) is None:
        return None
    if args[3].startswith("-"):
        return None

    return f"{prelude} && ", tail


def _kind_for_path(path: str) -> str | None:
    name = Path(path).stem.lower()
    if name in {"bash", "zsh", "sh", "cmd"}:
        return name
    if name in {"pwsh", "powershell"}:
        return "powershell"
    return None


def _existing(path: str | None) -> str | None:
    if not path:
        return None
    return path if Path(path).is_file() else None


def _resolve_named_shell(
    kind: str,
    preferred: str | None = None,
    *,
    login: bool = False,
) -> ShellSpec | None:
    if preferred and _kind_for_path(preferred) == kind:
        existing = _existing(preferred)
        if existing:
            return ShellSpec(kind, existing, login)

    names: tuple[str, ...]
    fallbacks: tuple[str, ...]
    if kind == "bash":
        names, fallbacks = ("bash",), ("/bin/bash", "/usr/bin/bash")
    elif kind == "zsh":
        names, fallbacks = ("zsh",), ("/bin/zsh",)
    elif kind == "sh":
        names, fallbacks = ("sh",), ("/bin/sh",)
    elif kind == "powershell":
        names = ("pwsh", "powershell")
        fallbacks = (
            r"C:\Program Files\PowerShell\7\pwsh.exe",
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            "/usr/local/bin/pwsh",
        )
    elif kind == "cmd":
        names = ("cmd.exe", "cmd")
        fallbacks = tuple(filter(None, (os.environ.get("COMSPEC"),)))
    else:
        return None

    for name in names:
        found = shutil.which(name)
        if found:
            return ShellSpec(kind, found, login)
    for path in fallbacks:
        existing = _existing(path)
        if existing:
            return ShellSpec(kind, existing, login)
    return None


def _posix_user_shell() -> str | None:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_shell or None
    except Exception:
        return None


def _codex_default_shell(*, login: bool = False) -> ShellSpec | None:
    if os.name == "nt":
        return _resolve_named_shell("powershell", login=login) or _resolve_named_shell(
            "cmd", login=login
        )

    preferred = _posix_user_shell()
    preferred_kind = _kind_for_path(preferred) if preferred else None
    if preferred_kind in {"bash", "zsh", "sh"}:
        resolved = _resolve_named_shell(preferred_kind, preferred, login=login)
        if resolved is not None:
            return resolved
    fallback_order = (
        ("zsh", "bash", "sh")
        if sys.platform == "darwin"
        else ("bash", "zsh", "sh")
    )
    for kind in fallback_order:
        resolved = _resolve_named_shell(kind, login=login)
        if resolved is not None:
            return resolved
    return None


def shell_for_tool(tool_name: str, tool_input: dict[str, Any]) -> ShellSpec | None:
    if tool_name == "Bash":
        return _resolve_named_shell("bash")
    if tool_name == "PowerShell":
        return _resolve_named_shell("powershell")
    if tool_name in {"shell_command", "Shell"}:
        login = tool_input.get("login") is True
        selected = tool_input.get("shell")
        if selected is not None:
            if not isinstance(selected, str):
                return None
            kind = _kind_for_path(selected)
            if kind is None:
                return None
            return _resolve_named_shell(kind, selected, login=login)
        return _codex_default_shell(login=login)
    return None


def _rewrite_executable() -> str:
    override = os.environ.get("DISTILL_HOOK_COMMAND")
    if override:
        return override

    configured = _read_config().get("executable")
    if isinstance(configured, str):
        configured_path = Path(configured).expanduser()
        if configured_path.is_file():
            return str(configured_path.absolute())

    current = Path(sys.argv[0]).expanduser()
    if current.name.lower() in {"distill-hook", "distill-hook.exe"} and current.is_file():
        return str(current.absolute())

    located = shutil.which("distill-hook")
    return located or "distill-hook"


def rewritten_command(command: str, shell: ShellSpec) -> str:
    encoded = encode_command(command)
    shell_path = encode_command(shell.executable)
    executable = _rewrite_executable()
    login_arg = " --login-shell" if shell.login else ""
    args = (
        f"run-encoded --shell-kind {shell.kind} --shell-path {shell_path}"
        f"{login_arg} {encoded}"
    )
    if os.name == "nt":
        quoted_executable = subprocess.list2cmdline([executable])
        if shell.kind == "powershell":
            return f"& {quoted_executable} {args}"
        return f"{quoted_executable} {args}"
    return f"{shlex.quote(executable)} {args}"


def handle_payload(payload: dict[str, Any], *, track: bool = False) -> dict[str, Any] | None:
    if payload.get("hook_event_name") != "PreToolUse":
        return None
    tool_name = payload.get("tool_name")
    if tool_name not in SHELL_TOOL_NAMES:
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    if re.match(r"^(?:\S*/)?distill-hook(?:\.exe)?\s+(?:stats|expand|run-encoded)\b", command):
        return None
    shell = shell_for_tool(str(tool_name), tool_input)
    if shell is None:
        if track:
            record("skipped", "unknown_shell")
        return None

    rewrite_target = command
    prelude = ""
    posix = shell.kind in {"bash", "zsh", "sh"}
    if posix:
        if command.lstrip().startswith("eval "):
            cwd = Path(tool_input.get("workdir") or payload.get("cwd") or os.getcwd())
            rewrite_target = freeze_guide_setup(command, cwd)
        split = _split_java_setup(command) or _split_safe_read_only_prelude(command)
        if split is not None:
            prelude, rewrite_target = split

    reason = _skip_reason(rewrite_target, posix=posix and not prelude)
    if reason:
        if track:
            command_start = normalize_command(rewrite_target)
            family = None
            if GRADLE_COMMAND.match(command_start):
                family = "gradle"
            elif KTLINT_COMMAND.match(command_start):
                family = "ktlint"
            record("skipped", reason, family)
        return None

    permission_mode = payload.get("permission_mode")
    if permission_mode not in SAFE_PERMISSION_MODES and not allow_default_mode():
        if track:
            record("skipped", "permission_mode")
        return None
    rewritten = prelude + rewritten_command(rewrite_target, shell)
    if track:
        chosen = select_filter(rewrite_target)
        record("wrapped", "eligible", chosen.name if chosen else None)
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": "Distill noisy command output before returning it to the model.",
            "updatedInput": {"command": rewritten},
        }
    }


def hook_main() -> int:
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
        response = handle_payload(payload, track=True)
        if response is not None:
            json.dump(response, sys.stdout, separators=(",", ":"))
            sys.stdout.write("\n")
    except Exception:
        return 0
    return 0


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()


def _resolve_hook_executable(executable: str | None = None) -> str:
    """Resolve the CLI path now so Codex Desktop does not depend on its PATH."""
    candidates: list[str] = []
    if executable:
        candidates.append(executable)
    else:
        override = os.environ.get("DISTILL_HOOK_COMMAND")
        if override:
            candidates.append(override)
        if Path(sys.argv[0]).name.lower() in {"distill-hook", "distill-hook.exe"}:
            candidates.append(sys.argv[0])
        located = shutil.which("distill-hook")
        if located:
            candidates.append(located)

    for candidate in candidates:
        expanded = str(Path(candidate).expanduser())
        path = Path(expanded)
        if not path.is_absolute():
            located = shutil.which(expanded)
            if located:
                path = Path(located)
        if path.is_file():
            return str(path.absolute())

    raise RuntimeError(
        "Cannot locate the distill-hook executable. Install it with pipx or ensure "
        "distill-hook is available on PATH before running install-hook."
    )


def _hook_command(executable: str) -> str:
    if os.name == "nt":
        quoted = subprocess.list2cmdline([executable])
    else:
        quoted = shlex.quote(executable)
    return f"{quoted} codex-hook"


def _is_distill_hook_handler(handler: dict[str, Any], marker: str | None = None) -> bool:
    if handler.get("type") != "command":
        return False
    command = handler.get("command")
    if not isinstance(command, str):
        return False
    normalized = command.strip()
    if marker is not None and normalized == marker.strip():
        return True
    return bool(_DISTILL_HOOK_HANDLER_RE.search(normalized))


def install_codex_hook(
    *,
    allow_default: bool = False,
    executable: str | None = None,
) -> Path:
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    path = home / "hooks.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError(f"Cannot parse existing {path}: {exc}") from exc
    else:
        data = {}
    if not isinstance(data, dict):
        raise RuntimeError(f"Expected object in {path}")
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise RuntimeError(f"Expected 'hooks' object in {path}")
    pre = hooks.setdefault("PreToolUse", [])
    if not isinstance(pre, list):
        raise RuntimeError(f"Expected hooks.PreToolUse array in {path}")

    resolved_executable = _resolve_hook_executable(executable)
    marker = _hook_command(resolved_executable)
    installed = False
    changed = False
    for group in pre:
        if not isinstance(group, dict):
            continue
        handlers = group.get("hooks")
        if not isinstance(handlers, list):
            continue
        for handler in handlers:
            if isinstance(handler, dict) and _is_distill_hook_handler(handler, marker):
                installed = True
                if handler.get("command") != marker:
                    handler["command"] = marker
                    changed = True

    if not installed:
        pre.append(
            {
                "matcher": "^(?:shell_command|Bash|PowerShell|Shell)$",
                "hooks": [
                    {
                        "type": "command",
                        "command": marker,
                        "timeout": 5,
                        "statusMessage": "Checking output distillation...",
                    }
                ],
            }
        )
        changed = True

    if changed or not path.exists():
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    config_path = _config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    existing_config = _read_config()
    existing_allow = existing_config.get("allow_default_mode") is True
    existing_config["allow_default_mode"] = bool(allow_default or existing_allow)
    existing_config["executable"] = resolved_executable
    config_path.write_text(json.dumps(existing_config, indent=2) + "\n", encoding="utf-8")
    return path
