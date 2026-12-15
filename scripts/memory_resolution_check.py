"""
Should the memory penalty depend on resolution?

The 8 GB / 16 GB pairs of one chip (scripts/memory_pairs.py) say where the engine's memory
model is wrong. By resolution, measured against engine, the 8 GB card's fps as a share of
the 16 GB card's:

    1080p  measured 0.96   engine 0.93        1440p  0.93 vs 0.91        4k  0.74 vs 0.91

so the engine is about right on average at 1080p and 1440p and far too gentle at 4K, where
the seven pairs are all one chip. Two ways to let resolution in, each with two or three
numbers, compared the only way that means anything here: leave one game out, choose the
numbers on the other games' pairs, score the game that was left out.

  A. The working set grows faster with resolution (RES_VRAM_FACTOR for 1440p and 4k).
  B. The penalty itself depends on resolution (the 'tight' penalty per resolution, and a
     harsher spill severity at 4k).

    python scripts/memory_resolution_check.py
"""
import itertools
import os
import statistics
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import memory_pairs as mp
from core import balance_config as bc

RES = ("1080p", "1440p", "4k")


def setup():
    ctx = mp.load()
    return ctx, mp.find_pairs(ctx[3])


def errors(ctx, pairs, apply=None):
    """Per-pair |engine ratio - measured| / measured, in percent, with `apply(res)` called
    before each engine evaluation so a resolution-dependent constant can be set."""
    out = []
    for chip, a, b in pairs:
        if apply:
            apply(a["resolution"])
        ea, eb = mp.engine_fps(ctx, a), mp.engine_fps(ctx, b)
        m = a["fps_avg"] / b["fps_avg"]
        out.append((a["game"], a["resolution"], abs(ea["fps"] / eb["fps"] - m) / m * 100,
                    (ea["fps"] / eb["fps"] - m) / m * 100))
    return out


def family_a():
    base = dict(bc.RES_VRAM_FACTOR)
    grid = list(itertools.product((1.00, 1.05, 1.10, 1.14), (1.38, 1.6, 1.8, 2.0, 2.4, 3.0)))

    def setter(p):
        def go():
            bc.RES_VRAM_FACTOR = {**base, "1440p": p[0], "4k": p[1]}
        return go
    return grid, setter, lambda: setattr(bc, "RES_VRAM_FACTOR", base), None


def family_b():
    t0, s0 = bc.VRAM_TIGHT_PENALTY, bc.VRAM_SPILL_SEVERITY
    grid = list(itertools.product((0.94, 0.97, 1.0), (0.94, 0.97, 1.0), (0.80, 0.88, 0.94),
                                  (0.5, 1.0, 2.0)))

    def setter(p):
        pen = {"1080p": p[0], "1440p": p[1], "4k": p[2]}

        def apply(res):
            bc.VRAM_TIGHT_PENALTY = pen[res]
            bc.VRAM_SPILL_SEVERITY = p[3] if res == "4k" else s0
        return apply
    return grid, setter, lambda: (setattr(bc, "VRAM_TIGHT_PENALTY", t0),
                                  setattr(bc, "VRAM_SPILL_SEVERITY", s0)), True


def evaluate(name, fam, ctx, pairs):
    grid, setter, restore, per_pair = fam()

    def run(p, sel):
        s = setter(p)
        if per_pair:
            res = errors(ctx, sel, s)
        else:
            s()
            res = errors(ctx, sel)
        restore()
        return res

    games = sorted({a["game"] for _, a, _ in pairs})
    cache = {}
    for p in grid:
        for g, r, e, sg in run(p, pairs):
            cache.setdefault(p, []).append((g, r, e, sg))
    base = errors(ctx, pairs)
    held = []
    for g in games:
        train = {p: statistics.mean(e for gg, _, e, _ in v if gg != g) for p, v in cache.items()}
        best = min(train, key=train.get)
        held += [(r, e, sg) for gg, r, e, sg in cache[best] if gg == g]
    allbest = min(cache, key=lambda p: statistics.mean(e for _, _, e, _ in cache[p]))
    print(f"\n  {name}")
    print(f"    {'':26s} {'all':>6s} " + " ".join(f"{r:>6s}" for r in RES))

    def line(label, rows):
        cells = []
        for r in RES:
            x = [e for rr, e, *_ in rows if rr == r]
            cells.append(f"{statistics.mean(x):5.1f}%" if x else "     -")
        print(f"    {label:26s} {statistics.mean(e for _, e, *_ in rows):5.1f}% " + " ".join(cells))

    line("current engine", [(r, e) for _, r, e, _ in base])
    line("leave-one-game-out", held)
    line("best on all pairs (in sample)", [(r, e) for _, r, e, _ in cache[allbest]])
    print(f"    in-sample best parameters: {allbest}")
    return statistics.mean(e for _, e, _ in held)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ctx, pairs = setup()
    by = defaultdict(int)
    for _, a, _ in pairs:
        by[a["resolution"]] += 1
    print(f"{len(pairs)} pairs in {len({a['game'] for _, a, _ in pairs})} games: "
          + ", ".join(f"{r} {by[r]}" for r in RES))
    evaluate("A. working set grows faster with resolution (1440p, 4k factors)", family_a, ctx, pairs)
    evaluate("B. penalty per resolution (tight 1080p, 1440p, 4k; spill severity at 4k)",
             family_b, ctx, pairs)


if __name__ == "__main__":
    main()
