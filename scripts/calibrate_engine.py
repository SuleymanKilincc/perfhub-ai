"""
Fits Cadence's constants and per-game cost profiles to measured benchmarks.

Staged rather than thrown at one opaque optimiser, because each measurement
shape isolates a different part of the model:

    baseline rows (native/DLAA, no RT, no frame gen)  -> per-game cpu/gpu cost
    the same game with RT or PT toggled               -> RT / PT multipliers
    a frame generation ladder on one system           -> FG output + overhead
    GPU and CPU ladders                               -> performance exponents

Every stage prints the error before and after, so a change that does not help
is visible instead of assumed.

    python scripts/calibrate_engine.py            # report the fit
    python scripts/calibrate_engine.py --apply    # write it to the database
"""
import argparse
import statistics
import math
import os
import sqlite3
import sys
from collections import defaultdict

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import balance_config as bc
from core import db_manager
from core import scoring_engine as se
# The same genre priors the profiles were derived from, so a game whose rows
# cannot pin down its CPU:GPU split falls back to exactly where it started
# rather than to a second, separately maintained guess.
from migrate_game_profiles import (DEFAULT_CPU_RATIO, GENRE_CPU_RATIO,
                                   check_genre_coverage)

# Ray-tracing rows a game needs before it is trusted with its own multiplier
# instead of the global average. Three is enough to see a slope rather than a
# point, and low enough that Cyberpunk's four qualify — but a game with one or
# two is a game whose ray tracing we have glanced at, not measured.
MIN_RT_ROWS_FOR_OWN = 3
# And what the *global* needs before it may move. It is the fallback for 147
# games with no ray-tracing measurement of their own, so it should change only
# on evidence spanning more than one title.
MIN_RT_ROWS_FOR_GLOBAL = 4
# Preset pairs — the same card, system and resolution at two presets, both
# GPU-bound — a game needs before it gets its own preset spread, and how many
# different cards they must come from. One card at two presets is one
# observation of the spread seen through one card's quirks.
MIN_PRESET_PAIRS = 4
MIN_PRESET_CARDS = 3
PRESET_EXP_RANGE = (0.30, 1.60)
# Stage 6: a game with no usable benchmark data may take its cost from free-gameplay
# rows. Thresholds are from scripts/gameplay_fit_check.py, not from principle: the
# cost fitted that way predicted a held-out card at 15.8% against 26.7% for today's
# derived profile, and the same cost predicted a different scene (the benchmark rows)
# at 23.3% error, against 52% for a profile derived from genre alone. It did badly
# where a game already had many benchmark rows (Hitman 3: 82%), which is why the rule
# is "fewer than MIN_BENCH_ROWS_FOR_OWN fitted rows", not "any game with gameplay rows".
MIN_GAMEPLAY_ROWS = 4
MIN_GAMEPLAY_CARDS = 2
MIN_BENCH_ROWS_FOR_OWN = 3
SCENE_FACTOR_MIN_GAMES = 8      # fewer games than this and one game's habits are the factor


def load():
    conn = db_manager.get_connection()
    conn.row_factory = sqlite3.Row
    games = {g["name"]: dict(g) for g in db_manager.get_all_games()}
    cpus = {c["name"]: dict(c) for c in db_manager.get_all_cpus()}
    gpus = {g["name"]: dict(g) for g in db_manager.get_all_gpus()}
    # Free-gameplay rows measure a different thing — see
    # scripts/migrate_measurement_kind.py — so they are held out of every fit
    # and used only to check it.
    # Four exclusions, for the same reason: a row that uses something the model
    # cannot represent should not set the model's numbers. Free gameplay
    # measures a different quantity than a benchmark loop; an optional
    # high-resolution texture pack changes a game's memory footprint in a way
    # nothing here expresses — Far Cry 6's whole profile came from two HD-pack
    # rows, which is why it read -31% against an ordinary install; and DLSS Ray
    # Reconstruction replaces the denoiser with something whose cost we have
    # never measured, which matters most on exactly the path-traced rows that
    # PT_GPU_COST_MULT is fitted from. The fourth is rows where the card ran
    # out of memory: an 8 GB RTX 3070 tying a 12 GB RTX 3060 in Battlefield 6
    # at Overkill says nothing about the game's GPU cost and everything about
    # the VRAM model, which is where validate_engine.py reports them.
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM benchmarks WHERE COALESCE(scene, 'benchmark') = 'benchmark'"
        " AND COALESCE(texture_pack, 0) = 0"
        " AND COALESCE(ray_reconstruction, 0) = 0"
        " AND COALESCE(vram_limited, 0) = 0")]
    conn.close()

    # A genre with no prior silently becomes 1.0, which is indistinguishable
    # from a deliberate 1.0. Say so rather than let it pass.
    missing = check_genre_coverage(g.get("genre") for g in games.values())
    if missing:
        print(f"  UYARI: prior'i olmayan tur ({len(missing)}): {', '.join(missing)}")
        print("  -> migrate_game_profiles.GENRE_CPU_RATIO'ya eklenmeli\n")

    # Every fit here is against benchmark loops. scene_factor (stage 7) converts a loop to
    # free play for display, so it must not leak into the numbers it is derived from.
    for g in games.values():
        g["scene_factor"] = 1.0

    return games, cpus, gpus, rows


