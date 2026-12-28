"""Best-effort aggregate counters. Never retain commands, paths or output here."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing

from .store import default_store_path


def record(
    stage: str, reason: str, family: str | None = None, raw: int = 0, returned: int = 0
) -> None:
    if os.environ.get("DISTILL_HOOK_STATS") == "0":
        return
    try:
        path = default_store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS stats (
                    stage TEXT, reason TEXT, family TEXT, calls INTEGER,
                    raw_tokens INTEGER, returned_tokens INTEGER,
                    PRIMARY KEY (stage, reason, family)
                )"""
            )
            db.execute(
                """INSERT INTO stats VALUES (?, ?, ?, 1, ?, ?)
                   ON CONFLICT(stage, reason, family) DO UPDATE SET
                       calls = calls + 1,
                       raw_tokens = raw_tokens + excluded.raw_tokens,
                       returned_tokens = returned_tokens + excluded.returned_tokens""",
                (stage, reason, family or "-", raw, returned),
            )
    except (OSError, sqlite3.Error):
        # Neither a busy statistics table nor a read-only store should affect the tool.
        pass


def read_stats() -> list[dict]:
    path = default_store_path()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stats'").fetchone():
            return []
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM stats ORDER BY stage, family, reason")]


def print_stats(*, as_json: bool) -> None:
    rows = read_stats()
    if as_json:
        print(json.dumps(rows))
        return
    if not rows:
        print("No Distill statistics recorded.")
        return
    print(f"{'Stage':<12} {'Filter':<13} {'Reason':<20} {'Calls':>7} {'Raw ~tok':>10} {'Sent ~tok':>10}")
    for row in rows:
        print(
            f"{row['stage']:<12} {row['family']:<13} {row['reason']:<20} "
            f"{row['calls']:>7} {row['raw_tokens']:>10} {row['returned_tokens']:>10}"
        )
    saved = sum(row["raw_tokens"] - row["returned_tokens"] for row in rows)
    print(f"Estimated tokens saved: {saved:,}")
