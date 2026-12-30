"""Readable differences between two texts."""

import difflib
from typing import Any

CONTEXT = 3


def diff_rows(before: str, after: str) -> list[dict[str, Any]]:
    """Rows of {kind: same|add|del|skip, old, new, text}; long unchanged parts become one skip row."""
    a, b = before.split("\n"), after.split("\n")
    # Only the middle that really differs goes through difflib: large files stay fast on the Pi.
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    lead, trail = max(0, head - CONTEXT), max(0, tail - CONTEXT)
    a_part, b_part = a[lead:len(a) - trail], b[lead:len(b) - trail]
    rows: list[dict[str, Any]] = []
    shown = 0
    for group in difflib.SequenceMatcher(None, a_part, b_part, autojunk=False).get_grouped_opcodes(CONTEXT):
        start = group[0][1] + lead
        if start > shown:
            rows.append({"kind": "skip", "old": 0, "new": 0, "text": f"ข้าม {start - shown} บรรทัดที่เหมือนเดิม"})
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                rows += [_row("same", lead + i + 1, lead + j1 + i - i1 + 1, a_part[i]) for i in range(i1, i2)]
                continue
            rows += [_row("del", lead + i + 1, 0, a_part[i]) for i in range(i1, i2)]
            rows += [_row("add", 0, lead + j + 1, b_part[j]) for j in range(j1, j2)]
        shown = group[-1][2] + lead
    if rows and len(a) > shown:
        rows.append({"kind": "skip", "old": 0, "new": 0, "text": f"ข้าม {len(a) - shown} บรรทัดที่เหมือนเดิม"})
    return rows


def _row(kind: str, old: int, new: int, text: str) -> dict[str, Any]:
    return {"kind": kind, "old": old, "new": new, "text": text}


def file_diff(path: str, before: str | None, after: str | None) -> dict[str, Any]:
    rows = diff_rows(before or "", after or "")
    return {
        "path": path,
        "status": "new" if before is None else "removed" if after is None else "changed",
        "added": sum(r["kind"] == "add" for r in rows),
        "removed": sum(r["kind"] == "del" for r in rows),
        "rows": rows,
    }