def load_gameplay():
    """Free-gameplay rows that stage 6 may fit a cost from (same exclusions as `load`)."""
    conn = db_manager.get_connection()
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM benchmarks WHERE scene = 'gameplay'"
        " AND COALESCE(texture_pack, 0) = 0 AND COALESCE(ray_reconstruction, 0) = 0"
        " AND COALESCE(vram_limited, 0) = 0")]
    conn.close()
    return rows


def gameplay_usable(r):
    """The plain configuration only. Upscaled, ray-traced and frame-generated rows go
    through global multipliers; a one-number fit should not also absorb their error."""
    return (not r["ray_tracing"] and not r["path_tracing"] and r["frame_gen"] == "Kapalı"
            and r["upscaling"] in ("Native", "DLAA"))


def fit_locked(rs, game, games, cpus, gpus):
    """Fit gpu_cost alone, with cpu_cost = gpu_cost * the genre prior; returns a copy.

    One parameter from rows that may not separate the two costs (a free-gameplay clip
    seldom varies the CPU), so the split stays at the prior, as in stage 1 for a game
    `is_identifiable` refuses.
    """
    import copy
    g = copy.deepcopy(game)
    ratio = GENRE_CPU_RATIO.get(g.get("genre"), DEFAULT_CPU_RATIO)
    work = dict(games)
    work[g["name"]] = g
    best = None
    for gc in frange(0.10, 8.0, 0.05):
        g["gpu_cost"], g["cpu_cost"] = gc, round(gc * ratio, 4)
        e = sum(abs(predict(r, work, cpus, gpus) - r["fps_avg"]) / r["fps_avg"] for r in rs)
        if best is None or e < best[0]:
            best = (e, gc)
    g["gpu_cost"], g["cpu_cost"] = best[1], round(best[1] * ratio, 4)
    return g


def fit_scene_factor(benchmark_games, games, cpus, gpus, verbose=True):
    """Stage 7. fps(free play) / fps(benchmark loop) for games whose cost came from loops.

    Free-gameplay rows of those games, scored by the unscaled engine; the factor is the
    median over games of each game's median ratio, so a game with forty rows does not
    outvote one with five. Returns (factor, games, rows) or (1.0, 0, 0) when too few games
    carry free-play rows for the number to mean anything. The leave-one-game-out error
    printed beside it is the honest one: a factor fitted on the rows it is scored on would
    look better by construction (scripts/scene_factor_check.py has the full comparison).
    """
    by_game = defaultdict(list)
    for r in load_gameplay():
        if (r["game"] in benchmark_games and r["cpu"] in cpus and r["gpu"] in gpus):
            by_game[r["game"]].append((predict(r, games, cpus, gpus), r["fps_avg"]))
    if len(by_game) < SCENE_FACTOR_MIN_GAMES:
        if verbose:
            print(f"    (yalnizca {len(by_game)} oyunun serbest oyun satiri var; "
                  f"en az {SCENE_FACTOR_MIN_GAMES} gerekir, carpan 1.0)")
        return 1.0, len(by_game), sum(len(v) for v in by_game.values())
    med = {g: statistics.median(a / p for p, a in v) for g, v in by_game.items()}
    factor = round(statistics.median(med.values()), 3)

    def mae(f_of):
        e = [abs(p * f_of(g) - a) / a * 100 for g, v in by_game.items() for p, a in v]
        b = [(p * f_of(g) - a) / a * 100 for g, v in by_game.items() for p, a in v]
        return sum(e) / len(e), sum(b) / len(b)

    loo = lambda g: statistics.median(m for h, m in med.items() if h != g)
    n = sum(len(v) for v in by_game.values())
    if verbose:
        b, a, l = mae(lambda g: 1.0), mae(lambda g: factor), mae(loo)
        print(f"    carpan = {factor}   ({len(by_game)} oyun, {n} satir)")
        print(f"      carpansiz              hata {b[0]:5.1f}%  sapma {b[1]:+5.1f}%")
        print(f"      carpanli (ornek ici)   hata {a[0]:5.1f}%  sapma {a[1]:+5.1f}%")
        print(f"      carpanli (oyun disi)   hata {l[0]:5.1f}%  sapma {l[1]:+5.1f}%   <- gecerli olan")
    return factor, len(by_game), n


