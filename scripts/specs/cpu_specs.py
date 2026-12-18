"""
Desktop CPU specifications from Wikipedia's processor lists into the `cpu_specs` table.

    python scripts/specs/cpu_specs.py            # dry run: coverage report, nothing written
    python scripts/specs/cpu_specs.py --apply    # write cpu_specs

Same rules as gpu_specs.py: article pages only, a value is stored only where its cell parses
cleanly, whatever is missing is listed. Columns are found by their header text, because the
Intel articles lay their tables out differently from one generation to the next.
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
from gpu_specs import date_of, num, nums  # noqa: E402

DB = os.path.join(w.ROOT, "data", "hardware_db.sqlite")
OUT = os.path.join(w.ROOT, "harvest", "specs")

PAGES = ["List_of_AMD_Ryzen_processors", "Arrow_Lake_(microprocessor)", "Raptor_Lake", "Alder_Lake",
         "Rocket_Lake", "Comet_Lake", "Coffee_Lake", "Kaby_Lake", "Skylake_(microarchitecture)",
         "Broadwell_(microarchitecture)"]

# Intel's per-brand lists carry launch dates the generation articles leave out. They only fill an
# empty release_date, and only where every row of that model agrees.
DATE_PAGES = ["List_of_Intel_Core_i3_processors", "List_of_Intel_Core_i5_processors",
              "List_of_Intel_Core_i7_processors", "List_of_Intel_Core_i9_processors",
              "List_of_Intel_Pentium_processors"]

FIELDS = ["p_cores", "e_cores", "l2_cache_mb", "l3_cache_mb", "tdp_w", "max_turbo_w",
          "release_date", "launch_msrp_usd", "igpu", "vcache"]


# Socket and memory type do not appear in the tables above. For desktop parts they follow from the
# microarchitecture, so they are set by this rule, not read from a page: the row's source says so and
# `verified` stays 0 until a person has checked it. Threadripper is the one desktop family that
# breaks the rule for its architecture and has its own line. The rule is the whole list: an
# architecture that is not here gets no socket rather than a guess.
ARCH_RULE = {
    "Zen": ("AM4", "DDR4"), "Zen+": ("AM4", "DDR4"), "Zen 2": ("AM4", "DDR4"), "Zen 3": ("AM4", "DDR4"),
    "Zen 4": ("AM5", "DDR5"), "Zen 5": ("AM5", "DDR5"),
    "Skylake": ("LGA 1151", "DDR4 or DDR3L"), "Kaby Lake": ("LGA 1151", "DDR4 or DDR3L"),
    "Coffee Lake": ("LGA 1151 (300 series)", "DDR4"), "Coffee Lake Refresh": ("LGA 1151 (300 series)", "DDR4"),
    "Broadwell": ("LGA 1150", "DDR3L"),
    "Comet Lake": ("LGA 1200", "DDR4"), "Rocket Lake": ("LGA 1200", "DDR4"),
    "Alder Lake": ("LGA 1700", "DDR4 or DDR5"), "Raptor Lake": ("LGA 1700", "DDR4 or DDR5"),
    "Raptor Lake Refresh": ("LGA 1700", "DDR4 or DDR5"), "Arrow Lake": ("LGA 1851", "DDR5"),
}


def socket_rule(name, arch):
    if "Threadripper" in name:
        return ("sTR5", "DDR5")
    return ARCH_RULE.get(arch)


def key_of(text):
    s = text.lower()
    s = re.sub(r"\b(intel|amd|core)\b", " ", s) if not re.search(r"core ultra|core \d\b", s) else \
        re.sub(r"\b(intel|amd)\b|\bcore(?= ultra| \d\b)", " ", s)
    return re.sub(r"[^a-z0-9]", "", s)


def candidates(r):
    """Keys a table row could be known by: model alone, brand + model, brand alone."""
    out = []
    if len(r) > 1 and r[1] and r[1] != r[0]:
        out.append(key_of(r[1]))
        out.append(key_of(r[0] + " " + r[1]))
    out.append(key_of(r[0]))
    return [k for k in out if k]


def row_record(names, r):
    def cols(*pats, exclude=None):
        hit = []
        for i, nm in enumerate(names):
            if exclude and re.search(exclude, nm, re.I):
                continue
            if any(re.search(p, nm, re.I) for p in pats):
                hit.append(i)
        return hit

    def first(*pats, **kw):
        c = cols(*pats, **kw)
        return r[c[0]] if c and c[0] < len(r) else ""

    rec = {}
    pc, ec = cols(r"cores.*\| p$", r"cores.*p-core"), cols(r"cores.*\| e$", r"cores.*e-core")
    if pc and ec:
        rec["p_cores"], rec["e_cores"] = num(r[pc[0]]), num(r[ec[0]])
    else:
        cc = cols(r"^cores")
        txt = r[cc[0]] if cc and cc[0] < len(r) else ""
        m = re.search(r"(\d+)\s*P.*?(\d+)\s*E", txt)
        rec["p_cores"], rec["e_cores"] = (float(m.group(1)), float(m.group(2))) if m else (num(txt), 0.0 if num(txt) else None)
    l2 = first(r"\bl2\b")
    rec["l2_cache_mb"] = (num(l2) / 1024 if re.search(r"KB|KiB", l2) else num(l2)) if l2 else None
    l3 = first(r"l3 cache", r"smart cache", r"cache \| l3", r"^l3\b", exclude=r"gpu|graphics")
    rec["l3_cache_mb"] = (num(l3) / 1024 if re.search(r"KB|KiB", l3) else num(l3)) if l3 else None
    tdp_cols = cols(r"tdp.*(base|pl1)", r"^power \| base", r"^tdp$", r"^tdp \|? ?(?!down|up|turbo|cTDP)", r"^tdp \([wW]")
    rec["tdp_w"] = num(r[tdp_cols[0]]) if tdp_cols and tdp_cols[0] < len(r) else None
    pl2 = cols(r"tdp.*turbo", r"^power \| turbo", r"pl2", r"max turbo power", r"turbo power")
    rec["max_turbo_w"] = num(r[pl2[0]]) if pl2 and pl2[0] < len(r) else None
    rec["release_date"] = date_of(first(r"release date", r"^launch", r"^released"))
    price = first(r"msrp", r"price", r"launch price")
    rec["launch_msrp_usd"] = num(re.sub(r"^.*?\$", "", price)) if "$" in price else None
    g = first(r"^gpu \| model", r"^graphics", r"igpu", exclude=r"clock|freq|eus")
    rec["igpu"] = g if g and not re.match(r"[—–-]|n/?a|none", g, re.I) and len(g) < 40 else None
    if rec["igpu"] is None:
        xe = cols(r"x cores")
        n_xe = num(r[xe[0]]) if xe and xe[0] < len(r) else None
        if n_xe:                       # the table gives the core count; the brand name is not asserted
            rec["igpu"] = f"{n_xe:g} Xe-cores"
    if rec.get("p_cores") is not None and rec.get("e_cores") is None:
        rec["e_cores"] = 0.0          # a table without an E-core column lists no E-cores
    return rec


def scan(page):
    out = []
    for grid, flags in w.tables(w.fetch(page)):
        names, n = w.header_names(grid, flags)
        j = " ".join(names).lower()
        if not (len(grid) - n >= 2 and "cores" in j and ("tdp" in j or "cache" in j)):
            continue
        for r in grid[n:]:
            if not r or not r[0] or len(r) < 3:
                continue
            rec = row_record(names, r)
            rec["keys"] = candidates(r)
            rec["row"] = " ".join(r[:2])[:50]
            rec["page"] = page
            out.append(rec)
    return out


def richness(rec):
    return sum(1 for f in FIELDS if rec.get(f) is not None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    records = []
    for p in PAGES:
        records += scan(p)
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "cpu_wiki.json"), "w", encoding="utf-8") as f:
        json.dump(records, f, indent=1, ensure_ascii=False)

    dates = {}
    for p in DATE_PAGES:
        try:
            for rec in scan(p):
                if rec.get("release_date"):
                    for k in rec["keys"]:
                        dates.setdefault(k, set()).add(rec["release_date"])
        except Exception as e:                  # a page that moved is a gap, not a failure
            print(f"  (skipped {p}: {e})")

    by_key = {}
    for rec in records:
        for k in rec["keys"]:
            by_key.setdefault(k, []).append(rec)

    conn = sqlite3.connect(DB)
    cpus = conn.execute("SELECT id, name FROM cpus WHERE form_factor='desktop' ORDER BY power_score DESC").fetchall()
    matched, missing = [], []
    for cid, name in cpus:
        cands = by_key.get(key_of(name), [])
        if not cands:
            missing.append(name)
            continue
        best = dict(max(cands, key=richness))
        # a field the richest row lacks may be in another row of the same model
        for f in FIELDS:
            if best.get(f) is None:
                vals = {c.get(f) for c in cands if c.get(f) is not None}
                if len(vals) == 1:
                    best[f] = vals.pop()
        if best.get("release_date") is None:
            d = dates.get(key_of(name), set())
            if len(d) == 1:
                best["release_date"] = next(iter(d))
                best["page"] += " + date from the Intel list"
        best["vcache"] = 1 if re.search(r"X3D", name) else 0
        matched.append((cid, name, best))

    print(f"  {len(records)} table rows read; {len(cpus)} desktop CPUs of ours")
    print(f"  matched {len(matched)}, no article row {len(missing)}")
    print(f"  fields filled (of {len(matched)} matched):")
    for f in FIELDS:
        print(f"    {f:16s} {sum(1 for _, _, r in matched if r.get(f) is not None):4d}")
    if missing:
        print("  no article row:", ", ".join(m.replace("AMD Ryzen ", "R ").replace("Intel Core ", "") for m in missing))
    if not args.apply:
        print("  (dry run: pass --apply to write)")
        return

    conn.execute("""CREATE TABLE IF NOT EXISTS cpu_specs (
        cpu_id INTEGER PRIMARY KEY REFERENCES cpus(id),
        p_cores REAL, e_cores REAL, l2_cache_mb REAL, l3_cache_mb REAL, tdp_w REAL,
        max_turbo_w REAL, release_date TEXT, launch_msrp_usd REAL, igpu TEXT, vcache INTEGER,
        socket TEXT, memory_support TEXT, process TEXT,
        source TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0)""")
    if "price_note" not in [c[1] for c in conn.execute("PRAGMA table_info(cpu_specs)")]:
        conn.execute("ALTER TABLE cpu_specs ADD COLUMN price_note TEXT")
    arch = dict(conn.execute("SELECT id, architecture FROM cpus"))
    for cid, name, r in matched:
        conn.execute("INSERT OR REPLACE INTO cpu_specs (cpu_id, " + ", ".join(FIELDS) + ", source, verified) "
                     "VALUES (?," + ",".join("?" * len(FIELDS)) + ",?,0)",
                     (cid, *[r.get(f) for f in FIELDS], f"wikipedia:{r['page']}"))
        conn.execute("UPDATE cpu_specs SET price_note=? WHERE cpu_id=?", (
            "AMD launch MSRP" if name.startswith("AMD") else
            "Intel's recommended customer price as listed by Wikipedia (a 1000-unit tray price; a boxed "
            "retail CPU is usually somewhat higher)", cid))
        rule = socket_rule(name, arch.get(cid))
        if rule:
            conn.execute("UPDATE cpu_specs SET socket=?, memory_support=?, source=source||'; socket and memory "
                         "by architecture rule' WHERE cpu_id=?", (rule[0], rule[1], cid))
    conn.commit()
    print(f"  wrote {len(matched)} rows to cpu_specs")


if __name__ == "__main__":
    main()
