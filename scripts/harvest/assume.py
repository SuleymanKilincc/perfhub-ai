"""
State, once per video, what the video does not say.

    python scripts/harvest/assume.py <video id> ram_gb=64 ray_tracing=0 upscaling=Native

A comparison video gives the CPU in its title and nothing about system RAM, and its
captions name an upscaler only when there is one. The loader refuses a row that is
missing either, correctly: the alternative is guessing. This is the place the guess
is made *by a person, in the open*: the values are written into the rows that lack
them and each such row records which fields were filled in (`assumed`), so the review
page shows it and a row's provenance is never "the model said so".

  - Only fields that are empty are filled; nothing the model read is overwritten.
  - `upscaling=...` is filled only where the on-screen caption names no upscaler
    either ("Native" is what a caption that lists DLAA when it is on means by silence;
    say so only for a video whose captions behave like that).
  - `"game:Path of Exile=Path of Exile 2"` renames a game the model wrote incompletely
    (the video's chapter list says "2"); the original is kept in `original_game`.
    The matcher refuses names that differ from the catalogue by a digit, so this is
    how a person says which one is meant.
  - `dlss_mode=Quality` says which mode a video's bare "DLSS" captions mean. It rewrites only
    a DLSS value that names no mode; "DLSS Performance" stays, and the model's own words are
    kept in `original_upscaling`. Say it only for a video you have checked.
  - `only="Warframe,Marvel Rivals"` limits every assumption below to those games (the
    model's names or the catalogue's); the other rows of the video stay untouched and held
    back, which keeps the review queue to the games you chose.
  - `"preset:ARK: Survival Ascended|Epic=Ultra"` says what a game's own preset name means in
    the engine's ladder (Very Low ... Ultra, Extreme). The engine takes a preset as written,
    so this is a person's reading, kept in `original_preset` and shown as assumed.
  - `scene:F1 25=benchmark` says a game's chart is the game's built-in benchmark (the chart
    header says so). Only a person can say it; the loader never takes the model's claim.
  - Running it again with different values replaces the previous assumption.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harvest_lib as lib

NUMERIC = {"ram_gb": float, "ray_tracing": int}
TEXT = {"upscaling", "frame_gen", "cpu"}


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    vid, pairs = lib.video_id(sys.argv[1]), sys.argv[2:]
    want, names, mode, only, presets, scenes = {}, {}, None, None, {}, {}
    for p in pairs:
        if p.startswith("game:"):      # game:<name the model wrote>=<catalogue name>
            old, _, new = p[5:].partition("=")
            names[old.strip().lower()] = new.strip()
            continue
        if p.startswith("preset:"):    # preset:<game>|<name in the game>=<engine preset>
            left, _, new = p[7:].partition("=")
            game, _, old = left.partition("|")
            if new.strip() not in ("Very Low", "Low", "Medium", "High", "Ultra", "Extreme"):
                sys.exit(f"  '{new}' is not an engine preset")
            presets[(game.strip().lower(), old.strip().lower())] = new.strip()
            continue
        if p.startswith("scene:"):     # scene:<game>=benchmark
            game, _, v = p[6:].partition("=")
            if v.strip() != "benchmark":
                sys.exit("  only scene:<game>=benchmark can be stated here")
            scenes[game.strip().lower()] = "benchmark"
            continue
        k, _, v = p.partition("=")
        if k == "only":
            only = {g.strip().lower() for g in v.split(",") if g.strip()}
        elif k == "dlss_mode":
            if v not in ("Quality", "Balanced", "Performance", "Ultra Performance"):
                sys.exit(f"  dlss_mode '{v}' is not a DLSS mode")
            mode = v
        elif k in NUMERIC:
            want[k] = NUMERIC[k](v)
        elif k in TEXT:
            want[k] = v
        else:
            sys.exit(f"  cannot assume '{k}' (allowed: dlss_mode, only, "
                     f"{', '.join(sorted(NUMERIC) + sorted(TEXT))})")
    path = os.path.join(lib.QUEUE, f"{vid}.json")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)

    filled = {k: 0 for k in want}
    moded = mapped = scened = touched = 0
    for r in doc["rows"]:
        prior = r.pop("assumed", [])
        if "original_upscaling" in r:      # an earlier DLSS-mode assumption is withdrawn too
            r["upscaling"] = r.pop("original_upscaling")
            prior = [k for k in prior if k != "upscaling"]
        if "original_preset" in r:
            r["preset"] = r.pop("original_preset")
        r.pop("scene_decided", None)
        # An earlier assumption is withdrawn first, so re-running replaces it. 'preset' and
        # 'scene' were restored above and must not be blanked: they hold the model's reading.
        for k in prior:
            if k not in ("preset", "scene"):
                r[k] = None
        done = []
        if r.get("original_game"):         # withdraw an earlier alias
            r["game"] = r.pop("original_game")
        if (r.get("game") or "").strip().lower() in names:
            r["original_game"] = r["game"]
            r["game"] = names[r["game"].strip().lower()]
            done.append("game")
        if only is not None and ((r.get("game") or "").strip().lower() not in only
                                 and (r.get("original_game") or "").strip().lower() not in only):
            continue
        touched += 1
        key = ((r.get("game") or "").strip().lower(), (r.get("preset") or "").strip().lower())
        if key in presets:
            r["original_preset"], r["preset"] = r["preset"], presets[key]
            done.append("preset")
            mapped += 1
        if (r.get("game") or "").strip().lower() in scenes:
            r["scene_decided"] = "benchmark"
            done.append("scene")
            scened += 1
        for k, v in want.items():
            if r.get(k) not in (None, ""):
                continue
            cap = r.get("caption_text")
            if k == "upscaling" and lib.norm_upscaling(lib._caption_upscaler(cap)):
                continue     # the caption names one; resolve() reads it from there
            if k == "ray_tracing" and lib._caption_rt(cap) is not None:
                continue
            if k == "frame_gen" and lib._caption_fg(cap) is not None:
                continue
            r[k] = v
            done.append(k)
            filled[k] += 1
        if mode and "dlss" in (r.get("upscaling") or "").lower() \
                and not lib.norm_upscaling(r.get("upscaling")) \
                and not lib.norm_upscaling(lib._caption_upscaler(r.get("caption_text"))):
            r["original_upscaling"] = r["upscaling"]
            r["upscaling"] = f"DLSS {mode}"
            done.append("upscaling")
            moded += 1
        if done:
            r["assumed"] = done
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    print(f"  {vid}: " + ", ".join(f"{k}={want[k]} filled in {n} rows" for k, n in filled.items())
          + (f", DLSS -> DLSS {mode} in {moded} rows" if mode else "")
          + (f", {mapped} presets mapped" if presets else "")
          + (f", {scened} rows marked built-in benchmark" if scenes else "")
          + (f"; limited to {touched} rows of {len(doc['rows'])}" if only is not None else ""))


if __name__ == "__main__":
    main()
