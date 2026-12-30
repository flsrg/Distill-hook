"""Recognize a narrow POSIX assignment list before one Android tool invocation."""
from __future__ import annotations

import re

from .docker_gradle import docker_gradle_target, pinned_gradle_target
from .filters.android import GRADLE_COMMAND, KTLINT_COMMAND, SIMPLE_SHELL_PREFIX_RE

# The only command substitution allowed in setup is the Android Studio JDK lookup.
JDK_READER = (
    r'''"\$\((?:/usr/bin/)?sed -n 's/\^java\\?\.home=//p' '''
    r'''(?:\./)?(?:[\w-]+/)*\.gradle/config\.properties\)"'''
)
_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
_REFERENCE = rf"\$(?:{_NAME}(?![A-Za-z_0-9])|\{{{_NAME}\}})"
_VALUE_CHAR = rf"(?:[\w./:@,+-]|{_REFERENCE})"
_ASSIGNMENT = re.compile(
    rf"(?P<name>{_NAME})=(?:(?P<reader>{JDK_READER})|"
    rf"""'[\w./:@,+ -]+'|"(?:{_VALUE_CHAR}| )+"|{_VALUE_CHAR}+)"""
    r"(?=[ \t;\n]|&&)"
)
_EXPORT = re.compile(r"export[ \t]+")
_SPACE = re.compile(r"[ \t]+")
_SEPARATOR = re.compile(r"(?:;|&&|\n)[ \t\n]*")
_VARIABLE_WRAPPER = re.compile(
    rf'"\$(?P<root>{_NAME}|\{{{_NAME}\}})/(?:[\w. @+-]+/)*gradlew"(?=\s|$)'
)


def android_setup_target(command: str) -> str | None:
    """Return the command for filtering only. Never evaluate or substitute a value."""
    command = command.strip()
    if "\n" in command and (target := pinned_gradle_target(command)):
        return target
    if command.startswith(("docker ", "docker\t")):
        return docker_gradle_target(command)
    if ";" not in command and "&&" not in command and "\n" not in command:
        return None
    pos = 0
    assigned = set()
    while True:
        export = _EXPORT.match(command, pos)
        assignment = _ASSIGNMENT.match(command, export.end() if export else pos)
        if not assignment:
            break
        names = set()
        while assignment:
            name = assignment["name"]
            if assignment["reader"] and name not in {"JAVA_HOME", "J"}:
                return None
            names.add(name)
            pos = assignment.end()
            space = _SPACE.match(command, pos)
            if not space:
                break
            pos = space.end()
            assignment = _ASSIGNMENT.match(command, pos)
        separator = _SEPARATOR.match(command, pos)
        if not separator:
            # Inline assignments belong to the command's environment. Unlike
            # earlier statements, they cannot supply its executable path.
            if assigned and not export and space and "JAVA_HOME" in names:
                break
            return None
        assigned.update(names)
        pos = separator.end()
    if not assigned:
        return None

    target = command[pos:]
    if target.startswith(("docker ", "docker\t")):
        return docker_gradle_target(target)
    launcher = SIMPLE_SHELL_PREFIX_RE.match(target)
    program = target[launcher.end():] if launcher else target
    if GRADLE_COMMAND.match(program) or KTLINT_COMMAND.match(program):
        return target
    wrapper = _VARIABLE_WRAPPER.match(program)
    if wrapper and wrapper["root"].strip("{}") in assigned:
        return "gradlew" + program[wrapper.end():]
    return None
