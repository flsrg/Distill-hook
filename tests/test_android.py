import os
import shlex
import shutil

import pytest

from distill_hook.cli import main
from distill_hook.engine import distill_output
from distill_hook.executor import ShellSpec
from distill_hook.hook import decode_command, handle_payload, should_rewrite
from distill_hook.router import select_filter
from distill_hook.store import OmissionStore


GRADLE = "./UA-android/gradlew -p UA-android :application:testDevDebugUnitTest"
JDK = 'JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"'
READ_JDK = r'''JAVA_HOME="$(sed -n 's/^java\.home=//p' UA-android/.gradle/config.properties)"'''


def hook(command):
    return handle_payload({
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "permission_mode": "dontAsk",
        "tool_input": {"command": command},
    })


@pytest.mark.parametrize("prefix", [
    JDK + " ",
    "CI=1 JAVA_HOME='/Library/JDK 21' ",
    f"export {JDK}; ",
    f"export {JDK} && ",
    f"export {JDK}\n",
    READ_JDK + " ",
    f"export {READ_JDK}; ",
])
def test_java_home_forms_preserve_the_command(prefix):
    command = prefix + GRADLE
    response = hook(command)
    assert response
    rewritten = response["hookSpecificOutput"]["updatedInput"]["command"]
    original = decode_command(shlex.split(rewritten)[-1])
    assert original == command or (rewritten.startswith(prefix) and original == GRADLE)
    assert select_filter(original).name == "gradle"


SETUP = (
    f"export {READ_JDK}; D=/tmp/uuax46298-final.test; H=hotfix/checkin_payment; "
    "W=$D/tree; B=origin/release/7.4.1; O=UA-android/application/build/outputs; "
    "SDK=$HOME/Library/Android/sdk; "
)


@pytest.mark.parametrize(("command", "family"), [
    ("m=app/src/main; t=app/src/test; p=docs/plan.md; " + READ_JDK + " " + GRADLE, "gradle"),
    ('D=/tmp/project; ' + JDK + ' "$D/gradlew" test', "gradle"),
    ('m=app/src; CI=1 ' + READ_JDK + ' ./ktlint "$m/Foo.kt"', "ktlint"),
    (SETUP + GRADLE + " --tests 'ua.CheckinTest' --continue", "gradle"),
    (SETUP + "./UA-android/ktlint.jar --relative src/Foo.kt", "ktlint"),
    (f"D='/tmp/Android Client' && export {JDK} &&\nsh ./gradlew -p \"$D\" test", "gradle"),
    ('D=/tmp/work\nW="$D/tree"\n"$W/UA-android/gradlew" -p "$W/UA-android" test', "gradle"),
    ('D=/tmp/work; "${D}/gradlew" test', "gradle"),
    ('D=/tmp/work; B=$HOME/sdk; ' + READ_JDK.replace("JAVA_HOME=", "J=")
     + '; export JAVA_HOME="$J" PATH="$J/bin:$B:$PATH"; M=build/mapping.txt; '
       '"$D/UA-android/gradlew" -p "$D/UA-android" assembleDebug', "gradle"),
])
def test_android_setup_runs_with_the_original_command(command, family):
    assert should_rewrite(command)
    response = hook(command)
    assert response
    rewritten = response["hookSpecificOutput"]["updatedInput"]["command"]
    decoded = decode_command(shlex.split(rewritten)[-1])
    assert decoded == command
    assert select_filter(decoded).name == family


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell")
def test_inline_jdk_stays_scoped_to_the_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DISTILL_HOOK_STORE", str(tmp_path / "db"))
    config = tmp_path / "UA-android/.gradle"
    config.mkdir(parents=True)
    (config / "config.properties").write_text("java.home=/opt/Java Home\n")
    wrapper = config.parent / "gradlew"
    wrapper.write_text('#!/bin/sh\nprintf "%s:%s" "$JAVA_HOME" "$1"\nexit 13\n')
    wrapper.chmod(0o755)
    command = "m=module; t=tests; " + READ_JDK + ' ./UA-android/gradlew "$m/$t"'
    rewritten = hook(command)["hookSpecificOutput"]["updatedInput"]["command"]
    assert main(shlex.split(rewritten)[1:]) == 13
    assert capsys.readouterr().out == "/opt/Java Home:module/tests"


