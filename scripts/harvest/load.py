"""
Write the approved rows to the benchmarks table.

    python scripts/harvest/load.py            # dry run: what would be added, and what is held back
    python scripts/harvest/load.py --apply

Only rows a person approved, and only those that map completely onto the catalogue
(no unresolved name, preset, upscaler, RAM or ray-tracing state). A row that
cannot be loaded as it stands is listed with the reason rather than patched with a
guess: the loader's job is to refuse, and the reason is the to-do list.

Free gameplay goes in as scene='gameplay' and is held out of every fit, as it has
been since batch 12; only a video that says it is the game's built-in benchmark
loop is loaded as a benchmark. 1% lows are kept only when the row's fps_source is
a caption or chart: an overlay's running low is a figure at one instant of a clip.
Run the usual follow-up afterwards (calibrate_engine, export_engine_data,
update_readme_figures, conformance_test).
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harvest_lib as lib

from core import db_manager


def main(apply_changes):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cat = lib.Catalogue()
    decisions = lib.load_decisions()
    have = lib.existing_keys()
    conn = db_manager.get_connection()
    cur = conn.cursor()

    approved = held = dup = added = 0
    for item in lib.load_queue():
        dec = decisions.get(item["id"])
        if not dec or dec["decision"] != "approve":
            continue
        approved += 1
        row = {**item["row"], **{k: v for k, v in (dec.get("override") or {}).items()
                                 if v is not None}}
        res, problems = lib.resolve(row, cat)
        if problems or not res["cpu"]:
            held += 1
            why = problems + ([] if res["cpu"] or any(x.startswith("cpu") for x in problems)
                              else ["CPU not stated in the video"])
            print(f"  held back  {item['id']:18s} {row.get('game')} / {row.get('gpu')}: "
                  + "; ".join(why))
            continue
        key = lib.row_key(res)
        if key in have:
            dup += 1
            continue
        have.add(key)
        # `benchmark` rows are fitted, so they enter the fits; that must be a person's
        # decision (override scene=benchmark), never the model's claim. A model said
        # "benchmark_loop" for six rows of a free-gameplay video, and the review page did
        # not make it obvious. Default: gameplay, which every fit leaves out.
        # `assume.py scene:<game>=benchmark` is the same decision made once for a game's
        # chart (its header says "Built-In Benchmark"), recorded in the row as `scene_decided`.
        scene = ("benchmark" if ((dec.get("override") or {}).get("scene") == "benchmark"
                                 or row.get("scene_decided") == "benchmark")
                 else "gameplay")
        # A 1% low is kept only for a benchmark run whose own caption or chart states it.
        # In free gameplay the only low on screen is the overlay's running figure at one
        # instant of the clip (batch 22's rule), whatever the average's source was.
        low = (row.get("low_1pct_fps")
               if scene == "benchmark" and row.get("fps_source") in ("caption", "chart")
               else None)
        added += 1
        print(f"  {'add ' if apply_changes else 'would add'} {res['game'][:26]:26s} "
              f"{res['gpu'][-22:]:22s} {res['resolution']:5s} {res['settings']:8s} "
              f"{res['upscaling']:14s} {row['avg_fps']:6.0f} fps  [{scene}]")
        if apply_changes:
            cur.execute(
                "INSERT INTO benchmarks (game, cpu, gpu, resolution, settings, upscaling,"
                " frame_gen, ray_tracing, path_tracing, ray_reconstruction, ram_gb, fps_avg,"
                " fps_1pct_low, vram_measured_gb, vram_measured_kind, scene, source, verified)"
                " VALUES (?,?,?,?,?,?,?,?,0,0,?,?,?,?,?,?,?,1)",
                (res["game"], res["cpu"], res["gpu"], res["resolution"], res["settings"],
                 res["upscaling"], res["frame_gen"], int(bool(res["ray_tracing"])),
                 int(res["ram_gb"]), row["avg_fps"], low,
                 row.get("vram_gb"), "allocated" if row.get("vram_gb") else None,
                 scene, f"h-{item['video_id']}"))
    print(f"\n  {approved} approved: {added} {'added' if apply_changes else 'to add'}, "
          f"{held} held back, {dup} already in the table")
    if apply_changes:
        conn.commit()
        print("  next: calibrate_engine.py --apply, export_engine_data.py, "
              "update_readme_figures.py, conformance_test.py")
    else:
        print("  (dry run — pass --apply to write)")
    conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    main(ap.parse_args().apply)
