"""Extract Gradle filter inputs without running Docker or interpreting shell code."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from pathlib import Path

from .filters.android import GRADLE_COMMAND, SIMPLE_SHELL_PREFIX_RE

# Only consume options of known arity. The first positional word is the image
# (or container), and only the next program can be the Gradle entry point.
_DOCKER_OPTIONS = {
    "-e", "--env", "-w", "--workdir", "-u", "--user",
}
_RUN_OPTIONS = _DOCKER_OPTIONS | {
    "-v", "--volume", "--mount", "--network", "--platform", "--name", "--env-file",
    "--memory", "--cpus", "--pull", "--label", "--add-host", "--tmpfs",
}


def _simple_words(command: str) -> list[str]:
    # Inspect a copy only. Quoted paths and JVM arguments must run verbatim.
    line = re.sub(r"(?<=[ \t])\\\n", "", command)
    if re.search(r"\$\(|[;|&<>`\r\n]", line):
        return []
    try:
        return shlex.split(line)
    except ValueError:
        return []


def docker_gradle_target(command: str) -> str | None:
    words = _simple_words(command)
    if len(words) < 4 or words[0] != "docker" or words[1] not in {"run", "exec"}:
        return None
    run = words[1] == "run"
    options = _RUN_OPTIONS if run else _DOCKER_OPTIONS
    i = 2
    while i < len(words) and words[i].startswith("-"):
        flag, eq, _ = words[i].partition("=")
        if run and words[i] in {"--rm", "--init"}:
            i += 1
        elif flag in options:
            i += 1 if eq else 2
        else:
            return None
    if i + 1 >= len(words) or not re.fullmatch(r"[\w./:@+-]+", words[i]):
        return None
    target = shlex.join(words[i + 1:])
    if GRADLE_COMMAND.match(SIMPLE_SHELL_PREFIX_RE.sub("", target)):
        return target
    return None


def _pins() -> dict:
    """Only the user's private configuration can opt in a reviewed setup."""
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
    try:
        data = json.loads((home / "distill-hook/docker-gradle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _digest(setup: str) -> str:
    return hashlib.sha256(setup.encode("utf-8")).hexdigest()


def pinned_gradle_target(command: str) -> str | None:
    """Match an exact, previously reviewed setup and one final invocation."""
    setup, _, call = command.rpartition("\n")
    if "docker " not in setup or not call:
        return None
    if setup.startswith("{\n") and setup.endswith("\n} || exit 1"):
        setup = setup[2:].removesuffix("\n} || exit 1")
    pin = _pins().get(_digest(setup.rstrip("\n")))
    if not isinstance(pin, dict) or not isinstance(pin.get("commands"), list):
        return None
    for prefix in pin["commands"]:
        if not isinstance(prefix, str) or not call.startswith(prefix + " "):
            continue
        if prefix == "docker run":
            return docker_gradle_target(call)
        if re.fullmatch(r"[a-zA-Z_]\w*(?: [\w-]+)*", prefix):
            args = _simple_words(call[len(prefix):])
            return shlex.join(["./gradlew", *args]) if args else None
    return None


_GUIDE_LOADER = re.compile(
    r"""eval "\$\(sed -n '(?P<start>[1-9]\d{0,4}),/\^}/p' (?P<path>[\w./-]+\.md)\)" \|\| exit 1"""
)


def freeze_guide_setup(command: str, cwd: Path) -> str:
    """Pin the exact guide text before wrapping. Never execute sed or eval here."""
    loader, _, call = command.strip().partition("\n")
    match = _GUIDE_LOADER.fullmatch(loader)
    if not match or "\n" in call or not call:
        return command
    pins = _pins()
    source = match["path"]
    if not any(isinstance(p, dict) and p.get("source") == source for p in pins.values()):
        return command
    try:
        path = (cwd / source).resolve()
        if not path.is_relative_to(cwd.resolve()) or not path.is_file() or path.stat().st_size > 1_000_000:
            return command
        lines = path.read_bytes().decode("utf-8").split("\n")
    except (OSError, ValueError, RuntimeError):
        return command
    start = int(match["start"]) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("}")), None)
    if end is None:
        return command
    setup = "\n".join(lines[start:end + 1])
    pin = pins.get(_digest(setup))
    if not isinstance(pin, dict) or pin.get("source") != source:
        return command
    # Freeze the reviewed function definition so a later file change cannot
    # replace the shell code between the hook decision and execution.
    return "{\n" + setup + "\n} || exit 1\n" + call