@pytest.mark.parametrize("command", [
    "D=/tmp; export " + JDK + " ./gradlew test",
    "D=/tmp; " + READ_JDK + " ./gradlew --continuous",
    "D=/tmp; " + READ_JDK + " ./gradlew test | cat",
    "D=/tmp; " + READ_JDK + " echo ./gradlew test",
    'D=/tmp; JAVA_HOME="$(pwd)" ./gradlew test',
    'D=/tmp; W=/other "$W/gradlew" test',
    SETUP + "echo test; " + GRADLE,
    SETUP + "git status",
    SETUP + "sh -c './gradlew test'",
    SETUP + GRADLE + " | tail",
    SETUP + GRADLE + " > build.log",
    SETUP + GRADLE + " && echo done",
    SETUP + GRADLE + "\nother",
    SETUP + GRADLE + " --continuous",
    SETUP + "./gradlew :app:dependencies",
    SETUP + "./ktlint --format Main.kt",
    SETUP + '"$UNSET/gradlew" test',
    SETUP + '"$D/gradlew-helper" test',
    SETUP + '"$D/gradlew" --dry-run',
    SETUP + 'sh\n"$D/gradlew" test',
    SETUP + "./gradlew test $(echo other)",
    SETUP + "sh ./gradlew --watch",
    SETUP + "./gradlew test; ./gradlew assembleDebug",
    'D="/tmp/$(echo other)"; ' + GRADLE,
    'D=$(pwd); ' + GRADLE,
    'D=`pwd`; ' + GRADLE,
    'D="${HOME:-/tmp}"; ' + GRADLE,
    'D="unclosed; ' + GRADLE,
    'D=/tmp || ' + GRADLE,
    'D=/tmp; export -p; ' + GRADLE,
    'D=/tmp; export JAVA_HOME="$(echo /jdk)"; ' + GRADLE,
    'D=/tmp; ' + READ_JDK.replace("home=//p", "home=//e") + "; " + GRADLE,
])
def test_android_setup_does_not_broaden_allowed_commands(command):
    assert not should_rewrite(command)
    assert hook(command) is None


@pytest.mark.parametrize(("kind", "mode"), [
    ("powershell", "dontAsk"), ("cmd", "dontAsk"), ("bash", "default"),
])
def test_android_setup_respects_shell_and_permission_mode(monkeypatch, kind, mode):
    monkeypatch.setenv("DISTILL_HOOK_ALLOW_DEFAULT_MODE", "0")
    monkeypatch.setattr("distill_hook.hook.shell_for_tool", lambda *_: ShellSpec(kind, kind))
    assert handle_payload({
        "hook_event_name": "PreToolUse", "tool_name": "shell_command", "permission_mode": mode,
        "tool_input": {"command": SETUP + GRADLE},
    }) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell")
