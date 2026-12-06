"""
Does a cost fitted from free-gameplay rows beat the profile a game gets without data?

Stage 6 of calibrate_engine.py gives a game with no usable benchmark data a cost fitted
from its free-gameplay rows. This is the measurement that decided it, kept so it can be
repeated as data arrives. The comparison is always against the *derived* profile (what
an unmeasured game gets from its genre and resolution scaling, the same function
export_engine_data uses for its leave-one-game-out figure), never against the costs now
stored, which for these games are the fitted ones.

  A. Across scenes (the honest test). For games with BOTH benchmark rows and gameplay
     rows: fit the cost from the gameplay rows only, predict the benchmark rows.
     Different clip, different source; scene variance is in the error, as it is in use.
     For a game that has its own benchmark fit, that fit is in-sample on these rows, so
     it is printed as a floor, not as a rival.

  B. Across cards, within gameplay. Leave one card out, fit on the rest, predict it.
     Optimistic by construction (the cards are filmed in one clip, so the scene is
     shared). Reported so it is not mistaken for A.

    python scripts/gameplay_fit_check.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import calibrate_engine as ce
from migrate_game_profiles import BLEND_K, DEFAULT_CPU_RATIO, GENRE_CPU_RATIO, _solve_cpu_gpu_ratio


def derived(g):
    """The profile a game with no measurement gets (copied from export_engine_data)."""
    r1 = g["res_1080p_scaling"] or 1.0
    n4 = (g["res_4k_scaling"] or 0.25) / r1
    total = (g["difficulty_multiplier"] or 1.0) / r1
    prior = GENRE_CPU_RATIO.get(g["genre"], DEFAULT_CPU_RATIO)
    w = 0.85 if n4 <= 0.27 else 0.70
    ratio = _solve_cpu_gpu_ratio(n4) * (1 - w) + prior * w
    gpu = total / ((ratio ** BLEND_K + 1.0) ** (1.0 / BLEND_K))
    out = dict(g)
    out.update(gpu_cost=gpu, cpu_cost=gpu * ratio, rt_gpu_mult=None, preset_gpu_exp=None)
    return out


def score(rs, game, games, cpus, gpus):
    """(mean absolute error %, signed bias %) of `game`'s profile on rows `rs`."""
    work = dict(games)
    work[game["name"]] = game
    errs = [(ce.predict(r, work, cpus, gpus) - r["fps_avg"]) / r["fps_avg"] * 100 for r in rs]
    return sum(abs(e) for e in errs) / len(errs), sum(errs) / len(errs)


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    games, cpus, gpus, bench = ce.load()
    by_gp, by_bench = {}, {}
    for r in ce.load_gameplay():
        if r["game"] in games and r["cpu"] in cpus and r["gpu"] in gpus and ce.gameplay_usable(r):
            by_gp.setdefault(r["game"], []).append(r)
    for r in bench:
        if (r["upscaling"] in ("Native", "DLAA") and not r["ray_tracing"]
                and not r["path_tracing"] and r["frame_gen"] == "Kapalı"):
            by_bench.setdefault(r["game"], []).append(r)

    print("A. cost fitted from gameplay only, scored on the game's benchmark rows")
    print(f"   {'game':30s} {'gp':>3s} {'bench':>5s} {'derived':>8s} {'gp fit':>7s} {'own fit':>8s}")
    sums = [0.0, 0.0, 0.0]
    n_a = 0
    for name in sorted(by_gp):
        train, test = by_gp[name], by_bench.get(name, [])
        if len(train) < 2 or len(test) < 2:
            continue
        d = score(test, derived(games[name]), games, cpus, gpus)[0]
        f = score(test, ce.fit_locked(train, games[name], games, cpus, gpus), games, cpus, gpus)
        own = ("" if games[name].get("cost_source") == "gameplay"
               else f"{score(test, games[name], games, cpus, gpus)[0]:7.1f}%")
        print(f"   {name[:30]:30s} {len(train):3d} {len(test):5d} {d:7.1f}% {f[0]:6.1f}% {own:>8s}"
              f"   bias {f[1]:+.0f}%")
        sums[0] += d * len(test)
        sums[1] += f[0] * len(test)
        n_a += len(test)
    if n_a:
        print(f"   {'all benchmark rows':30s} {'':3s} {n_a:5d} {sums[0] / n_a:7.1f}% "
              f"{sums[1] / n_a:6.1f}%")
    print("   'own fit' is in-sample for those rows: a floor. Hitman 3 shows why a game with"
          " many benchmark rows is left alone.\n")

    print("B. leave one card out, within gameplay (optimistic: same clip)")
    print(f"   {'game':30s} {'rows':>5s} {'derived':>8s} {'fit on others':>14s}")
    tt = tf = nb = 0.0
    for name in sorted(by_gp):
        rs = by_gp[name]
        cards = sorted({r["gpu"] for r in rs})
        if len(cards) < 2 or len(rs) < ce.MIN_GAMEPLAY_ROWS:
            continue
        a_sum = b_sum = n = 0
        for c in cards:
            train = [r for r in rs if r["gpu"] != c]
            test = [r for r in rs if r["gpu"] == c]
            if not train:
                continue
            a_sum += score(test, derived(games[name]), games, cpus, gpus)[0] * len(test)
            b_sum += score(test, ce.fit_locked(train, games[name], games, cpus, gpus),
                           games, cpus, gpus)[0] * len(test)
            n += len(test)
        if n:
            print(f"   {name[:30]:30s} {n:5d} {a_sum / n:7.1f}% {b_sum / n:13.1f}%")
            tt += a_sum
            tf += b_sum
            nb += n
    if nb:
        print(f"   {'all rows':30s} {int(nb):5d} {tt / nb:7.1f}% {tf / nb:13.1f}%")


if __name__ == "__main__":
    main()