def fit_from_gameplay(fitted, games, cpus, gpus, verbose=True):
    """Stage 6. Returns {game: (gpu_cost, cpu_cost, error before, error after, rows, cards)}."""
    by_game = defaultdict(list)
    for r in load_gameplay():
        if r["game"] in games and r["cpu"] in cpus and r["gpu"] in gpus and gameplay_usable(r):
            by_game[r["game"]].append(r)
    out = {}
    for name, rs in sorted(by_game.items()):
        cards = {r["gpu"] for r in rs}
        if len(rs) < MIN_GAMEPLAY_ROWS or len(cards) < MIN_GAMEPLAY_CARDS:
            continue
        if name in fitted and fitted[name][4] >= MIN_BENCH_ROWS_FOR_OWN:
            continue                      # its own benchmark rows decide, as before
        before = err(rs, games, cpus, gpus)
        fit = fit_locked(rs, games[name], games, cpus, gpus)
        games[name]["gpu_cost"], games[name]["cpu_cost"] = fit["gpu_cost"], fit["cpu_cost"]
        after = err(rs, games, cpus, gpus)
        out[name] = (fit["gpu_cost"], fit["cpu_cost"], before, after, len(rs), len(cards))
        if verbose:
            print(f"    {name[:30]:30s} n={len(rs):2d} kart={len(cards)}  "
                  f"gpu={fit['gpu_cost']:5.2f} cpu={fit['cpu_cost']:5.2f}  "
                  f"{before:5.1f}% -> {after:5.1f}%  (serbest oyun, oran prior'da)")
    return out


def report_gpu_identifiability(rows, games, cpus, gpus):
    """Say which games were fitted without a single GPU-bound measurement.

    `is_identifiable` asks whether a game's rows vary in resolution, preset or
    CPU, and answers whether *something* can be separated. It does not ask
    whether *both* halves can. A 28-processor ladder at one resolution on an
    RTX 4090 varies in CPU 28 ways and pins the CPU cost well — while every
    row sits against the processor, so the GPU cost is never tested and comes
    out of the genre prior wearing a "fitted from 28 measurements" label.

    Hitman 3 is the case that exposed it: 3 of its 28 rows are GPU-bound, and
    two independent cards measured in free play read roughly twice the frame
    rate the fitted GPU cost predicts at 4K.

    Nothing is changed here. A game with no GPU-bound row is not wrong, it is
    unmeasured on one axis, and the honest response is to say so rather than
    to invent a correction from rows that cannot support one.
    """
    per_game = {}
    for r in rows:
        d = se.estimate_fps_detailed(
            cpus[r["cpu"]], gpus[r["gpu"]], games[r["game"]], r["resolution"],
            r["settings"], r["upscaling"], r["frame_gen"], r["ram_gb"],
            ray_tracing=bool(r["ray_tracing"]), path_tracing=bool(r["path_tracing"]))
        per_game.setdefault(r["game"], []).append(d["bottleneck"])

    blind = sorted((g, len(v)) for g, v in per_game.items()
                   if not any(b == "GPU" for b in v))
    thin = sorted((g, sum(1 for b in v if b == "GPU"), len(v))
                  for g, v in per_game.items()
                  if 0 < sum(1 for b in v if b == "GPU") <= 3 and len(v) >= 10)
    if blind:
        print(f"\n  UYARI: {len(blind)} oyunun hicbir olcumu GPU-bound degil —")
        print("  gpu_cost'lari olculmedi, tur prior'indan geliyor:")
        for g, n in blind:
            print(f"    {g[:38]:38s} {n:3d} satir, 0 tanesi GPU-bound")
    if thin:
        print("  zayif: GPU tarafi 3 veya daha az satirla kisitlanmis:")
        for g, ng, n in thin:
            print(f"    {g[:38]:38s} {ng}/{n} GPU-bound")
    if blind or thin:
        print("  -> cozum: bu oyunlari yuksek cozunurlukte, orta sinif bir")
        print("     kartta olcmek. Islemci merdiveni bu tarafi acmiyor.")


def predict(row, games, cpus, gpus):
    return se.estimate_fps(
        cpus[row["cpu"]], gpus[row["gpu"]], games[row["game"]],
        row["resolution"], row["settings"], row["upscaling"], row["frame_gen"],
        row["ram_gb"], ray_tracing=bool(row["ray_tracing"]),
        path_tracing=bool(row["path_tracing"]))


def err(rows, games, cpus, gpus):
    if not rows:
        return 0.0
    return sum(abs(predict(r, games, cpus, gpus) - r["fps_avg"]) / r["fps_avg"]
               for r in rows) / len(rows) * 100


def frange(lo, hi, step):
    v = lo
    while v <= hi + 1e-9:
        yield round(v, 4)
        v += step


def is_identifiable(rs, cpus):
    """
    Can these rows actually separate a game's CPU cost from its GPU cost?

    Only if something moves the two terms independently. Three things do:
    resolution, because pixel count drives the GPU term and leaves the CPU term
    alone; the CPU itself; and the preset, which sounds like it should scale
    both together but does not — the quality multipliers run 0.42 to 1.70 on
    the GPU against 0.80 to 1.14 on the CPU, so a Very Low to Ultra sweep
    swings the balance between them by 2.8x.

    Changing only the GPU or the upscaler does not qualify. Those move one term
    while the other stays put, which identifies the split only through the
    curvature of the blend — and at k=4 that blend is very nearly a plain max,
    so the signal is almost nothing.

    Counting rows instead of counting *distinct configurations* is what let
    Grand Theft Auto V Enhanced through. Its four rows are a frame-generation
    ladder at one resolution on one machine, which is one configuration seen
    four ways, and the solver quietly parked the cost in the CPU term: it
    implied a Ryzen 5 5600 could not exceed 38 fps in a game that really runs
    well past a hundred. Every measurement we hold is on a strong CPU, where
    that term barely binds, so nothing in the fit noticed.
    """
    return (len({r["resolution"] for r in rs}) >= 2
            or len({r["settings"] for r in rs}) >= 2
            or len({cpus[r["cpu"]]["power_score"] for r in rs}) >= 2)


