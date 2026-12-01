"""Deterministic CRLF-safe README marker state machine."""

from __future__ import annotations

import re
from dataclasses import dataclass

_START_RE = re.compile(r"^<!--\s*strata:section:([a-z0-9-]+):start\s*-->$")
_END_RE = re.compile(r"^<!--\s*strata:section:([a-z0-9-]+):end\s*-->$")


def start_marker(section_id: str) -> str:
    return f"<!-- strata:section:{section_id}:start -->"


def end_marker(section_id: str) -> str:
    return f"<!-- strata:section:{section_id}:end -->"


@dataclass
class MarkedBlock:
    section_id: str
    start_line: int
    end_line: int
    inner_text: str


def _detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def parse_markers(readme_text: str) -> dict[str, MarkedBlock]:
    """Parse balanced `strata:section:<id>:start` / `:end` blocks in `readme_text`."""
    lines = readme_text.splitlines()
    blocks: dict[str, MarkedBlock] = {}
    open_id: str | None = None
    open_start = -1

    for idx, line in enumerate(lines):
        stripped = line.strip()
        start_m = _START_RE.match(stripped)
        if start_m and open_id is None:
            open_id = start_m.group(1)
            open_start = idx
            continue
        end_m = _END_RE.match(stripped)
        if end_m and open_id is not None and end_m.group(1) == open_id:
            inner = "\n".join(lines[open_start + 1 : idx])
            blocks[open_id] = MarkedBlock(
                section_id=open_id,
                start_line=open_start,
                end_line=idx,
                inner_text=inner,
            )
            open_id = None
            open_start = -1
    return blocks


def apply_sections(
    readme_text: str,
    rendered: dict[str, str],
    section_order: list[str],
    *,
    init: bool = False,
) -> tuple[str, list[str], list[str]]:
    """Apply `rendered` section contents to `readme_text`.

    - Preserves original line endings (`\\r\\n` vs `\\n`).
    - 0 existing markers (or `init=True` for missing sections): bootstrap after first H1 heading.
    - `>=1` existing markers: replace only existing marked blocks; deleted markers are skipped.

    Returns `(new_readme, updated_ids, skipped_ids)`.
    """
    nl = _detect_newline(readme_text)
    existing = parse_markers(readme_text)
    has_trailing_nl = readme_text.endswith(("\n", "\r\n"))

    if not existing:
        lines = readme_text.splitlines()
        h1_idx = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("# ")), -1)
        blocks_lines: list[str] = []
        updated: list[str] = []
        for sid in section_order:
            if sid not in rendered:
                continue
            updated.append(sid)
            blocks_lines.extend(
                [
                    start_marker(sid),
                    *rendered[sid].splitlines(),
                    end_marker(sid),
                    "",
                ]
            )
        if h1_idx >= 0:
            before = lines[: h1_idx + 1]
            after = lines[h1_idx + 1 :]
            if after and after[0].strip() != "":
                after = ["", *after]
            out_lines = [*before, "", *blocks_lines, *after]
        else:
            out_lines = [*blocks_lines, *lines]
        result = nl.join(out_lines)
        if has_trailing_nl or not readme_text:
            result = result.rstrip("\r\n") + nl
        return result, updated, []

    lines = readme_text.splitlines()
    updated = []
    skipped = []
    # Replace blocks from bottom to top so line indices stay valid.
    for sid, block in sorted(existing.items(), key=lambda item: item[1].start_line, reverse=True):
        if sid not in rendered:
            continue
        new_inner = rendered[sid].splitlines()
        lines[block.start_line + 1 : block.end_line] = new_inner
        updated.append(sid)

    updated.reverse()
    missing_from_readme = [sid for sid in section_order if sid in rendered and sid not in existing]
    if init and missing_from_readme:
        append_lines: list[str] = [""]
        for sid in missing_from_readme:
            updated.append(sid)
            append_lines.extend(
                [
                    start_marker(sid),
                    *rendered[sid].splitlines(),
                    end_marker(sid),
                    "",
                ]
            )
        lines.extend(append_lines)
    else:
        skipped = missing_from_readme

    result = nl.join(lines)
    if has_trailing_nl:
        result = result.rstrip("\r\n") + nl
    return result, updated, skipped
