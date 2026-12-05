"""Deterministic visible-body normalization for local source snapshots."""
from __future__ import annotations

from html.parser import HTMLParser
import re
from .models import Source
from .normalize import normalize_text


class _BodyParser(HTMLParser):
    """Extract visible blocks while dropping non-content subtrees."""

    EXCLUDED = {
        "script",
        "style",
        "nav",
        "header",
        "footer",
        "aside",
        "template",
        "noscript",
        "svg",
        "head",
        "select",
    }
    BLOCKS = {
        "p",
        "div",
        "section",
        "article",
        "main",
        "li",
        "ul",
        "ol",
        "table",
        "tr",
        "blockquote",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    }
    VOID = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.lines: list[tuple[str, bool]] = []
        self.buffer: list[str] = []
        self.in_heading = False
        self.lists: list[tuple[str, int | None, int]] = []
        self.item_prefix = ""

    def flush(self):
        value = normalize_text("".join(self.buffer))
        if value:
            self.lines.append((value, self.in_heading))
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        excluded = (
            tag in self.EXCLUDED
            or "hidden" in attributes
            or attributes.get("aria-hidden") == "true"
            or attributes.get("role") in {"navigation", "banner", "contentinfo"}
            or any(
                term
                in (attributes.get("class", "") + " " + attributes.get("id", ""))
                .lower()
                .split()
                for term in (
                    "nav",
                    "navigation",
                    "navbar",
                    "breadcrumb",
                    "menu",
                    "footer",
                    "foot",
                    "copyright",
                    "header",
                    "sidebar",
                )
            )
        )
        blocked = excluded or bool(self.stack and self.stack[-1][1])
        inside_item = any(name == "li" and not hidden for name, hidden in self.stack)
        if not blocked and (tag in self.BLOCKS or tag in {"br", "hr"}):
            if inside_item and tag != "li":
                if self.buffer:
                    self.buffer.append(" ")
            else:
                self.flush()
        if not blocked and tag in {"ol", "ul"}:
            initial = attributes.get("start", "1")
            counter = int(initial) if initial and initial.lstrip("-").isdigit() else 1
            if tag == "ul" or ("reversed" in attributes and "start" not in attributes):
                counter = None
            self.lists.append((tag, counter, -1 if "reversed" in attributes else 1))
        if not blocked and tag == "li":
            if self.lists:
                kind, counter, step = self.lists[-1]
                explicit = attributes.get("value")
                if kind == "ol" and explicit and explicit.lstrip("-").isdigit():
                    counter = int(explicit)
                self.item_prefix = f"{counter}. " if counter is not None else "- "
                self.lists[-1] = (
                    kind,
                    counter + step if counter is not None else None,
                    step,
                )
            else:
                self.item_prefix = "- "
        if tag not in self.VOID:
            self.stack.append((tag, blocked))
        if not blocked and tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.in_heading = True

    def handle_endtag(self, tag):
        blocked = bool(self.stack and self.stack[-1][1])
        inside_item = any(name == "li" and not hidden for name, hidden in self.stack)
        if not blocked and tag in self.BLOCKS:
            if inside_item and tag != "li":
                self.buffer.append(" ")
            else:
                self.flush()
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.in_heading = False
        if not blocked and tag in {"ol", "ul"} and self.lists:
            self.lists.pop()
        if not blocked and tag == "li":
            self.item_prefix = ""
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if not self.stack or not self.stack[-1][1]:
            if any(name == "li" and not hidden for name, hidden in self.stack):
                # HTML layout whitespace does not create a new semantic list item.
                data = re.sub(r"\s+", " ", data)
            if self.item_prefix and data.strip():
                self.buffer.append(self.item_prefix)
                self.item_prefix = ""
            self.buffer.append(data)


def normalize_source_snapshot(
    snapshot: bytes, source: Source
) -> tuple[str, tuple[tuple[int, str], ...]]:
    # Explicit UTF-8 local snapshots: decoding errors never produce replacement facts.
    value = snapshot.decode("utf-8-sig")
    if "html" not in source.content_type.lower():
        return normalize_text(value), ()
    parser = _BodyParser()
    parser.feed(value)
    parser.close()
    parser.flush()
    text = normalize_text("\n".join(line for line, _ in parser.lines))
    headings: list[tuple[int, str]] = []
    cursor = 0
    for line, is_heading in parser.lines:
        position = text.find(line, cursor)
        if position < 0:
            raise ValueError("HTML normalization lost source block")
        if is_heading:
            headings.append((position, line))
        cursor = position + len(line)
    return text, tuple(headings)
