"""Heading-aware chunks expressed as exact normalized-source character ranges."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Iterable

from .normalize import normalize_text

CHUNK_POLICY_VERSION = "heading-char-v2"
LIST_ITEM = re.compile(r"^(?:\d+[.、]|[一二三四五六七八九十]+[、.]|[-•])\s*")


@dataclass(frozen=True)
class Section:
    scope_id: str
    heading: str
    content: str
    document_id: str = ""
    source_revision: str = ""
    source_start: int = 0


@dataclass(frozen=True)
class Chunk:
    scope_id: str
    heading: str
    content: str
    ordinal: int
    start: int
    end: int
    document_id: str = ""
    source_revision: str = ""
    policy_version: str = CHUNK_POLICY_VERSION


def _blocks(text: str) -> list[tuple[int, int, bool]]:
    blocks: list[tuple[int, int, bool]] = []
    cursor = 0
    for line in text.split("\n"):
        end = cursor + len(line)
        if line:
            is_list = bool(LIST_ITEM.match(line))
            if is_list and blocks and blocks[-1][2] and blocks[-1][1] + 1 == cursor:
                blocks[-1] = (blocks[-1][0], end, True)
            else:
                blocks.append((cursor, end, is_list))
        cursor = end + 1
    return blocks


def _windows(text: str, start: int, end: int, maximum: int, overlap: int):
    while start < end:
        cut = min(start + maximum, end)
        if cut < end:
            minimum = start + max(1, maximum // 2)
            boundary = max(text.rfind(mark, minimum, cut) for mark in "。！？；\n")
            if boundary >= minimum:
                cut = boundary + 1
        yield start, cut
        if cut == end:
            break
        start = max(start + 1, cut - overlap)


def _list_windows(text: str, start: int, end: int, maximum: int):
    current = start
    item_start = start
    for line in text[start:end].split("\n"):
        item_end = item_start + len(line)
        if item_start > current and item_end - current > maximum:
            yield current, item_start - 1
            current = item_start
        if item_end - current > maximum:
            yield current, item_end
            current = item_end + 1
        item_start = item_end + 1
    if current < end:
        yield current, end


def chunk_sections(
    values: Iterable[Section | tuple[str, str]],
    *,
    target_min: int = 250,
    target_max: int = 600,
    overlap: int = 60,
    expected_scope: str | None = None,
) -> tuple[Chunk, ...]:
    if target_min <= 0 or target_max < target_min:
        raise ValueError("Invalid chunk size bounds")
    if overlap < 0 or overlap >= target_max:
        raise ValueError("Overlap must be smaller than target_max")
    sections = tuple(
        raw if isinstance(raw, Section) else Section("", *raw) for raw in values
    )
    if len({section.scope_id for section in sections}) > 1:
        raise ValueError("Input batch contains mixed scopes")
    output: list[Chunk] = []
    for section in sections:
        if expected_scope is not None and section.scope_id != expected_scope:
            raise ValueError("Section scope does not match expected scope")
        if section.source_start < 0:
            raise ValueError("Invalid source start")
        text = normalize_text(section.content)
        intervals: list[tuple[int, int]] = []
        current: tuple[int, int] | None = None
        overlap_floor = 0
        for start, end, is_list in _blocks(text):
            if is_list:
                overlap_floor = end + 1
            if end - start > target_max:
                if current:
                    intervals.append(current)
                    current = None
                splitter = (
                    _list_windows(text, start, end, target_max)
                    if is_list
                    else _windows(text, start, end, target_max, overlap)
                )
                intervals.extend(splitter)
            elif current and end - current[0] > target_max:
                intervals.append(current)
                prefix = (
                    max(current[0], current[1] - overlap, overlap_floor)
                    if overlap and not is_list
                    else start
                )
                if prefix >= current[1]:
                    prefix = start
                pieces = list(_windows(text, prefix, end, target_max, overlap))
                intervals.extend(pieces[:-1])
                current = pieces[-1]
            else:
                current = (current[0], end) if current else (start, end)
        if current:
            intervals.append(current)
        revision = (
            section.source_revision or hashlib.sha256(text.encode("utf-8")).hexdigest()
        )
        for start, end in intervals:
            output.append(
                Chunk(
                    section.scope_id,
                    normalize_text(section.heading),
                    text[start:end],
                    len(output),
                    section.source_start + start,
                    section.source_start + end,
                    section.document_id,
                    revision,
                )
            )
    return tuple(output)