def config_weights(rs):
    """
    Down-weight rows that share a configuration, so a large batch cannot settle
    a question by headcount.

    A 27-CPU ladder on one RTX 4090 at 1080p is 27 observations of the CPU axis
    and one of everything else. Counted flat, it buried five rows from another
    source that disagreed with it: on The Last of Us Part I those two sources
    read 208 and 123 fps on the same processor at the same preset, a conflict
    that deserves to be noticed rather than outvoted 27 to 5.

    Rows are grouped by everything except the CPU and weighted 1/sqrt(n). Full
    1/n would throw away the CPU-ladder information that makes such a batch
    valuable; 1/1 lets one configuration decide a game's whole profile. The
    square root is the usual compromise for correlated observations and is
    chosen as a compromise, not derived.
    """
    groups = defaultdict(int)
    keys = []
    for r in rs:
        k = (r["gpu"], r["resolution"], r["settings"], r["upscaling"],
             r["frame_gen"], r["ray_tracing"], r["path_tracing"])
        groups[k] += 1
        keys.append(k)
    return [1.0 / math.sqrt(groups[k]) for k in keys]


def fit_game_costs(rows, games, cpus, gpus, verbose=True, use_all_rows=False):
    """
    Fit gpu_cost / cpu_cost for every game with at least two usable rows. A
    single row cannot separate the two costs, so those are skipped — guessing
    a split from one data point would only bake in an assumption.

    Where the rows cannot separate the two (see is_identifiable), only the
    overall magnitude is fitted and the CPU:GPU ratio is held at the genre
    prior. One degree of freedom in the data, one number fitted. The prior is a
    weaker claim than a measurement, but it is an honest one, and it beats a
    number the data never constrained.

    With use_all_rows, ray tracing / frame generation rows are included too.
    That is for games measured only with those features on, where the choice
    is between fitting through the (already calibrated) global multipliers or
    leaving the game on a cloned profile that is plainly wrong. Any error in
    those multipliers gets absorbed into the game's cost, so this pass runs
    second, after they have been fitted.
    """
    if use_all_rows:
        baseline = [r for r in rows if r["upscaling"] in ("Native", "DLAA")]
    else:
        baseline = [r for r in rows
                    if not r["ray_tracing"] and not r["path_tracing"]
                    and r["frame_gen"] == "Kapalı"
                    and r["upscaling"] in ("Native", "DLAA")]
    by_game = defaultdict(list)
    for r in baseline:
        by_game[r["game"]].append(r)

    fitted = {}
    for name, rs in sorted(by_game.items()):
        g = games[name]
        free = is_identifiable(rs, cpus)
        # One row cannot separate two costs, but it can set one. When the split
        # is pinned to the genre prior there is a single parameter to find, and
        # a single row is enough to find it — so the old blanket "needs two
        # rows" was turning measured games away.
        #
        # Resident Evil Requiem is what it cost. Two path-traced rows, one DLAA
        # and one DLSS Quality; only the DLAA one counts as a baseline, so the
        # game fell one short and was never fitted at all — while the interface
        # showed it as MEASURED · 2 and the engine answered 16 fps against 40
        # recorded, and 30 against 83.
        if len(rs) < (2 if free else 1):
            continue
        before = err(rs, games, cpus, gpus)
        ratio = GENRE_CPU_RATIO.get(g.get("genre"), DEFAULT_CPU_RATIO)
        weights = config_weights(rs)
        best = None
        for gc in frange(0.10, 8.0, 0.05):
            g["gpu_cost"] = gc
            for cc in (frange(0.10, 8.0, 0.10) if free else [round(gc * ratio, 4)]):
                g["cpu_cost"] = cc
                e = sum(w * abs(predict(r, games, cpus, gpus) - r["fps_avg"]) / r["fps_avg"]
                        for r, w in zip(rs, weights))
                if best is None or e < best[0]:
                    best = (e, gc, cc)
        _, gc, cc = best
        g["gpu_cost"], g["cpu_cost"] = gc, cc
        after = err(rs, games, cpus, gpus)
        fitted[name] = (gc, cc, before, after, len(rs), free)
        if verbose:
            bound = "CPU" if cc > gc else "GPU"
            note = "" if free else f"  oran prior'da sabit ({ratio:.2f})"
            print(f"    {name[:30]:30s} n={len(rs)}  gpu={gc:5.2f} cpu={cc:5.2f} "
                  f"[{bound}]  {before:5.1f}% -> {after:5.1f}%{note}")
    return fitted


