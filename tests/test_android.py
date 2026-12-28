import shlex

import pytest

from distill_hook.engine import distill_output
from distill_hook.hook import decode_command, handle_payload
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
