from __future__ import annotations

from dataclasses import dataclass

from .android_setup import android_setup_target
from .budget import estimate_tokens
from .markers import render_marker
from .router import select_filter
from .store import OmissionStore

MIN_SAVED_TOKENS = 40


@dataclass(frozen=True)
class DistillResult:
    output: bytes
    distilled: bool
    filter_name: str | None
    ref: str | None
    raw_tokens: int
    compact_tokens: int
    reason: str


def distill_output(raw: bytes, *, command: str, store: OmissionStore) -> DistillResult:
    # Exclude setup values from both task matching and the saved command.
    command = android_setup_target(command) or command
    text = raw.decode("utf-8", errors="replace")
    raw_tokens = estimate_tokens(text)
    chosen = select_filter(command)

    def unchanged(reason: str) -> DistillResult:
        return DistillResult(raw, False, chosen.name if chosen else None, None, raw_tokens, raw_tokens, reason)

    if chosen is None:
        return unchanged("unsupported")
    if len(text.splitlines()) < chosen.min_lines:
        return unchanged("too_short")

    try:
        filtered = chosen.distill(command, text)
    except Exception:
        return unchanged("filter_error")

    compact_text = filtered.text.rstrip()
    if not compact_text:
        return unchanged("empty_summary")

    provisional_tokens = estimate_tokens(compact_text) + 30
    if provisional_tokens >= raw_tokens - MIN_SAVED_TOKENS:
        return unchanged("low_savings")

    try:
        ref = store.put(raw, command)
    except Exception:
        return unchanged("storage_error")

    raw_lines = len(text.splitlines())
    compact_lines = len(compact_text.splitlines())
    omitted_lines = max(0, raw_lines - compact_lines)
    omitted_tokens = max(0, raw_tokens - estimate_tokens(compact_text))
    marker = render_marker(ref, omitted_lines, omitted_tokens)
    final_text = f"{compact_text}\n\n{marker}\n"
    final_tokens = estimate_tokens(final_text)
    if final_tokens >= raw_tokens - MIN_SAVED_TOKENS:
        return unchanged("low_savings")

    return DistillResult(
        final_text.encode("utf-8"),
        True,
        chosen.name,
        ref,
        raw_tokens,
        final_tokens,
        "saved",
    )