@pytest.mark.parametrize("shell", ["sh", "bash", "zsh"])
def test_compound_wrapper_keeps_local_variables_and_exit_code(shell, tmp_path, monkeypatch, capsys):
    executable = shutil.which(shell)
    if not executable:
        pytest.skip(f"{shell} unavailable")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DISTILL_HOOK_STORE", str(tmp_path / "store.db"))
    monkeypatch.delenv("WORK", raising=False)
    root = tmp_path / "Android Client"
    root.mkdir()
    wrapper = root / "gradlew"
    wrapper.write_text(
        '#!/bin/sh\n[ "$1" = "$JAVA_HOME/test" ] && [ -z "$WORK" ] || exit 99\n'
        + 'echo "> Task :app:compile UP-TO-DATE"\n' * 120
        + 'echo "BUILD FAILED in 3s" >&2\nexit 17\n'
    )
    wrapper.chmod(0o755)
    command = 'WORK="Android Client"; export JAVA_HOME="$WORK/jdk"; "$WORK/gradlew" "$WORK/jdk/test"'
    response = handle_payload({
        "hook_event_name": "PreToolUse", "tool_name": "shell_command", "permission_mode": "dontAsk",
        "tool_input": {"command": command, "shell": executable},
    })
    assert response
    rewritten = response["hookSpecificOutput"]["updatedInput"]["command"]
    assert main(shlex.split(rewritten)[1:]) == 17
    summary = capsys.readouterr().out
    assert "[distill#" in summary and "BUILD FAILED" in summary
    assert main(["expand", summary]) == 0
    full = capsys.readouterr().out
    assert full.count("UP-TO-DATE") == 120 and full.endswith("BUILD FAILED in 3s\n")
    with OmissionStore(tmp_path / "store.db") as store:
        saved, = store.conn.execute("SELECT command FROM omissions").fetchone()
        assert "WORK=" not in saved


@pytest.mark.parametrize(("prefix", "wrapper"), [
    ("", "/tmp/history/client/UA-android/gradlew"),
    ("", "/var/folders/xy/T//history/UA-android/gradlew"),
    (READ_JDK + " ", "/private/var/folders/ab/T/run.12/client/UA-android/gradlew"),
    (f"export {JDK} && ", '"/Users/dev/Android Projects (local)/gradlew"'),
    ("", "sh '/home/dev/Проект Android/gradlew'"),
    ("", r"/bin/bash /tmp/Android\ Client/gradlew"),
    (JDK + " ", "/opt/builds/main@2/gradlew"),
])
def test_absolute_gradle_wrapper_preserves_shell_input(prefix, wrapper):
    command = f'{wrapper} -p "/tmp/Android Client" :app:testDebugUnitTest --tests "example.Test"'
    response = hook(prefix + command)
    assert response
    rewritten = response["hookSpecificOutput"]["updatedInput"]["command"]
    original = decode_command(shlex.split(rewritten)[-1])
    assert original == prefix + command or (rewritten.startswith(prefix) and original == command)
    assert select_filter(original).name == "gradle"


@pytest.mark.parametrize("command", [
    "/tmp/project/gradlew-helper test",
    "/tmp/project/notgradlew test",
    "/tmp/project/gradlew/tool test",
    "/tmp/project/gradlew.sh test",
    "/tmp/project/gradle test",
    "/tmp/Android Client/gradlew test",
    '"/tmp/Android Client/gradlew"suffix test',
    '"/tmp/Android Client/gradlew test',
    '"/tmp/$(echo project)/gradlew" test',
    "/tmp/*/gradlew test",
    "echo /tmp/project/gradlew test",
    "sh -c '/tmp/project/gradlew test'",
    "/tmp/project/gradlew test | tail -10",
    "/tmp/project/gradlew test > build.log",
    "/tmp/project/gradlew test && echo done",
    "/tmp/project/gradlew test --continuous",
    "/tmp/project/gradlew :app:dependencies",
])
def test_absolute_gradle_wrapper_requires_literal_executable_and_safe_command(command):
    assert hook(command) is None


@pytest.mark.parametrize("command", [
    'export JAVA_HOME="$(echo bad)"; ' + GRADLE,
    READ_JDK.replace("home=//p", "home=//e") + " " + GRADLE,
    READ_JDK.replace("UA-android/", "../") + " " + GRADLE,
    f"export {JDK}; echo side-effect; {GRADLE}",
    f"export {JDK}; {GRADLE} | cat",
    f"export {JDK}; git status",
    f"export {JDK}; {GRADLE} --continuous",
    'JAVA_HOME="/jdk; echo a" ' + GRADLE,
    f"{JDK} {GRADLE} > build.log 2>&1",
    'JAVA_HOME="bad path ' + GRADLE,
    "./UA-android/ktlint.jar --format Foo.kt",
    "./UA-android/ktlint.jar-helper Foo.kt",
    "./gradlew-helper test",
    "./gradlew :application:dependencies",
    "./gradlew :application:assembleDebug --dry-run",
])
def test_unsupported_forms_pass_through(command):
    assert hook(command) is None


