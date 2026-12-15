"""
Is there one factor that turns the engine's benchmark-loop prediction into free play?

Games fitted from benchmark rows predict the benchmark loop; free-gameplay rows of those
same games read slower (gap 10). This measures whether a single multiplicative factor on
the predicted fps closes that, and whether it holds for a game it was not fitted on.

The rows are exactly the held-out gameplay group of validate_engine.py: scene 'gameplay',
no texture pack / ray reconstruction / VRAM-limited rows, and games whose cost was NOT
fitted from free play (those already predict free play).

Every figure below is leave-one-game-out: the factor used for a game is fitted on all the
other games' rows. A factor fitted on the rows it is scored on would be reported as
an improvement by construction.

    python scripts/scene_factor_check.py
"""
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import calibrate_engine as ce


def rows_and_ratios():
    games, cpus, gpus, _ = ce.load()
    out = []
    for r in ce.load_gameplay():
        g = games.get(r["game"])
        if not (g and r["cpu"] in cpus and r["gpu"] in gpus):
            continue
        if g.get("cost_source") == "gameplay":
            continue
        pred = ce.predict(r, games, cpus, gpus)
        out.append({"game": r["game"], "card": r["gpu"], "res": r["resolution"], "up": r["upscaling"],
                    "rt": bool(r["ray_tracing"] or r["path_tracing"]), "fg": r["frame_gen"],
                    "src": g.get("cost_source") or "none", "pred": pred, "act": r["fps_avg"],
                    "ratio": r["fps_avg"] / pred})
    return out


def stats(rows, f=1.0):
    e = [(x["pred"] * f - x["act"]) / x["act"] * 100 for x in rows]
    return sum(abs(v) for v in e) / len(e), sum(e) / len(e)


def fit(rows, per_game):
    """The factor minimising absolute error is a (weighted) median of the ratios."""
    if per_game:
        by = {}
        for x in rows:
            by.setdefault(x["game"], []).append(x["ratio"])
        return statistics.median(statistics.median(v) for v in by.values())
    return statistics.median(x["ratio"] for x in rows)


