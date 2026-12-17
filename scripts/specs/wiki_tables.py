"""
Read the tables of a saved Wikipedia article with the standard library only.

Wikipedia's spec tables use rowspan/colspan heavily (a header over three clocks, a launch
date shared by two models). `tables()` expands them so every row has one cell per column,
and `header_names()` joins a multi-row header into one name per column ("Clock speeds | Core clock (MHz)").

Footnote markers (<sup>) are dropped. Nothing here fetches anything: `fetch()` saves an
article once under harvest/specs_cache (gitignored) at no more than one request a second,
reading only /wiki/ article pages, which robots.txt allows, never the API.
"""
import os
import re
import time
import urllib.request
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE = os.path.join(ROOT, "harvest", "specs_cache")
UA = ("perfhub-research/1.0 (hardware specs for a hobby project; polite, one request a "
      "second; github.com/SuleymanKilincc/perfhub-ai)")


def fetch(title):
    """Save https://en.wikipedia.org/wiki/<title> once; return the path."""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, re.sub(r"[^A-Za-z0-9_.-]", "_", title) + ".html")
    if not os.path.exists(path):
        req = urllib.request.Request("https://en.wikipedia.org/wiki/" + title, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        with open(path, "wb") as f:
            f.write(data)
        time.sleep(1.2)
    return path


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []      # each: list of rows; row: list of (text, rowspan, colspan, is_header)
        self._table = None
        self._row = None
        self._cell = None
        self._attrs = None
        self._skip = 0
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._depth += 1
            if self._depth == 1:
                self._table = []
                self.tables.append(self._table)
        elif self._depth == 1 and tag == "tr":
            self._row = []
            self._table.append(self._row)
        elif self._depth == 1 and tag in ("td", "th") and self._row is not None:
            self._cell = []
            self._attrs = (int(re.sub(r"\D", "", a.get("rowspan", "1")) or 1),
                           int(re.sub(r"\D", "", a.get("colspan", "1")) or 1), tag == "th")
        elif tag in ("sup", "style", "script") and self._cell is not None:
            self._skip += 1
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag == "table":
            self._depth -= 1
        elif self._depth == 1 and tag in ("td", "th") and self._cell is not None:
            text = " ".join("".join(self._cell).split())
            self._row.append((text,) + self._attrs)
            self._cell = None
        elif tag in ("sup", "style", "script") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if self._cell is not None and not self._skip:
            self._cell.append(data)


def tables(path):
    """Every top-level table of the page as a list of rows of plain strings, spans expanded.
    Each row is (cells, header_flags)."""
    p = _Parser()
    with open(path, encoding="utf-8") as f:
        p.feed(f.read())
    out = []
    for raw in p.tables:
        grid, flags, pending = [], [], {}
        for r in raw:
            row, fl, col = [], [], 0
            cells = iter(r)
            while True:
                while col in pending:
                    text, left, h = pending[col]
                    row.append(text)
                    fl.append(h)
                    if left <= 1:
                        del pending[col]
                    else:
                        pending[col] = (text, left - 1, h)
                    col += 1
                try:
                    text, rs, cs, h = next(cells)
                except StopIteration:
                    break
                for _ in range(cs):
                    row.append(text)
                    fl.append(h)
                    if rs > 1:
                        pending[col] = (text, rs - 1, h)
                    col += 1
            while col in pending:           # trailing spanned cells
                text, left, h = pending[col]
                row.append(text)
                fl.append(h)
                if left <= 1:
                    del pending[col]
                else:
                    pending[col] = (text, left - 1, h)
                col += 1
            grid.append(row)
            flags.append(fl)
        out.append((grid, flags))
    return out


def header_names(grid, flags):
    """Join the leading all-header rows of a table into one name per column; return
    (names, index of the first data row)."""
    n = 0
    while n < len(grid) and grid[n] and all(flags[n]):
        n += 1
    if n == 0:
        return [], 0
    width = max(len(r) for r in grid[:n])
    names = []
    for c in range(width):
        parts = []
        for r in range(n):
            if c < len(grid[r]) and grid[r][c] and grid[r][c] not in parts:
                parts.append(grid[r][c])
        names.append(" | ".join(parts))
    return names, n