@pytest.mark.parametrize("command", [
    "./UA-android/ktlint.jar --relative App.kt", "ktlint App.kt", "java -jar ./ktlint.jar App.kt",
])
def test_ktlint(command, tmp_path):
    assert hook(command)
    raw = "".join(f"App.kt:{i}:1: Unexpected indent (standard:indent)\n" for i in range(100))
    raw += "Other.kt:2:6: Incorrect spacing (standard:spacing)\nSummary error count (descending) by rule:\n  standard:indent: 100\n"
    with OmissionStore(tmp_path / "db") as store:
        result = distill_output(raw.encode(), command=command, store=store)
        assert result.distilled and result.filter_name == "ktlint"
        assert b"App.kt:0:1" in result.output and b"Other.kt:2:6" in result.output
        assert b"standard:indent: 100" in result.output
        assert store.get(result.ref) == raw.encode()


def test_gradle_preserves_outcomes_and_failures(tmp_path):
    noise = [f"> Task :library{i}:compileDebugKotlin UP-TO-DATE" for i in range(130)]
    evidence = [
        "> Task :application:testDevDebugUnitTest FROM-CACHE",
        "> Task :application:testDevDebugUnitTest NO-SOURCE",
        "> Task :application:testDevDebugUnitTest SKIPPED",
        "e: file:///src/Booking.kt:42:12 Unresolved reference 'pay'",
        "BookingTest > pay FAILED",
        "    java.lang.AssertionError at BookingTest.kt:18",
        "26 tests completed, 1 failed, 2 skipped",
        "FAILURE: Build failed with an exception.",
        "* What went wrong:",
        "Execution failed for task ':application:testDevDebugUnitTest'.",
        "> See the report at: file:///reports/test/index.html",
        "BUILD FAILED in 2s",
        "132 actionable tasks: 2 executed, 130 up-to-date",
    ]
    raw = "\n".join(noise + evidence[:4] + noise + evidence[4:]).encode()
    with OmissionStore(tmp_path / "db") as store:
        result = distill_output(raw, command=JDK + " " + GRADLE, store=store)
        assert result.distilled and result.filter_name == "gradle"
        for item in evidence:
            assert item.encode() in result.output
        assert result.output.count(b"BUILD FAILED") == 1
        assert store.get(result.ref) == raw


def test_gradle_does_not_confuse_search_terms_with_executables():
    assert select_filter("rg ./gradlew").name == "search"
    assert select_filter("git diff -- ktlint.jar").name == "git_diff"


def test_gradle_success_keeps_requested_task_and_summary(tmp_path):
    lines = [f"> Task :library{i}:preBuild UP-TO-DATE" for i in range(120)]
    lines[:0] = [f"WARNING: JDK notice {i}" for i in range(8)]
    lines.append("w: file:///src/Payment.kt:12:4 Unused variable")
    task = "> Task :application:testDevDebugUnitTest UP-TO-DATE"
    lines.insert(50, task)
    lines.extend(["BUILD SUCCESSFUL in 5s", "121 actionable tasks: 121 up-to-date"])
    with OmissionStore(tmp_path / "db") as store:
        result = distill_output("\n".join(lines).encode(), command=GRADLE, store=store)
        assert result.distilled and task.encode() in result.output
        assert b"Unused variable" in result.output
        assert b"BUILD SUCCESSFUL" in result.output
        assert len(result.output.splitlines()) < 15
