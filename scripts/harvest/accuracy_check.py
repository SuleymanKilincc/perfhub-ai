"""
How often is the transcription wrong? Measure it before trusting it.

The harvesting plan rests on one claim — that a structured-output model reads
these videos accurately enough for a person to only confirm. The project has
direct evidence against taking that on faith (the batch-20 chart summary), and it
also holds something most pipelines lack: videos whose values were already read
by hand, from screenshots, and loaded. So run the extractor on one of those and
compare.

    python scripts/harvest/extract.py <url of a video already loaded by hand>
    python scripts/harvest/accuracy_check.py <video id> --truth-batch 23
    python scripts/harvest/accuracy_check.py <video id> --truth-batch 22

Reports, per row the hand-read set has:
  found        did the model produce a row for this game, card and resolution
  exact        its average matches the hand reading
  within 2     within 2 fps (a running overlay average legitimately differs a little)
  wrong        found, but off by more than that: the number that decides whether the
               review step can be a confirmation or has to be a real re-reading
and the rows the model produced that the hand-read set does not have (invented,
or real rows nobody loaded; a person must look).

A pipeline is only worth keeping if `wrong` is small and `invented` is small.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harvest_lib as lib


def truth_from_batch(n):
    sys.path.insert(0, os.path.join(lib.ROOT, "scripts"))
    if n == 23:
        import load_benchmarks_23 as b
        rows = []
        for game, res, rt, ts, f16, f8 in b.ROWS:
            rows += [{"game": game, "gpu": b.G16, "resolution": res, "avg": f16,
                      "settings": "High", "upscaling": "DLSS Quality"},
                     {"game": game, "gpu": b.G8, "resolution": res, "avg": f8,
                      "settings": "High", "upscaling": "DLSS Quality"}]
        return rows
    if n == 22:
        import load_benchmarks_22 as b
        rows = []
        for game, (preset, ups, rt, ts, fps) in b.CLIPS.items():
            for gpu, f in zip((b.G5060, b.G8, b.G16), fps):
                rows.append({"game": game, "gpu": gpu, "resolution": "1440p", "avg": f,
                             "settings": preset, "upscaling": ups})
        return rows
    sys.exit(f"  no truth set for batch {n}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video_id")
    ap.add_argument("--truth-batch", type=int, required=True)
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with open(os.path.join(lib.QUEUE, f"{args.video_id}.json"), encoding="utf-8") as f:
        doc = json.load(f)
    cat = lib.Catalogue()
    got = {}
    for r in doc["rows"]:
        res, _ = lib.resolve(r, cat)
        if res["game"] and res["gpu"] and res["resolution"]:
            got.setdefault((res["game"], res["gpu"], res["resolution"], res["settings"],
                            res["upscaling"]), []).append(r)

    truth = truth_from_batch(args.truth_batch)
    # Preset and upscaler are part of the key: a row for the right game and card at a
    # setting the hand-read set does not have is not a match, it is an extra row.
    keys = {(t["game"], t["gpu"], t["resolution"], t["settings"], t["upscaling"])
            for t in truth}
    found = exact = near = wrong = 0
    print(f"  {'game':28s} {'card':14s} {'res':5s} {'hand':>5s} {'model':>6s}")
    for t in truth:
        k = (t["game"], t["gpu"], t["resolution"], t["settings"], t["upscaling"])
        rs = got.get(k)
        if not rs:
            print(f"  {t['game'][:28]:28s} {t['gpu'][-14:]:14s} {t['resolution']:5s} "
                  f"{t['avg']:5d}    --  (not found)")
            continue
        found += 1
        m = rs[0]["avg_fps"]
        d = abs(m - t["avg"]) if isinstance(m, (int, float)) else 1e9
        exact += d == 0
        near += d <= 2
        wrong += d > 2
        flag = "" if d <= 2 else "  <-- WRONG"
        dup = f"  ({len(rs)} rows!)" if len(rs) > 1 else ""
        print(f"  {t['game'][:28]:28s} {t['gpu'][-14:]:14s} {t['resolution']:5s} "
              f"{t['avg']:5d} {m!s:>6s}{flag}{dup}")
    extra = [k for k in got if k not in keys]
    n = len(truth)
    print(f"\n  hand-read rows: {n}")
    print(f"  found {found} ({found / n:.0%}) · exact {exact} · within 2 fps {near} · "
          f"wrong {wrong} ({wrong / max(found, 1):.0%} of those found)")
    print(f"  rows the model made that the hand-read set lacks: {len(extra)}")
    for k in extra[:12]:
        print(f"    {k[0]} / {k[1][-20:]} / {k[2]} {k[3]} {k[4]}  "
              f"-> {got[k][0].get('avg_fps')} fps at {got[k][0].get('timestamp')}")
    print(f"  dropped by extract.py for no timestamp: {doc.get('dropped_no_timestamp', 0)}")


if __name__ == "__main__":
    main()