def preset_pairs(rs, games, cpus, gpus):
    """GPU-bound rows of one game that differ only in preset.

    Grouped by everything else a row varies in, source included, so two
    sources measuring different places in a game never pair up as if a preset
    had caused their difference.
    """
    groups = defaultdict(dict)
    for r in rs:
        if r["ray_tracing"] or r["path_tracing"] or r["frame_gen"] != "Kapalı":
            continue
        d = se.estimate_fps_detailed(
            cpus[r["cpu"]], gpus[r["gpu"]], games[r["game"]], r["resolution"],
            r["settings"], r["upscaling"], r["frame_gen"], r["ram_gb"])
        if d["bottleneck"] != "GPU":
            continue
        k = (r["cpu"], r["gpu"], r["resolution"], r["upscaling"], r["source"],
             r.get("location"))
        groups[k][r["settings"]] = r
    # The spread applies above High only, so only pairs reaching above High
    # can say anything about it.
    above = {"Ultra", "Extreme"}
    return [(k, s) for k, s in groups.items() if len(s) >= 2 and above & set(s)]


def fit_preset_spread(rows, games, cpus, gpus, fitted):
    """Give a game its own preset spread where its measurements show one.

    The spread and the GPU cost are searched together. Fitting them in turn
    was the first version and it stalls: the two trade off along a diagonal —
    a smaller spread wants a larger cost — so each step, taken with the other
    held still, moves them only a little. On Battlefield 6 it stopped at 0.74
    with every 1080p High row still reading 23% fast. The CPU cost is held
    where stage 1 put it: the spread does not touch the CPU term, and the
    processor ladder has already pinned it.
    """
    own = {}
    by_game = defaultdict(list)
    for r in rows:
        by_game[r["game"]].append(r)
    for name, rs in sorted(by_game.items()):
        pairs = preset_pairs(rs, games, cpus, gpus)
        n_pairs = sum(len(s) - 1 for _, s in pairs)
        cards = {k[1] for k, _ in pairs}
        if n_pairs < MIN_PRESET_PAIRS or len(cards) < MIN_PRESET_CARDS:
            continue
        g = games[name]
        before = err(rs, games, cpus, gpus)
        lo, hi = PRESET_EXP_RANGE
        weights = config_weights(rs)
        gc0 = g["gpu_cost"]
        search = None
        for v in frange(lo, hi, 0.02):
            g["preset_gpu_exp"] = v
            for gc in frange(round(gc0 * 0.5, 2), round(gc0 * 2.0, 2), 0.05):
                g["gpu_cost"] = gc
                e = sum(w * abs(predict(r, games, cpus, gpus) - r["fps_avg"]) / r["fps_avg"]
                        for r, w in zip(rs, weights))
                if search is None or e < search[0]:
                    search = (e, v, gc)
        _, best, g["gpu_cost"] = search
        g["preset_gpu_exp"] = best
        if name in fitted:
            fitted[name] = (g["gpu_cost"], g["cpu_cost"], *fitted[name][2:])
        after = err(rs, games, cpus, gpus)
        # Same rule as the frame-generation stage: a value on the edge of its
        # range is the search running out of room, not a measurement.
        if best <= lo + 1e-9 or best >= hi - 1e-9:
            print(f"    {name[:30]:30s} preset_gpu_exp {best:.2f} arama sinirinda — "
                  "benimsenmedi")
            g["preset_gpu_exp"] = None
            g["gpu_cost"] = gc0
            if name in fitted:
                fitted[name] = (gc0, g["cpu_cost"], *fitted[name][2:])
            continue
        own[name] = best
        print(f"    {name[:30]:30s} preset_gpu_exp = {best:.2f}   ({n_pairs} cift, "
              f"{len(cards)} kart; {before:5.1f}% -> {after:5.1f}%, "
              f"gpu={g['gpu_cost']:.2f} cpu={g['cpu_cost']:.2f})")
    if not own:
        print("    (yeterli preset cifti olan oyun yok)")
    return own


