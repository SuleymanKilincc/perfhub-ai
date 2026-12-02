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
    want, names = {}, {}
    for p in pairs:
        if p.startswith("game:"):      # game:<name the model wrote>=<catalogue name>
            old, _, new = p[5:].partition("=")
            names[old.strip().lower()] = new.strip()
            continue
        k, _, v = p.partition("=")
        if k in NUMERIC:
            want[k] = NUMERIC[k](v)
        elif k in TEXT:
            want[k] = v
        else:
            sys.exit(f"  cannot assume '{k}' (allowed: {', '.join(sorted(NUMERIC) + sorted(TEXT))})")
    path = os.path.join(lib.QUEUE, f"{vid}.json")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)

    filled = {k: 0 for k in want}
    for r in doc["rows"]:
        # An earlier assumption is withdrawn first, so re-running replaces it.
        for k in r.pop("assumed", []):
            r[k] = None
        done = []
        if r.get("original_game"):         # withdraw an earlier alias
            r["game"] = r.pop("original_game")
        if (r.get("game") or "").strip().lower() in names:
            r["original_game"] = r["game"]
            r["game"] = names[r["game"].strip().lower()]
            done.append("game")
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
        if done:
            r["assumed"] = done
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    print(f"  {vid}: " + ", ".join(f"{k}={want[k]} filled in {n} rows" for k, n in filled.items()))


if __name__ == "__main__":
    main()
