"""Line rules shared by the dispute helpers. Internal: not part of the public API."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# Datamoll keeps this many characters of a submitted line (`submitted_preview`).
PREVIEW_LIMIT = 140

# In a str pattern `\s` is exactly `str.isspace()`, the whitespace Datamoll's
# `str.split()` sees (U+001C..U+001F and U+0085 included). One pass, like the
# other SDKs: "a - -b" keeps both single dashes.
_KEY_NOISE = re.compile(r"\s+|[:|;,]+|-{2,}")


@dataclass(frozen=True)
class LineIndex:
    """Previews and keys of one order's lines, for lines_for_preview()."""

    by_preview: dict[str, list[str]]
    by_key: dict[str, list[str]]


@dataclass(frozen=True)
class LineMatch:
    """status: matched, not_in_order, ambiguous or duplicate_line."""

    line: str
    status: str
    matched: str | None


def key(line: str) -> str:
    """Comparison key that survives the usual storefront reformatting.

    Spaces, line breaks and the separator between fields (`:`, `|`, `;`, `,`,
    tab or a run of dashes such as `----`) are dropped. Letter case is kept:
    passwords are case sensitive, and so is a single `-`.
    """
    return _KEY_NOISE.sub("", line)


def preview(line: str) -> str:
    """The `submitted_preview` Datamoll stores for a line.

    Surrounding and repeated whitespace collapsed, cut to 140 characters with
    "...", exactly as Datamoll computes it.
    """
    text = " ".join(line.split())
    if len(text) <= PREVIEW_LIMIT:
        return text
    return text[: PREVIEW_LIMIT - 1] + "..."


def dispute_id(ticket_id: str, lines: Iterable[str]) -> str:
    """Deterministic dispute id for one set of lines of one partner ticket.

    A repeated forward replays the same dispute and a different set gets its
    own. `sorted()` on str is code point order, which equals the UTF-8 byte
    order the other SDKs sort by.
    """
    digest = hashlib.sha256("\n".join(sorted(lines)).encode("utf-8")).hexdigest()
    return f"{ticket_id}:{digest[:16]}"


def request_cost(line: str) -> int:
    """What one line adds to a dispute request, the measure all SDKs split by.

    The length of its JSON string with every non-ASCII and control character
    escaped (`json.dumps`), plus one for the separator. That is never less
    than what the SDK sends, whichever JSON form httpx writes.
    """
    return len(json.dumps(line)) + 1


def index(order_lines: Iterable[str]) -> LineIndex:
    line_index = LineIndex(by_preview={}, by_key={})
    for line in order_lines:
        line_index.by_preview.setdefault(preview(line), []).append(line)
        line_index.by_key.setdefault(key(line), []).append(line)
    return line_index


def lines_for_preview(stored_preview: str, line_index: LineIndex) -> list[str]:
    """The order lines a stored `submitted_preview` can stand for.

    The lines with exactly this preview, otherwise those equal to it after
    key() or, for a preview cut with "...", starting with it.
    """
    if stored_preview in line_index.by_preview:
        return list(line_index.by_preview[stored_preview])
    if not stored_preview.endswith("..."):
        preview_key = key(stored_preview)
        return list(line_index.by_key.get(preview_key, [])) if preview_key else []

    prefix = key(stored_preview[:-3])
    if not prefix:
        return []
    lines: list[str] = []
    for line_key, key_lines in line_index.by_key.items():
        if line_key.startswith(prefix):
            lines.extend(key_lines)
    return lines


def preview_matches(stored_preview: str, line: str) -> bool:
    """Whether a stored preview can be this line.

    Same text, same key, or a key starting with the key of a preview cut
    with "...".
    """
    if stored_preview == preview(line):
        return True
    if not stored_preview.endswith("..."):
        preview_key = key(stored_preview)
        return preview_key != "" and preview_key == key(line)
    prefix = key(stored_preview[:-3])
    return prefix != "" and key(line).startswith(prefix)


def match(lines: Sequence[str], order_lines: Sequence[str]) -> list[LineMatch]:
    """Matches submitted lines to the exact lines of one Datamoll order."""
    exact = set(order_lines)
    by_key: dict[str, dict[str, None]] = {}
    for order_line in order_lines:
        by_key.setdefault(key(order_line), {})[order_line] = None

    used: set[str] = set()
    report: list[LineMatch] = []
    for line in lines:
        matched: str | None = None
        status = "not_in_order"
        if line in exact:
            matched = line
        else:
            candidates = list(by_key.get(key(line), {}))
            if len(candidates) == 1:
                matched = candidates[0]
            elif len(candidates) > 1:
                status = "ambiguous"

        if matched is not None:
            if matched in used:
                status = "duplicate_line"
                matched = None
            else:
                used.add(matched)
                status = "matched"

        report.append(LineMatch(line=line, status=status, matched=matched))

    return report
