"""
Desktop GPU specifications from Wikipedia's series articles into the `gpu_specs` table.

    python scripts/specs/gpu_specs.py            # dry run: coverage report, nothing written
    python scripts/specs/gpu_specs.py --apply    # write gpu_specs

Only article pages are read (see wiki_tables.py). A value is stored only where its cell
parses cleanly; anything else stays NULL and shows up in the report, never guessed.
A GPU of ours that no article row matches unambiguously is listed rather than filled in.

Wikipedia's text is CC BY-SA 4.0; the site credits it where these specs are shown.
"""
import argparse
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wiki_tables as w  # noqa: E402

DB = os.path.join(w.ROOT, "data", "hardware_db.sqlite")
OUT = os.path.join(w.ROOT, "harvest", "specs")

# (page title, table indexes that hold desktop parts, layout)
PAGES = [
    ("GeForce_RTX_50_series", [4], "cols", "NVIDIA"),
    ("GeForce_40_series", [1], "rows", "NVIDIA"),
    ("GeForce_30_series", [1], "rows", "NVIDIA"),
    ("GeForce_20_series", [1], "rows", "NVIDIA"),
    ("GeForce_16_series", [1], "rows", "NVIDIA"),
    ("GeForce_10_series", [1], "rows", "NVIDIA"),
    ("Radeon_RX_9000_series", [1], "cols", "AMD"),
    ("Radeon_RX_7000_series", [2], "rows", "AMD"),
    ("Radeon_RX_6000_series", [1], "rows", "AMD"),
    ("Radeon_RX_5000_series", [1], "rows", "AMD"),
    ("Intel_Arc", [1, 4], "rows", "Intel"),
    ("GeForce_900_series", [1], "rows", "NVIDIA"),
    ("GeForce_700_series", [2], "rows", "NVIDIA"),
    ("Radeon_RX_400_series", [1], "rows", "AMD"),
    ("Radeon_RX_500_series", [1], "rows", "AMD"),
    ("Radeon_RX_Vega_series", [1], "rows", "AMD"),
]

FIELDS = ["memory_type", "memory_gb", "bus_width_bit", "bandwidth_gbs", "l2_cache_mb",
          "l3_cache_mb", "shaders", "rt_cores", "boost_clock_mhz", "tdp_w", "release_date",
          "launch_msrp_usd", "pcie", "power_connector"]


# ---------------------------------------------------------------- cell parsing

def num(text):
    """First plain number in a cell: '1,999' -> 1999.0, '02,560' -> 2560.0 (a hidden sort
    key leaves a leading zero), '1830(2460)' -> 1830.0. None when there is none."""
    m = re.search(r"\d[\d,]*\.?\d*", text or "")
    if not m:
        return None
    s = m.group(0).replace(",", "")
    if re.fullmatch(r"0\d+", s):
        s = s.lstrip("0")
    try:
        return float(s)
    except ValueError:
        return None