def main(apply_changes):
    games, cpus, gpus, rows = load()
    # A game's spread is refitted from scratch every run, like its costs.
    for g in games.values():
        g["preset_gpu_exp"] = None

    print("=== BASLANGIC ===")
    print(f"  {len(rows)} olcum, ortalama hata {err(rows, games, cpus, gpus):5.1f}%")

    print("\n=== ASAMA 1: oyun maliyet profilleri ===")
    fitted = fit_game_costs(rows, games, cpus, gpus)
    print(f"  -> toplam hata: {err(rows, games, cpus, gpus):5.1f}%")

    print("\n=== ASAMA 1b: oyuna ozel preset yayilimi ===")
    baseline = [r for r in rows if not r["ray_tracing"] and not r["path_tracing"]
                and r["frame_gen"] == "Kapalı" and r["upscaling"] in ("Native", "DLAA")]
    preset_own = fit_preset_spread(baseline, games, cpus, gpus, fitted)
    print(f"  -> toplam hata: {err(rows, games, cpus, gpus):5.1f}%")

    # Path tracing first: those rows also have ray_tracing set, so fitting RT
    # while they are included would blame the RT multiplier for PT's cost.
    print("\n=== ASAMA 2: path tracing carpani ===")
    # Same rule stage 3 applies to ray tracing, and for the same reason: a game
    # measured *only* with path tracing on has no base cost of its own, so
    # fitting the multiplier across it lets that unknown cost masquerade as a
    # path-tracing effect. Resident Evil Requiem is exactly that — two rows,
    # both path-traced — and Alan Wake 2 is one baseline row away from it,
    # which is not enough to pin a profile down either.
    def has_own_profile(game):
        """Whether a game's baseline rows can pin its own cost down."""
        base = [r for r in rows if r["game"] == game and not r["ray_tracing"]
                and not r["path_tracing"] and r["frame_gen"] == "Kapalı"]
        return len(base) >= 2 and is_identifiable(base, cpus)

    # Counting baseline rows was the first version of this and it is not
    # enough: two rows at one resolution on one machine, differing only by
    # upscaler, leave the cost as unpinned as one row does. Alan Wake 2 is
    # exactly that shape, so it stays out until a second resolution arrives.
    pt_paired = {g for g in {r["game"] for r in rows} if has_own_profile(g)}
    pt_rows = [r for r in rows if r["path_tracing"] and r["frame_gen"] == "Kapalı"
               and r["game"] in pt_paired]
    dropped = sorted({r["game"] for r in rows
                      if r["path_tracing"] and r["frame_gen"] == "Kapalı"
                      and r["game"] not in pt_paired})
    if dropped:
        print(f"    temeli yetersiz, haric: {', '.join(dropped)}")
    if pt_rows:
        before = err(pt_rows, games, cpus, gpus)
        # Captured before the search, for the same reason stage 4 spells out:
        # the search mutates the live constant on every iteration, so reading
        # it afterwards returns the last value tried, not the starting one.
        # This line used to print a literal, which meant it reported a move
        # the constant had not made for several calibration rounds.
        previous = bc.PT_GPU_COST_MULT
        best = min(frange(1.5, 5.0, 0.02),
                   key=lambda v: (setattr(bc, "PT_GPU_COST_MULT", v),
                                  err(pt_rows, games, cpus, gpus))[1])
        bc.PT_GPU_COST_MULT = best
        print(f"    PT_GPU_COST_MULT: {previous} -> {best}   "
              f"({len(pt_rows)} olcum, {before:5.1f}% -> {err(pt_rows, games, cpus, gpus):5.1f}%)")

    print("\n=== ASAMA 3: ray tracing carpani ===")
    # Only games measured both with and without ray tracing can say anything
    # about its cost. Fitting across games that were *only* ever measured with
    # RT on lets their unknown base cost masquerade as an RT effect — the
    # multiplier then drifts to whatever compensates for those profiles, and
    # the two become impossible to separate.
    paired = {g for g in {r["game"] for r in rows}
              if any(r["game"] == g and not r["ray_tracing"] and not r["path_tracing"]
                     for r in rows)
              and any(r["game"] == g and r["ray_tracing"] and not r["path_tracing"]
                      for r in rows)}
    # Rows tagged as the game's most demanding RT preset are held out. The
    # model has one ray-tracing flag, so this multiplier is an average over
    # whatever presets the sources used, and one Extreme measurement — Forza
    # Horizon 6 reads 85 fps at High and 40 at Extreme on the same card — would
    # drag that average toward a setting most of the other rows were not using.
    # See scripts/add_rt_level.py.
    rt_rows = [r for r in rows
               if r["game"] in paired and r["ray_tracing"] and not r["path_tracing"]
               and r["frame_gen"] == "Kapalı"
               and (r.get("rt_level") or "") != "Extreme"]
    print(f"    kullanilan oyunlar: {sorted(paired) or 'yok'}")

    # A game with enough of its own ray-tracing rows gets its own multiplier.
    # One constant cannot cover Far Cry 6's 1.10x and Hitman's 3.46x: fitted
    # across both it lands at 2.72, the whole-model error rises 6.5% to 7.4%,
    # and the ray-tracing rows stay at 26% because it fits neither. The global
    # remains for the 147 games nothing has measured, which is what an average
    # is for — so it is fitted from the games that did *not* get their own,
    # and left alone rather than invented when none remain.
    own, per_game = {}, {}
    for g in sorted(paired):
        g_rows = [r for r in rt_rows if r["game"] == g]
        if len(g_rows) < MIN_RT_ROWS_FOR_OWN:
            continue
        before_g = err(g_rows, games, cpus, gpus)
        best_g = min(frange(0.8, 5.0, 0.02),
                     key=lambda v: (games[g].__setitem__("rt_gpu_mult", v),
                                    err(g_rows, games, cpus, gpus))[1])
        games[g]["rt_gpu_mult"] = best_g
        own[g] = best_g
        per_game[g] = (len(g_rows), before_g, err(g_rows, games, cpus, gpus))
    for g, v in own.items():
        n, b, a = per_game[g]
        print(f"    {g[:30]:30s} rt_gpu_mult = {v:.2f}   "
              f"({n} olcum, {b:5.1f}% -> {a:5.1f}%)")

    # The global is what 147 unmeasured games read, so it must not be refitted
    # from whatever the per-game pass left behind. Giving the well-measured
    # titles their own multiplier strips the global's basis down to two rows,
    # and two rows from one game is not an average across games.
    rest = [r for r in rt_rows if r["game"] not in own]
    rest_games = {r["game"] for r in rest}
    if rest and (len(rest) < MIN_RT_ROWS_FOR_GLOBAL or len(rest_games) < 2):
        print(f"    RT_GPU_COST_MULT: {bc.RT_GPU_COST_MULT} degismedi — geriye "
              f"{len(rest)} olcum / {len(rest_games)} oyun kaldi,")
        print(f"    esik {MIN_RT_ROWS_FOR_GLOBAL} olcum ve 2 oyun. 147 oyunun")
        print("    okudugu sayiyi bu kadar veriden oynatmak dogru degil.")
        rest = None          # distinct from [], which means "none were left"
    if rest:
        before = err(rest, games, cpus, gpus)
        previous = bc.RT_GPU_COST_MULT
        best = min(frange(1.1, 3.0, 0.02),
                   key=lambda v: (setattr(bc, "RT_GPU_COST_MULT", v),
                                  err(rest, games, cpus, gpus))[1])
        bc.RT_GPU_COST_MULT = best
        print(f"    RT_GPU_COST_MULT: {previous} -> {best}   "
              f"({len(rest)} olcum, {before:5.1f}% -> {err(rest, games, cpus, gpus):5.1f}%)")
    elif rest == [] and own:
        print(f"    RT_GPU_COST_MULT: {bc.RT_GPU_COST_MULT} degismedi — kendi")
        print("    carpani olmayan esli oyun kalmadi. Olculmemis 147 oyunun")
        print("    yedegi olarak duruyor; 3 oyundan ortalama uydurmak, hicbiri")
        print("    icin kanit olmayan bir sayiyi 147 oyuna yazmak olurdu.")

    print("\n=== ASAMA 4: frame generation ek yuku ===")
    fg_rows = [r for r in rows if r["frame_gen"] in ("2x", "3x", "4x")]
    if fg_rows:
        before = err(fg_rows, games, cpus, gpus)
        # Captured before the search, which mutates the live constant on every
        # iteration — reading it afterwards returns the last value tried.
        previous = dict(bc.FG_GPU_OVERHEAD)
        best = None
        for o2 in frange(0.05, 1.20, 0.05):
            for step in frange(0.02, 0.50, 0.02):
                bc.FG_GPU_OVERHEAD = {"2x": o2, "3x": o2 + step, "4x": o2 + 2 * step}
                e = err(fg_rows, games, cpus, gpus)
                if best is None or e < best[0]:
                    best = (e, o2, step)
        _, o2, step = best
        bc.FG_GPU_OVERHEAD = {"2x": o2, "3x": round(o2 + step, 3), "4x": round(o2 + 2 * step, 3)}
        after = err(fg_rows, games, cpus, gpus)
        # A value sitting on the edge of its own search range is not a fit, it
        # is the search running out of room. Widening the range once was worth
        # doing — the step moved off 0.20 and the error fell 26.0% to 21.9%.
        # Widening it again did not: the step ran to the new edge for two tenths
        # of a point, which is a flat objective wandering, not evidence. So a
        # boundary value that buys nothing is refused rather than adopted, and
        # the warning is acted on instead of merely printed.
        pinned = [n for n, v, lo, hi in (("2x baz", o2, 0.05, 1.20),
                                         ("adim", step, 0.02, 0.50))
                  if v <= lo + 1e-9 or v >= hi - 1e-9]
        if pinned and before - after < 1.0:
            bc.FG_GPU_OVERHEAD = previous
            print(f"    FG_GPU_OVERHEAD: degismedi {previous}   "
                  f"({len(fg_rows)} olcum, {before:5.1f}%)")
            print(f"    UYARI: {', '.join(pinned)} arama sinirinda ve kazanc "
                  f"{before - after:.1f} puan — sinir degeri benimsenmedi. "
                  f"Tek merdivenle bu parametre tanimlanamiyor.")
        else:
            print(f"    FG_GPU_OVERHEAD: {bc.FG_GPU_OVERHEAD}   "
                  f"({len(fg_rows)} olcum, {before:5.1f}% -> {after:5.1f}%)")
            if pinned:
                print(f"    UYARI: {', '.join(pinned)} arama araliginin sinirinda — "
                      f"deger fit degil, sinir.")

    # Games measured only with ray tracing or frame generation on could not be
    # fitted in stage 1 — their baseline never existed. Now that the global
    # multipliers are calibrated, fit them through those instead of leaving
    # them on a cloned profile.
    print("\n=== ASAMA 5: sadece RT/FG ile olculmus oyunlar ===")
    # Games whose stage-1 fit could not separate the two costs come back here,
    # because this pass sees their ray-traced and frame-generated rows too and
    # may well be able to. Alan Wake 2 is why: relaxing stage 1 to accept a
    # single row let it claim a fit from one RTX 5090 reading, which then kept
    # it out of a pass that had four rows across three resolutions for it, and
    # its held-out row went to +253%.
    weak = {n for n, v in fitted.items() if not v[5]}
    remaining = ({r["game"] for r in rows} - set(fitted)) | weak
    if remaining:
        leftover_rows = [r for r in rows if r["game"] in remaining]
        extra = fit_game_costs(leftover_rows, games, cpus, gpus, use_all_rows=True)
        fitted.update(extra)
        if not extra:
            print("    (uygun oyun yok)")
    else:
        print("    (hepsi zaten kalibre)")

    print("\n=== ASAMA 6: sadece serbest oyunla olculmus oyunlar ===")
    print(f"    (en az {MIN_GAMEPLAY_ROWS} satir, {MIN_GAMEPLAY_CARDS} kart, ve "
          f"{MIN_BENCH_ROWS_FOR_OWN}'ten az benchmark satiri olan oyunlar)")
    gameplay_fit = fit_from_gameplay(fitted, games, cpus, gpus)
    if not gameplay_fit:
        print("    (uygun oyun yok)")

    print("\n=== ASAMA 7: sahne carpani (benchmark dongusu -> serbest oyun) ===")
    benchmark_games = set(fitted) - set(gameplay_fit)
    scene_factor, _, _ = fit_scene_factor(benchmark_games, games, cpus, gpus)

    print("\n=== SONUC ===")
    print(f"  toplam hata: {err(rows, games, cpus, gpus):5.1f}%")
    report_gpu_identifiability(rows, games, cpus, gpus)

    print("\n=== balance_config.py icin ===")
    print(f"  RT_GPU_COST_MULT = {bc.RT_GPU_COST_MULT}")
    print(f"  PT_GPU_COST_MULT = {bc.PT_GPU_COST_MULT}")
    print(f"  FG_GPU_OVERHEAD  = {bc.FG_GPU_OVERHEAD}")

    if apply_changes:
        conn = db_manager.get_connection()
        cur = conn.cursor()
        if "preset_gpu_exp" not in {r[1] for r in cur.execute("PRAGMA table_info(games)")}:
            cur.execute("ALTER TABLE games ADD COLUMN preset_gpu_exp REAL")
            print("  yeni sutun: games.preset_gpu_exp REAL")
        # Cleared and rewritten, so a game that loses its evidence loses its
        # override instead of keeping a stale one.
        cur.execute("UPDATE games SET preset_gpu_exp=NULL")
        for name, v in preset_own.items():
            cur.execute("UPDATE games SET preset_gpu_exp=? WHERE name=?",
                        (round(v, 4), name))
        for name, (gc, cc, *_rest) in fitted.items():
            cur.execute("UPDATE games SET gpu_cost=?, cpu_cost=? WHERE name=?",
                        (round(gc, 4), round(cc, 4), name))
        # Where a game's cost came from, so the reports can keep a number that was
        # fitted to a row apart from one that was predicted. Rewritten every run.
        if "cost_source" not in {r[1] for r in cur.execute("PRAGMA table_info(games)")}:
            cur.execute("ALTER TABLE games ADD COLUMN cost_source TEXT")
            print("  yeni sutun: games.cost_source TEXT")
        if "scene_factor" not in {r[1] for r in cur.execute("PRAGMA table_info(games)")}:
            cur.execute("ALTER TABLE games ADD COLUMN scene_factor REAL")
            print("  yeni sutun: games.scene_factor REAL")
        cur.execute("UPDATE games SET scene_factor=NULL")
        if scene_factor != 1.0:
            for name in benchmark_games:
                cur.execute("UPDATE games SET scene_factor=? WHERE name=?", (scene_factor, name))
        cur.execute("UPDATE games SET cost_source=NULL")
        for name in fitted:
            cur.execute("UPDATE games SET cost_source='benchmark' WHERE name=?", (name,))
        for name, (gc, cc, *_rest) in gameplay_fit.items():
            cur.execute("UPDATE games SET gpu_cost=?, cpu_cost=?, cost_source='gameplay'"
                        " WHERE name=?", (round(gc, 4), round(cc, 4), name))
        # Written only for games that earned one. Everything else stays NULL
        # and reads the global, so a later batch that measures a game's ray
        # tracing changes that game and nothing else.
        for name, v in own.items():
            cur.execute("UPDATE games SET rt_gpu_mult=? WHERE name=?",
                        (round(v, 4), name))
        conn.commit()
        conn.close()
        print(f"\n  {len(fitted)} oyun profili yazildi. "
              f"balance_config.py'yi yukaridaki degerlerle elle guncelleyin.")
    else:
        print("\n  (kuru calisma — yazmak icin --apply)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    main(ap.parse_args().apply)
