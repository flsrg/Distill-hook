import json

import pytest

from distill_hook.cli import main
from distill_hook.hook import encode_command, handle_payload
from distill_hook.stats import read_stats, record
from distill_hook.store import OmissionStore


@pytest.fixture(autouse=True)
def isolate_store(tmp_path, monkeypatch):
    monkeypatch.setenv("DISTILL_HOOK_STORE", str(tmp_path / "store.db"))
    monkeypatch.delenv("DISTILL_HOOK_STATS", raising=False)
    monkeypatch.setenv("DISTILL_HOOK_ALLOW_DEFAULT_MODE", "0")


def track(command, mode="dontAsk"):
    return handle_payload({
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "hook_event_name": "PreToolUse",
        "permission_mode": mode,
    }, track=True)


def test_existing_db_and_aggregate_counters(tmp_path, capsys):
    with OmissionStore(tmp_path / "store.db") as store:
        ref = store.put(b"original output", "original command")
    assert read_stats() == []
    for _ in range(2):
        assert track("./gradlew test > private.log 2>&1") is None
    assert track("git diff | cat") is None
    assert track("git diff", mode="default") is None
    assert track("distill-hook stats --json") is None
    assert track("/usr/bin/distill-hook expand 1234567890abcdef") is None
    assert track("./gradlew test")
    assert main(["stats", "--json"]) == 0
    counters = json.loads(capsys.readouterr().out)
    assert {(r["stage"], r["reason"], r["calls"]) for r in counters} == {
        ("skipped", "redirection", 2),
        ("skipped", "pipeline", 1),
        ("skipped", "permission_mode", 1),
        ("wrapped", "eligible", 1),
    }
    assert "private.log" not in str(counters)
    with OmissionStore(tmp_path / "store.db") as store:
        assert store.get(ref) == b"original output"


def test_wrapper_output_and_exit_status(monkeypatch, capsys):
    raw = b"> Task :library:compile UP-TO-DATE\n" * 90 + b"BUILD FAILED in 2s\n"
    monkeypatch.setattr("distill_hook.cli.run_command", lambda *_a, **_kw: (raw, 17))
    args = ["run-encoded", "--shell-kind", "bash", "--shell-path", encode_command("/bin/bash"),
            encode_command("./gradlew test")]
    assert main(args) == 17
    compact = capsys.readouterr().out
    assert "[distill#" in compact and "BUILD FAILED" in compact
    assert main(["expand", compact]) == 0
    assert capsys.readouterr().out.encode() == raw
    assert main(["stats"]) == 0
    assert "Estimated tokens saved" in capsys.readouterr().out
    row, = read_stats()
    assert row["stage"] == "compacted" and row["raw_tokens"] > row["returned_tokens"]
    assert row["family"] == "gradle"


def test_raw_output_counted_separately(monkeypatch, capsys):
    monkeypatch.setattr("distill_hook.cli.run_command", lambda *_a, **_kw: (b"short\n", 0))
    assert main(["run-encoded", "--shell-kind", "sh", "--shell-path", encode_command("/bin/sh"),
                 encode_command("./gradlew test")]) == 0
    assert capsys.readouterr().out == "short\n"
    row, = read_stats()
    assert row["reason"] == "too_short" and row["raw_tokens"] == row["returned_tokens"]


def test_unavailable_or_disabled_stats_never_change_hook_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("DISTILL_HOOK_STATS", "0")
    record("skipped", "unsupported")
    assert not (tmp_path / "store.db").exists()
    monkeypatch.delenv("DISTILL_HOOK_STATS")
    monkeypatch.setenv("DISTILL_HOOK_STORE", str(tmp_path))
    assert track("./gradlew test")
    assert track("./gradlew test | cat") is None
