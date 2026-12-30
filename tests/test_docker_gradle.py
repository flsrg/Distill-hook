import hashlib
import json
import shlex

import pytest

from distill_hook.android_setup import android_setup_target
from distill_hook.cli import main
from distill_hook.engine import distill_output
from distill_hook.executor import ShellSpec
from distill_hook.hook import decode_command, handle_payload, should_rewrite
from distill_hook.router import select_filter
from distill_hook.store import OmissionStore


DOCKER = (
    'docker run --rm --platform linux/amd64 --network none --volume "$PWD:/workspace" '
    '--volume gradle-cache:/opt/gradle-home --volume maven-cache:/root/.m2 '
    '--workdir /workspace/app android-screenshot:local ./gradlew '
)


def rewrite(command):
    response = handle_payload({
        "hook_event_name": "PreToolUse", "permission_mode": "dontAsk",
        "tool_name": "Bash", "tool_input": {"command": command},
    })
    if response:
        return response["hookSpecificOutput"]["updatedInput"]["command"]


@pytest.mark.parametrize("command", [
    DOCKER + ":app:test --tests 'example.Test' '-Dorg.gradle.jvmargs=-Xmx5g -XX:+UseParallelGC'",
    'docker run --rm -w /repo -v "$PWD:/repo" android:local ./app/gradlew test',
    'docker run --rm \\\n  --platform=linux/amd64 \\\n  --workdir=/repo image \\\n  ./gradlew test',
    'docker run --rm --mount "type=bind,src=$PWD,dst=/src" registry:5000/sdk:1 sh ./gradlew test',
    'docker exec --workdir /app builder /app/gradlew assembleDebug',
    'docker run --rm -e CI=true --user 1000:1000 gradle:8 gradle test',
    'D=/tmp/project; docker run --rm -v "$D:/app" android:local ./gradlew test',
])
def test_docker_preserves_original_input(command):
    assert should_rewrite(command)
    rewritten = rewrite(command)
    assert rewritten
    assert decode_command(shlex.split(rewritten)[-1]) == command
    assert select_filter(command).name == "gradle"


@pytest.mark.parametrize("command", [
    "docker run --rm image echo ./gradlew test",
    "docker run --rm ./gradlew test",
    "docker run --rm -v ./gradlew image echo",
    "docker run --rm -d image ./gradlew test",
    "docker run --rm --detach=true image ./gradlew test",
    "docker run -it image ./gradlew test",
    "docker exec -t builder ./gradlew test",
    "docker run --entrypoint echo image ./gradlew test",
    "docker run --unknown image ./gradlew test",
    "docker run --rm image sh -c './gradlew test'",
    "docker run --rm image ./gradlew-other test",
    "docker run --rm image ./gradlew test && echo done",
    "docker run --rm image ./gradlew test | tail",
    'docker run -v "$(pwd):/src" image ./gradlew test',
    'docker run -v "$PWD:/src" image ./gradlew test > build.log',
    "docker run --rm image ./gradlew test\nother",
    "docker run --rm image ./gradlew test \\\\\nother",
    "docker run --rm image ./gradlew test --continuous",
    "docker run --rm image ./gradlew test '-t'",
    "docker run --rm image ./gradlew :app:dependencies",
    "docker run --rm image ./gradlew test 'unclosed",
    "docker run --rm image ./gradlew test --dry-run",
    "docker run --rm image ./gradlew test $(echo extra)",
    "echo before\ndocker run --rm image ./gradlew test",
])
def test_unrelated_or_unsafe_docker_is_not_wrapped(command):
    assert not should_rewrite(command)
    assert rewrite(command) is None


def test_docker_routes_only_gradle_and_omits_container_options(tmp_path):
    raw = b"> Task :app:test UP-TO-DATE\n" + b"> Task :app:other UP-TO-DATE\n" * 100
    raw += b"BUILD SUCCESSFUL in 2s\n"
    command = "docker run --rm -e EXAMPLE=private -w /src image ./gradlew :app:test"
    with OmissionStore(tmp_path / "results.db") as store:
        result = distill_output(raw, command=command, store=store)
        assert result.distilled and result.filter_name == "gradle"
        assert b":app:test UP-TO-DATE" in result.output
        assert store.get(result.ref) == raw
        saved, = store.conn.execute("SELECT command FROM omissions").fetchone()
        assert saved == "./gradlew :app:test"