def logo(rows, per_game, subset=None):
    """Leave-one-game-out error and bias with a factor fitted on the other games."""
    errs = []
    for x in rows:
        if subset and not subset(x):
            continue
        others = [y for y in rows if y["game"] != x["game"] and (not subset or subset(y))]
        f = fit(others, per_game)
        errs.append((x["pred"] * f - x["act"]) / x["act"] * 100)
    return sum(abs(v) for v in errs) / len(errs), sum(errs) / len(errs), len(errs)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    rows = rows_and_ratios()
    games = sorted({x["game"] for x in rows})
    print(f"held-out gameplay rows: {len(rows)} in {len(games)} games")
    b = stats(rows)
    print(f"  as shipped              : error {b[0]:5.1f}%  bias {b[1]:+5.1f}%\n")

    print("ratio actual/predicted (1.00 = the engine is right; below 1 = engine too optimistic)")
    for label, pick in (("all", lambda x: True),
                        ("games with a benchmark fit", lambda x: x["src"] == "benchmark"),
                        ("games with no measurement (derived)", lambda x: x["src"] == "none"),
                        ("Native / DLAA", lambda x: x["up"] in ("Native", "DLAA")),
                        ("upscaled", lambda x: x["up"] not in ("Native", "DLAA")),
                        ("ray tracing", lambda x: x["rt"]),
                        ("frame generation", lambda x: x["fg"] != "Kapalı"),
                        ("1080p", lambda x: x["res"] == "1080p"),
                        ("1440p", lambda x: x["res"] == "1440p"),
                        ("4k", lambda x: x["res"] == "4k")):
        s = [x["ratio"] for x in rows if pick(x)]
        if len(s) >= 3:
            print(f"  {label:38s} n={len(s):3d}  median {statistics.median(s):.2f}  "
                  f"mean {statistics.mean(s):.2f}  spread (p25-p75) "
                  f"{sorted(s)[len(s)//4]:.2f}-{sorted(s)[3*len(s)//4]:.2f}")

    print("\nper game: median ratio, rows")
    by = {}
    for x in rows:
        by.setdefault(x["game"], []).append(x["ratio"])
    med = {g: statistics.median(v) for g, v in by.items()}
    for g in sorted(med, key=med.get):
        print(f"  {g[:34]:34s} {med[g]:.2f}  ({len(by[g])})")
    sd = statistics.pstdev(med.values())
    print(f"  between-game spread (sd of the medians): {sd:.2f}   median of medians: "
          f"{statistics.median(med.values()):.2f}")

    print("\nleave-one-game-out (the factor for a game is fitted on the others)")
    print(f"  {'':44s} {'error':>7s} {'bias':>7s}")
    print(f"  {'as shipped':44s} {b[0]:6.1f}% {b[1]:+6.1f}%")
    for label, per_game in (("one factor, every row counts", False),
                            ("one factor, every game counts once", True)):
        e = logo(rows, per_game)
        print(f"  {label:44s} {e[0]:6.1f}% {e[1]:+6.1f}%")
    only = lambda x: x["src"] == "benchmark"
    e0 = stats([x for x in rows if only(x)])
    e1 = logo(rows, True, only)
    print(f"  benchmark-fit games only, as shipped          {e0[0]:6.1f}% {e0[1]:+6.1f}%")
    print(f"  benchmark-fit games only, factor fitted on them {e1[0]:5.1f}% {e1[1]:+6.1f}%")

    # Does it help the games it is meant for, one by one?
    better = worse = 0
    for g in games:
        others = [y for y in rows if y["game"] != g]
        f = fit(others, True)
        mine = [x for x in rows if x["game"] == g]
        a, c = stats(mine)[0], stats(mine, f)[0]
        better += c < a - 0.5
        worse += c > a + 0.5
    print(f"\n  per game with the factor: better in {better}, worse in {worse}, "
          f"unchanged in {len(games) - better - worse} of {len(games)} games")
    print(f"  the factor on all rows: {fit(rows, False):.3f}; per game: {fit(rows, True):.3f}")
    report_per_game(rows)


def per_game(rows, min_rows=4, min_cards=2, k=None):
    """Own factor for games with enough free-play rows, the global factor for the rest.

    The test is leave-one-card-out inside the game (the factor for a row comes from the
    game's other cards), which is optimistic: the cards of one video share a scene. The
    global alternative stays leave-one-game-out. `k` shrinks the own median toward the
    global factor by n / (n + k); None means no shrinkage.
    """
    sub = [x for x in rows if x["src"] == "benchmark"]
    by = {}
    for x in sub:
        by.setdefault(x["game"], []).append(x)
    own_e, glob_e, rows_n, games_n = [], [], 0, 0
    for g, rs in sorted(by.items()):
        if len(rs) < min_rows or len({x["card"] for x in rs}) < min_cards:
            continue
        games_n += 1
        others = [y for y in sub if y["game"] != g]
        fg = fit(others, True)
        for x in rs:
            rest = [y for y in rs if y["card"] != x["card"]]
            if len(rest) < min_rows - 1:
                continue
            fo = statistics.median(y["ratio"] for y in rest)
            if k is not None:
                w = len(rest) / (len(rest) + k)
                fo = w * fo + (1 - w) * fg
            own_e.append(abs(x["pred"] * fo - x["act"]) / x["act"] * 100)
            glob_e.append(abs(x["pred"] * fg - x["act"]) / x["act"] * 100)
            rows_n += 1
    return games_n, rows_n, sum(own_e) / len(own_e), sum(glob_e) / len(glob_e)


def report_per_game(rows):
    print("\nper-game factor for games with their own free-play rows (leave-one-card-out)")
    for k in (None, 3, 8):
        g, n, own, glob = per_game(rows, k=k)
        print(f"  shrinkage {('none' if k is None else f'k={k}'):7s} {g} games, {n} rows: "
              f"own {own:5.1f}%  vs global factor {glob:5.1f}%")


if __name__ == "__main__":
    main()
