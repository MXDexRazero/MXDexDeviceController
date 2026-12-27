"""控制台表格排版（兼容中文等宽显示）。"""
from __future__ import annotations

import unicodedata
from typing import Iterable, List, Sequence


def display_width(text: str) -> int:
    width = 0
    for ch in str(text):
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F", "A") else 1
    return width


def pad(text: str, width: int) -> str:
    s = str(text)
    return s + " " * max(0, width - display_width(s))


def row(cells: Sequence[str], widths: Sequence[int], gap: str = "  ") -> str:
    return gap.join(pad(cell, w) for cell, w in zip(cells, widths))


def divider(widths: Sequence[int], char: str = "-", gap: str = "  ") -> str:
    return gap.join(char * w for w in widths)


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], gap: str = "  ") -> List[str]:
    widths = [display_width(h) for h in headers]
    data = [list(r) for r in rows]
    for r in data:
        for i, cell in enumerate(r):
            if i < len(widths):
                widths[i] = max(widths[i], display_width(cell))
    out = [row(headers, widths, gap), divider(widths, gap=gap)]
    for r in data:
        out.append(row(r, widths, gap))
    out.append(divider(widths, gap=gap))
    return out