def test_gradle_keeps_deep_docker_cache_failure(tmp_path):
    raw = (
        b"> Task :app:prepare UP-TO-DATE\n" * 120
        + b"FAILURE: Build failed with an exception.\n\n* What went wrong:\n"
        + b"   > Cannot create service because of nested problem\n" * 12
        + b"      > Timeout waiting to lock journal cache.\n"
        + b"        Owner PID: 38\n        Our PID: 38\n"
        + b"        Owner Operation:\n        Our operation:\n"
        + b"        Lock file: /opt/gradle-home/caches/journal-1/journal-1.lock\n\n"
        + b"* Try:\n> Run with --stacktrace\n\nBUILD FAILED in 1m\n"
    )
    with OmissionStore(tmp_path / "results.db") as store:
        result = distill_output(raw, command=DOCKER + ":app:test", store=store)
        assert result.distilled
        assert b"Timeout waiting to lock journal cache" in result.output
        assert b"Owner PID: 38" in result.output and b"journal-1.lock" in result.output
        assert store.get(result.ref) == raw


@pytest.mark.parametrize("kind", ["powershell", "cmd"])
def test_posix_docker_routing_does_not_apply_to_other_shells(monkeypatch, kind):
    monkeypatch.setattr("distill_hook.hook.shell_for_tool", lambda *_: ShellSpec(kind, kind))
    assert not rewrite(DOCKER + "test")


HELPER = """snapshots() {
  shift 2
  docker run --rm image ./gradlew "$@"
}"""
LOADER = """eval "$(sed -n '2,/^}/p' docs/guide.md)" || exit 1"""
CALL = "snapshots offline verify :app:test --tests 'example.Test'"
GUARD = 'docker image inspect image || exit 1'


@pytest.fixture
def registered(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DISTILL_HOOK_STORE", str(tmp_path / "db"))
    config = tmp_path / "home/distill-hook/docker-gradle.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({
        hashlib.sha256(HELPER.encode()).hexdigest(): {
            "source": "docs/guide.md", "commands": ["snapshots offline verify"],
        },
        hashlib.sha256(GUARD.encode()).hexdigest(): {"commands": ["docker run"]},
    }))
    guide = tmp_path / "docs/guide.md"
    guide.parent.mkdir()
    guide.write_text("# Guide\n" + HELPER + "\nother text\n")
    return guide


def test_only_pinned_setup_can_precede_docker(registered):
    assert rewrite(GUARD + "\n" + DOCKER + "test")
    assert not rewrite("echo hello\n" + GUARD + "\n" + DOCKER + "test")
    assert not rewrite(GUARD + "\ndocker run image echo gradle")
    assert not rewrite(GUARD + "\n" + DOCKER + "test | cat")
    assert not rewrite(GUARD + "\n" + CALL)


@pytest.mark.parametrize("prefix", [LOADER, HELPER, HELPER + "\n"])
def test_pinned_helper_uses_reviewed_bytes_and_only_gradle_arguments(registered, prefix):
    rewritten = rewrite(prefix + "\n" + CALL)
    assert rewritten
    decoded = decode_command(shlex.split(rewritten)[-1])
    assert HELPER in decoded and LOADER not in decoded
    assert android_setup_target(decoded) == "./gradlew :app:test --tests example.Test"
    assert select_filter(decoded).name == "gradle"
    for suffix in (" | cat", " > out", " && echo done", " --continuous", " '-t'", " :app:dependencies"):
        assert not rewrite(prefix + "\n" + CALL + suffix)
    assert not rewrite(prefix + "\n" + CALL.replace("verify", "record"))


def test_helper_is_opt_in_and_never_executes_unverified_guide_text(registered, monkeypatch):
    cmd = LOADER + "\n" + CALL
    registered.write_text("# Guide\n" + HELPER.replace("shift 2", "echo changed; shift 2"))
    assert not rewrite(cmd)
    assert not rewrite(HELPER.replace("shift 2", "echo changed; shift 2") + "\n" + CALL)
    assert not rewrite(LOADER.replace("2,/", "1,/") + "\n" + CALL)
    assert not rewrite('eval "$(echo bad)" || exit 1\n' + CALL)
    monkeypatch.setenv("CODEX_HOME", str(registered.parent))
    assert not rewrite(HELPER + "\n" + CALL)


def test_helper_preserves_arguments_and_failed_status(registered, monkeypatch, capsys):
    executable = registered.parent / "docker"
    executable.write_text(
        '#!/bin/sh\n[ "$*" = "run --rm image ./gradlew :app:test --tests example.Test" ] || exit 99\n'
        + 'echo "> Task :app:compile UP-TO-DATE"\n' * 100
        + 'echo "BUILD FAILED in 1s" >&2\nexit 19\n'
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(registered.parent) + ":/bin:/usr/bin")
    rewritten = rewrite(LOADER + "\n" + CALL)
    registered.write_text("changed after the hook decision")
    assert main(shlex.split(rewritten)[1:]) == 19
    summary = capsys.readouterr().out
    assert "[distill#" in summary and "BUILD FAILED" in summary
    assert main(["expand", summary]) == 0
    assert capsys.readouterr().out.count("UP-TO-DATE") == 100
