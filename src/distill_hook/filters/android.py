from __future__ import annotations

import re
from collections import Counter

from .base import FilterResult, OutputFilter, is_error_line


SIMPLE_SHELL_PREFIX_RE = re.compile(
    r"^(?:(?:/usr/bin/|/bin/)?(?:sh|bash))[ \t]+(?![\s-])",
    re.IGNORECASE,
)
_LOCAL_PATH = r"(?:\./(?:[\w.-]+/)*)?"
# Match a literal executable only. Spaces need quoting or a shell escape.
_ABSOLUTE_WRAPPER = (
    r"/(?:(?:[\w.@+~,-]|\\ )+/+)*gradlew"
    r"""|(?P<quote>["'])/(?:[\w.@+~, ()-]+/+)*gradlew(?P=quote)"""
)
GRADLE_COMMAND = re.compile(rf"^(?:gradle|{_LOCAL_PATH}gradlew|{_ABSOLUTE_WRAPPER})(?=\s|$)")
KTLINT_COMMAND = re.compile(
    rf"^(?:{_LOCAL_PATH}ktlint(?:\.jar)?|java\s+-jar\s+{_LOCAL_PATH}ktlint\.jar)(?=\s|$)"
)
_ANSI = re.compile(r"\x1b\[[\d;]*m")
_TASK = re.compile(r"^> Task (:\S+)(?: (.+))?$")
_SUMMARY = re.compile(
    r"^(?:BUILD (?:SUCCESSFUL|FAILED)|\d+ actionable tasks?:|\d+ tests? (?:completed|passed|failed)|"
    r".*Problems report is available at:|.*[Tt]est results? (?:at|saved)|.*[Ss]ee the report at:)"
)
_DIAGNOSTIC = re.compile(
    r"^(?:e: |ERROR:|Caused by:|Execution failed for task|FAILURE:|\* What went wrong:|"
    r"\* Where:|(?:\S.*\.)?\w+(?:Exception|Error)(?::|$))|:\d+:\s*error:"
)
_WARNING = re.compile(r"^(?:w: |warning:|Build file '.*': line )", re.IGNORECASE)


class GradleFilter(OutputFilter):
    name = "gradle"
    min_lines = 24

    def matches_command(self, command: str) -> bool:
        return bool(GRADLE_COMMAND.match(command))

    def distill(self, command: str, output: str) -> FilterResult:
        lines = _ANSI.sub("", output).splitlines()
        requested = set(command.split())
        keep: set[int] = set()
        warnings: dict[str, int] = {}
        tasks = 0
        last_task = None
        problem_start = None
        for i, line in enumerate(lines):
            if line.startswith("* "):
                # Deeply nested Gradle service errors end with the actual
                # cause and lock details, well past the first diagnostic.
                if problem_start is not None:
                    keep.update(range(max(problem_start, i - 8), i))
                problem_start = i if line.startswith("* What went wrong:") else None
            task = _TASK.match(line)
            if task:
                tasks += 1
                last_task = i
                path, status = task.groups()
                if status == "FAILED" or path in requested or path[1:] in requested or (
                    path.rsplit(":", 1)[-1] in requested
                ):
                    keep.add(i)
            elif _SUMMARY.match(line):
                keep.add(i)
            elif _WARNING.match(line):
                warnings.setdefault(line, i)
            elif _DIAGNOSTIC.search(line.strip()) or is_error_line(line):
                if last_task is not None:
                    keep.add(last_task)
                keep.update(range(max(0, i - 1), min(len(lines), i + 6)))

        # Prefer source warnings over recurring JVM startup warnings.
        samples = sorted(warnings, key=lambda s: not s.startswith(("w: ", "Build file '")))[:5]
        for line in samples:
            i = warnings[line]
            keep.add(i)
            if line.startswith("Build file '") and i + 1 < len(lines):
                keep.add(i + 1)
        # Keep the end of an interrupted or atypical build even without a Gradle footer.
        if not any(line.startswith(("BUILD SUCCESSFUL", "BUILD FAILED")) for line in lines):
            keep.update(range(max(0, len(lines) - 12), len(lines)))
        compact = [f"Gradle: {tasks} task lines, {len(warnings)} distinct warning lines"]
        compact.extend(lines[i] for i in sorted(keep) if lines[i].strip())
        return FilterResult("\n".join(compact), len(compact))


class KtlintFilter(OutputFilter):
    name = "ktlint"
    min_lines = 20
    _finding = re.compile(r"^(.+?\.kts?):\d+:\d+:")

    def matches_command(self, command: str) -> bool:
        return bool(KTLINT_COMMAND.match(command))

    def distill(self, command: str, output: str) -> FilterResult:
        lines = _ANSI.sub("", output).splitlines()
        counts: Counter[str] = Counter()
        compact = []
        for line in lines:
            finding = self._finding.match(line)
            if finding:
                path = finding.group(1)
                counts[path] += 1
                if counts[path] > 3 or len(counts) > 30:
                    continue
            compact.append(line)
        compact.insert(0, f"ktlint: findings={sum(counts.values())}, files={len(counts)}")
        return FilterResult("\n".join(compact), len(compact))