def nums(text):
    return [float(x.replace(",", "").lstrip("0") or 0) if re.fullmatch(r"0\d+", x.replace(",", ""))
            else float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*\.?\d*", text or "")]


def plus_sum(text):
    """'3.5 + 0.5' -> 4.0, '196.3 + 28.0' -> 224.0 (the article's pieces carry a decimal; the sum
    is rounded to the whole number the card is sold with); None when the cell is not a sum."""
    if not re.fullmatch(r"\s*\d+(?:\.\d+)?(?:\s*\+\s*\d+(?:\.\d+)?)+\s*", text or ""):
        return None
    return float(round(sum(float(x) for x in re.findall(r"\d+(?:\.\d+)?", text))))


def mem_type(text):
    m = re.search(r"GDDR\d[X]?|HBM\d?|DDR\d", text or "", re.I)
    return m.group(0).upper() if m else None


def date_of(text):
    """ISO date from '29 Jun 2023', 'Jun 29, 2023' or 'Jun 2025' (month only: day 01 is not
    claimed, the value is 'YYYY-MM')."""
    months = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
    t = text or ""
    m = re.search(r"(\d{1,2})\s+([A-Z][a-z]{2})[a-z]*\s+(\d{4})", t)
    if m and m.group(2) in months:
        return f"{m.group(3)}-{months[m.group(2)]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"([A-Z][a-z]{2})[a-z]*\s+(\d{1,2}),\s*(\d{4})", t)
    if m and m.group(1) in months:
        return f"{m.group(3)}-{months[m.group(1)]:02d}-{int(m.group(2)):02d}"
    m = re.search(r"([A-Z][a-z]{2})[a-z]*\s+(\d{4})", t)
    if m and m.group(1) in months:
        return f"{m.group(2)}-{months[m.group(1)]:02d}"
    m = re.fullmatch(r"\s*(\d{4})\s*", t)
    return m.group(1) if m else None


def variants(text, key_unit="GB"):
    """'379 (8 GB) 429 (16 GB)' -> {8: 379, 16: 429}; a cell without sizes gives {None: value}."""
    pairs = re.findall(r"\$?(\d[\d,.]*)\s*(?:W|USD)?\s*\((\d+)\s*GB\)", text or "")
    if pairs:
        return {int(g): float(v.replace(",", "")) for v, g in pairs}
    v = num(text)
    return {None: v} if v is not None else {}


# ---------------------------------------------------------------- row layout

def rows_layout(grid, flags, vendor):
    names, n = w.header_names(grid, flags)
    out = []

    def col(*pats):
        for p in pats:
            for i, name in enumerate(names):
                if re.search(p, name, re.I):
                    return i
        return None

    c = {
        "model": 0,
        "launch": col(r"^launch( date)?$", r"release date"),
        "msrp": col(r"msrp.*(usd|standard)", r"launch price", r"release price", r"^msrp", r"release date & price"),
        "mem_size": col(r"memory \| size", r"^size"),
        "mem_type": col(r"memory \| type", r"bus type"),
        "bus": col(r"bus width", r"bus type & width"),
        "bw": col(r"memory \| band-?\s*width", r"^band-?\s*width", r"band-?\s*width"),
        "l2": col(r"^l2 cache"),
        "l3": col(r"infinity cache \| size", r"^infinity cache$"),
        "core": col(r"core config", r"core \| config"),
        "sm": col(r"sm count"),
        "clock": col(r"core clock", r"clock speeds \| core", r"^core \| clock", r"clock rate"),
        "boost": col(r"boost core clock"),
        "tdp": col(r"^tdp", r"^tbp"),
        "pcie": col(r"bus interface", r"^interface"),
    }
    arc = bool(names) and names[0] == names[1] if len(names) > 1 else False
    for r in grid[n:]:
        if len(r) < len(names) or not r[0]:
            continue
        model = r[0] if not arc else f"Arc {r[1]}"
        cell = lambda k: r[c[k]] if c[k] is not None and c[k] < len(r) else ""   # noqa: E731
        rec = {"model": model, "vendor": vendor}
        mt = mem_type(cell("mem_type")) or mem_type(cell("mem_size"))
        rec["memory_type"] = mt
        ms = num(cell("mem_size"))
        # Older tables have no unit column; "Size" may be MB for tiny cards, so only GB-ish
        rec["memory_gb"] = ms if ms and ms <= 128 else None
        rec["memory_options"] = [x for x in nums(cell("mem_size")) if 0 < x <= 128]
        ps = plus_sum(cell("mem_size"))
        if ps:                                    # 3.5 + 0.5 GB is one 4 GB card
            rec["memory_gb"], rec["memory_options"] = ps, [ps]
        bus = re.search(r"(\d+)\s*-?\s*bit", cell("bus"), re.I) or re.search(r"(\d+)\s*-?\s*bit", cell("mem_type"), re.I)
        rec["bus_width_bit"] = float(bus.group(1)) if bus else (num(cell("bus")) if c["bus"] is not None and re.fullmatch(r"\s*\d+\s*", cell("bus")) else None)
        rec["bandwidth_gbs"] = plus_sum(cell("bw")) or num(cell("bw"))
        if plus_sum(cell("bus")):
            rec["bus_width_bit"] = plus_sum(cell("bus"))
        l2 = num(cell("l2"))
        hdr_l2 = names[c["l2"]] if c["l2"] is not None else ""
        rec["l2_cache_mb"] = (l2 / 1024 if re.search(r"KB", hdr_l2) else l2) if l2 is not None else None
        rec["l3_cache_mb"] = num(cell("l3"))
        # "4352 136:48:34:136": shader count, then TMU:ROP:RT cores:Tensor cores (RTX) or
        # TMU:ROP (older). A count that does not divide by the SM count is not trusted.
        core, sm = cell("core"), num(cell("sm"))
        m = re.match(r"\s*(\d[\d,]{2,6})\b", core)
        shaders = float(m.group(1).replace(",", "")) if m else None
        if shaders and sm and shaders % sm:
            shaders = None
        rec["shaders"] = shaders
        rtc = None
        tail = re.sub(r"^\s*[\d,]+\s*", "", core)
        parts = tail.split(":") if tail else []
        if vendor == "NVIDIA" and len(parts) >= 4 and parts[-2].strip().isdigit():
            rtc = float(parts[-2])
        rec["rt_cores"] = rtc
        clocks = nums(cell("boost")) or nums(cell("clock"))
        rec["boost_clock_mhz"] = max(clocks) if clocks else None
        rec["tdp_w"] = num(cell("tdp"))
        rec["release_date"] = date_of(cell("launch"))
        rec["launch_msrp_usd"] = None if "OEM" in cell("msrp") else (
            num(re.sub(r"^.*?\$", "", cell("msrp"))) if "$" in cell("msrp") else
            (num(cell("msrp")) if c["msrp"] is not None and not re.search(r"release date", names[c["msrp"]], re.I) else None))
        by_size = {g: v for g, v in variants(cell("msrp")).items() if g is not None}
        if len(by_size) > 1:
            rec["msrp_by_gb"] = by_size
        pc = re.search(r"PCIe\s*[\d.]+\s*x\d+", cell("pcie"), re.I)
        rec["pcie"] = re.sub(r"\s+", " ", pc.group(0)) if pc else None
        rec["power_connector"] = None
        out.append(rec)
    return out


# ---------------------------------------------------------------- column layout

def cols_layout(grid, vendor):
    """Rows are attributes, columns are models (the RTX 50 and RX 9000 articles)."""
    head = grid[0]
    prefix = "GeForce RTX" if vendor == "NVIDIA" else "Radeon RX"
    models = [(i, f"{prefix} {head[i]}") for i in range(2, len(head))]
    attr = {}
    for r in grid[1:]:
        attr[(r[0].lower(), r[1].lower())] = r

    def get(pat0, pat1=".*"):
        for (a, b), r in attr.items():
            if re.search(pat0, a) and re.search(pat1, b):
                return r
        return None

    out = []
    for i, model in models:
        def cell(pat0, pat1=".*"):
            r = get(pat0, pat1)
            return r[i] if r and i < len(r) else ""
        sizes = [int(x) for x in re.findall(r"(\d+)\s*GB", cell("^memory$", "^size"))] or [None]
        msrp = variants(re.sub(r"[¥￥][\d,]+\s*CNY", "", cell("launch msrp")))
        tdp = variants(cell("^tdp"))
        clock = nums(cell("^core$", r"clock|frequency"))
        bws = [float(x) for x in re.findall(r"\d+", cell("^memory$", "bandwidth").split("(")[0] if False else cell("^memory$", "bandwidth"))]
        for k, size in enumerate(sizes):
            rec = {"model": model if len(sizes) == 1 else f"{model} ({size} GB)", "vendor": vendor}
            rec["memory_type"] = mem_type(cell("^memory$", "^type"))
            rec["memory_gb"] = float(size) if size else None
            bus = re.search(r"(\d+)\s*-?\s*bit", cell("^memory$", "bus"), re.I)
            rec["bus_width_bit"] = float(bus.group(1)) if bus and "/" not in cell("^memory$", "bus") else None
            rec["bandwidth_gbs"] = bws[0] if len(bws) == 1 else None
            l2 = re.search(r"(\d+(?:\.\d+)?)\s*MB", cell("^cache$", "^l2"))
            rec["l2_cache_mb"] = float(l2.group(1)) if l2 else None
            l3 = re.search(r"(\d+(?:\.\d+)?)\s*MB", cell("^cache$", "^l3")) if "/" not in cell("^cache$", "^l3") else None
            rec["l3_cache_mb"] = float(l3.group(1)) if l3 else None
            sh = cell("^core$", r"cuda|stream")
            rec["shaders"] = num(sh) if re.fullmatch(r"\s*[\d,]+\s*", sh) else None
            rt = cell("^core$", r"ray (tracing cores|accelerators)")
            rec["rt_cores"] = num(rt) if re.fullmatch(r"\s*\d+\s*", rt) else None
            rec["boost_clock_mhz"] = max(clock) * 1000 if clock else None
            rec["tdp_w"] = tdp.get(size, tdp.get(None))
            rec["release_date"] = date_of(cell("^release date"))
            rec["launch_msrp_usd"] = msrp.get(size, msrp.get(None)) if "OEM" not in cell("launch msrp") or msrp else None
            host = re.search(r"PCIe\s*[\d.]+\s*x\d+", cell("^interface$", "^host"))
            rec["pcie"] = re.sub(r"\s+", " ", host.group(0)) if host else None
            pw = cell("^interface$", "^power")
            rec["power_connector"] = pw if re.search(r"pin|12V", pw) else None
            out.append(rec)
    return out


# ---------------------------------------------------------------- matching

def type_fallback():
    """key -> memory type from Wikipedia's list of all Nvidia GPUs, for the series articles
    that have no type column (GeForce 40, GeForce 20 Super). Used only to fill a gap, and
    only where every row of that name agrees."""
    seen = {}
    for grid, flags in w.tables(w.fetch("List_of_Nvidia_graphics_processing_units")):
        names, n = w.header_names(grid, flags)
        cols = [i for i, nm in enumerate(names) if re.search(r"bus type|memory type|dram type|\| type$", nm, re.I)]
        if not cols or not names or "model" not in names[0].lower():
            continue
        for r in grid[n:]:
            if not r or len(r) <= cols[0]:
                continue
            t = mem_type(r[cols[0]])
            if t and not re.search(r"laptop|mobile|\bm\b", r[0], re.I):
                seen.setdefault(key_of(r[0]), set()).add(t)
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


_NOISE = re.compile(r"\b(nvidia|geforce|amd|radeon|intel|laptop|titan)\b|\(navi \d+\)|\(.*?\)", re.I)


def key_of(name):
    s = _NOISE.sub(" ", name.lower())
    s = re.sub(r"\b\d+\s*gb\b", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def size_in(name):
    m = re.search(r"\b(\d+)\s*gb\b", name, re.I)
    return int(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    records = []
    for title, idxs, layout, vendor in PAGES:
        ts = w.tables(w.fetch(title))
        for i in idxs:
            grid, flags = ts[i]
            recs = cols_layout(grid, vendor) if layout == "cols" else rows_layout(grid, flags, vendor)
            for r in recs:
                r["page"] = title
            records += recs
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "gpu_wiki.json"), "w", encoding="utf-8") as f:
        json.dump(records, f, indent=1, ensure_ascii=False)

    by_key = {}
    for r in records:
        by_key.setdefault(key_of(r["model"]), []).append(r)

    fallback = type_fallback()
    conn = sqlite3.connect(DB)
    gpus = conn.execute("SELECT id, name, vram FROM gpus WHERE form_factor='desktop' ORDER BY power_score DESC").fetchall()
    matched, missing, ambiguous, revised = [], [], [], []
    for gid, name, vram in gpus:
        cands = by_key.get(key_of(name), [])
        want = size_in(name)
        if want:
            cands = [c for c in cands if c["memory_gb"] == want] or [c for c in cands if c["memory_gb"] is None]
        elif len(cands) > 1 and vram:
            cands = [c for c in cands if c["memory_gb"] == vram] or cands
        if len(cands) > 1:
            # Same name, same memory: a later revision of the card (a new die, a cut-down
            # variant). The original launch is the one the name stands for.
            dated = sorted((c for c in cands if c["release_date"]), key=lambda c: c["release_date"])
            if dated:
                tied = [c for c in dated if c["release_date"] == dated[0]["release_date"]]
                if len(tied) > 1:
                    # Same launch day: rows that differ only in price are the standard card and
                    # the Founders Edition. The launch MSRP is the standard card's.
                    same = [c for c in tied if all(c.get(f) == tied[0].get(f) for f in FIELDS if f != "launch_msrp_usd")]
                    if len(same) == len(tied) and all(c.get("launch_msrp_usd") for c in tied):
                        tied = [min(tied, key=lambda c: c["launch_msrp_usd"])]
                if len(tied) == 1:
                    revised.append((name, len(cands)))
                    cands = tied
        if not cands:
            missing.append(name)
        elif len(cands) > 1:
            ambiguous.append((name, len(cands)))
        else:
            rec = dict(cands[0])
            opts = rec.pop("memory_options", None) or []
            if vram and opts and len(opts) > 1:      # "4 8": the row covers several versions
                rec["memory_gb"] = float(vram) if float(vram) in opts else None
            elif vram and rec.get("memory_gb") and rec["memory_gb"] != vram:
                rec["memory_gb"] = None              # e.g. 3.5 + 0.5 GB: stated differently, not claimed
            by_gb = rec.pop("msrp_by_gb", None)
            if by_gb:                                # "$199 (4 GB) $229 (8 GB)": ours is one of them
                rec["launch_msrp_usd"] = by_gb.get(int(vram)) if vram else None
            if not rec.get("memory_type"):
                rec["memory_type"] = fallback.get(key_of(name))
            matched.append((gid, name, rec))

    print(f"  {len(records)} article rows read; {len(gpus)} desktop GPUs of ours")
    print(f"  matched {len(matched)}, ambiguous {len(ambiguous)}, no article row {len(missing)}")
    fill = {f: sum(1 for _, _, r in matched if r.get(f) is not None) for f in FIELDS}
    print("  fields filled (of %d matched):" % len(matched))
    for f, n in fill.items():
        print(f"    {f:18s} {n:4d}")
    if revised:
        print("  several article rows, the earliest launch taken:", revised)
    if ambiguous:
        print("  ambiguous:", ambiguous)
    if missing:
        print("  no article row:", ", ".join(missing))
    if not args.apply:
        print("  (dry run: pass --apply to write)")
        return

    conn.execute("""CREATE TABLE IF NOT EXISTS gpu_specs (
        gpu_id INTEGER PRIMARY KEY REFERENCES gpus(id),
        memory_type TEXT, memory_gb REAL, bus_width_bit REAL, bandwidth_gbs REAL,
        l2_cache_mb REAL, l3_cache_mb REAL, shaders REAL, rt_cores REAL, boost_clock_mhz REAL,
        tdp_w REAL, release_date TEXT, launch_msrp_usd REAL, pcie TEXT, power_connector TEXT,
        source TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0)""")
    for gid, name, r in matched:
        conn.execute(
            "INSERT OR REPLACE INTO gpu_specs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            (gid, *[r.get(f) for f in FIELDS], f"wikipedia:{r['page']}"))
    conn.commit()
    print(f"  wrote {len(matched)} rows to gpu_specs")


if __name__ == "__main__":
    main()
