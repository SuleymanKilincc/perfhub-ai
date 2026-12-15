"""
Shared pieces of the measurement-harvesting pipeline.

    extract.py   a YouTube URL  -> rows the model read from the video   (harvest/queue/)
    review.py    a local page   -> a person approves, edits or rejects each row
    load.py      approved rows  -> the benchmarks table (dry run unless --apply)

The pipeline exists because reading benchmark videos by hand is the project's
bottleneck. It does not remove the person from the loop, and that is deliberate:
the one time a model summary was loaded unchecked (batch 20), it returned a
chart with two cards missing, one listed twice, and a 1%-low ratio that was too
regular to be measured. Every number was plausible. Plausibility is what a
hallucination looks like, so no check that asks "is this close to what we
expect" can catch it — see `annotate` for why the engine is used to *rank* rows
and never to accept or reject them.

No third-party packages: the Gemini REST endpoint and the standard library are
enough, and the tool should not need installing.
"""
import difflib
import json
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(ROOT)

DATA = os.path.join(ROOT, "harvest")          # gitignored: queue, raw responses, decisions
QUEUE = os.path.join(DATA, "queue")
DECISIONS = os.path.join(DATA, "decisions.jsonl")

# --- what the model is asked for ---------------------------------------------------

_STR = {"type": "string", "nullable": True}
_NUM = {"type": "number", "nullable": True}

ROW_SCHEMA = {
    "type": "object",
    "properties": {
        "game": _STR,
        "gpu": _STR,
        "cpu": _STR,
        "ram_gb": _NUM,
        "resolution": _STR,
        "preset": _STR,
        "upscaling": _STR,
        "frame_gen": _STR,
        "ray_tracing": {"type": "boolean", "nullable": True},
        "avg_fps": _NUM,
        "low_1pct_fps": _NUM,
        "fps_source": {"type": "string", "enum": ["caption", "overlay_average", "chart", "other"]},
        "vram_gb": _NUM,
        "scene": {"type": "string", "enum": ["benchmark_loop", "free_gameplay", "unknown"]},
        "timestamp": {"type": "string", "description": "mm:ss where the FPS number is on screen"},
        "caption_text": {"type": "string", "description": "the settings caption, verbatim"},
        "evidence": {"type": "string", "description": "what exactly was on screen"},
    },
    "required": ["game", "gpu", "avg_fps", "timestamp", "evidence"],
}
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {"type": "array", "items": ROW_SCHEMA},
        "unreadable": {"type": "array", "items": {"type": "string"},
                       "description": "things that look like data but could not be read"},
    },
    "required": ["rows"],
}

PROMPT = """You are transcribing benchmark results from a video. Transcribe, do not estimate.

One row per game x resolution x graphics card x settings preset x upscaler x ray-tracing x
frame-generation combination. In a side-by-side comparison, one row per card.

Rules, each of which exists because of a real failure:
- `gpu` is the card's full name INCLUDING its memory size whenever the same chip is sold in
  more than one size ("RTX 5060 Ti 8GB", "RTX 5060 Ti 16GB", "RTX 4060 Ti 16GB"). Many videos
  are exactly an 8 GB against 16 GB comparison: the size is on the label, the overlay or the
  title, and a row that only says "RTX 5060 Ti" cannot be used. If the screen does not say
  which card is which, put the rows in `unreadable` instead of guessing.
- `timestamp` is the mm:ss at which the FPS number is visible on screen. A row with no
  timestamp you can point to is a row you invented; leave it out.
- If a value is not written on screen or on a chart, return null for it. Never estimate,
  interpolate, or fill in a pattern. A missing value is worth more than a plausible one.
- `fps_source`: if the video shows both a large caption average and an overlay's running
  average, use the caption and say so. They can disagree by 10+ fps in the same frame.
- `caption_text` is the settings caption copied exactly as shown. `preset` is the preset
  NAME as written ("Ultra", "Overkill", "Epic"), not your reading of it.
- For bar charts: only rows whose label AND number you can read. If a label is hidden
  behind the player controls, put it in `unreadable`. Never list a card twice.
- `scene`: benchmark_loop only if the video says it is the game's built-in benchmark.
  Otherwise free_gameplay.
- `evidence`: one sentence on what was on screen, so a person can check the row in seconds.
"""


def video_id(url):
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/shorts/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else re.sub(r"\W+", "_", url)[:40]


def parse_timestamp(ts):
    """'12:38' -> 758, '1:02:03' -> 3723, anything else -> None."""
    parts = re.findall(r"\d+", ts or "")
    if not 1 <= len(parts) <= 3 or not re.fullmatch(r"[\d:\s.]+", ts or ""):
        return None
    secs = 0
    for p in parts:
        secs = secs * 60 + int(p)
    return secs


# --- turning what a person would write into what the catalogue says -----------------

_PRESET = {
    "very low": "Very Low", "lowest": "Very Low", "low": "Low", "medium": "Medium",
    "med": "Medium", "high": "High", "ultra": "Ultra", "very high": "Ultra",
    "ultra high": "Ultra", "max": None, "maxed": None, "extreme": "Extreme",
    "overkill": "Extreme", "psycho": None, "epic": None, "custom": None,
}
_RES = [(r"3840|2160|\b4\s*k\b|uhd", "4k"), (r"2560|1440|\bqhd\b|\b2\s*k\b", "1440p"),
        (r"1920|1080|\bfhd\b", "1080p"), (r"7680|4320|\b8\s*k\b", "8k")]


def norm_resolution(s):
    s = (s or "").lower()
    for pat, out in _RES:
        if re.search(pat, s):
            return out
    return None


def norm_preset(s):
    return _PRESET.get(re.sub(r"\s+", " ", (s or "").strip().lower()))


def norm_upscaling(s):
    """An empty value is "not stated", never "Native": reading silence as an answer is
    how a DLAA row (caption: "EXTREME PRESET, DLAA", field left null by the model) became
    a Native one. Native has to be said, by the field or by the caption."""
    s = (s or "").lower()
    if not s.strip():
        return None
    if "dlaa" in s or re.search(r"dlss\s*(aa|native)", s):
        # "DLAA NATIVE" is DLAA: native resolution, with the AA pass. "DLSS AA" and
        # "DLSS Native" are how some games' menus (Kingdom Come 2, Borderlands 4) say it.
        return "DLAA"
    if re.search(r"\b(native|off|none|taa|no upscal|disabled)", s):
        return "Native"
    tech = "DLSS" if "dlss" in s else "FSR" if "fsr" in s else "XeSS" if "xess" in s else None
    if not tech:
        return None
    for key, name in (("ultra performance", "Ultra Performance"), ("performance", "Performance"),
                      ("balanced", "Balanced"), ("quality", "Quality")):
        if key in s:
            return f"{tech} {name}"
    return None


def _caption_upscaler(caption):
    """The upscaler words in a settings caption, or '' when it names none."""
    m = re.search(r"dlaa|dlss\s*(?:aa|native)|(?:dlss|fsr|xess)[\w /.()]*?(?:ultra performance|"
                  r"performance|balanced|quality)|no upscaling|upscaling (?:off|disabled)|"
                  r"native res\w*|\bnative\b", (caption or "").lower())
    return m.group(0) if m else ""


def _caption_rt(caption):
    """Ray tracing as the caption states it: False, True, or None when it is silent."""
    c = (caption or "").lower()
    if re.search(r"\bno (?:rt|ray ?tracing)\b|\b(?:rt|ray ?tracing) (?:off|disabled)\b", c):
        return False
    if re.search(r"\b(?:rt|ray ?tracing) (?:on|low|medium|high|ultra|static|psycho|"
                 r"overdrive)\b|path ?tracing", c):
        return True
    return None


def _caption_fg(caption):
    """Frame generation as the caption states it ('Kapalı', '2x'...), or None if silent."""
    c = (caption or "").lower()
    if re.search(r"frame ?gen(?:eration)?\s*(?:off|disabled)|no frame ?gen", c):
        return "Kapalı"
    m = re.search(r"([234])\s*x\s*(?:frame ?gen|fg|mfg)|frame ?gen(?:eration)?\s*([234])\s*x", c)
    return f"{m.group(1) or m.group(2)}x" if m else None


def norm_frame_gen(s):
    """Empty is "not stated", as for the upscaler: it is read from the caption or held."""
    s = (s or "").lower()
    if not s.strip():
        return None
    if re.search(r"\b(off|none|no)\b|kapal", s):   # "Kapalı" is the catalogue's own word
        return "Kapalı"
    m = re.search(r"([234])\s*x", s)
    return f"{m.group(1)}x" if m else None


_ROMAN = {"ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
          "xi": 11, "xii": 12, "xiii": 13, "xiv": 14, "xv": 15, "xvi": 16}


class Catalogue:
    def __init__(self):
        from core import db_manager
        self.games = {g["name"]: dict(g) for g in db_manager.get_all_games()}
        self.cpus = {c["name"]: dict(c) for c in db_manager.get_all_cpus()}
        self.gpus = {g["name"]: dict(g) for g in db_manager.get_all_gpus()}

    @staticmethod
    def _key(s):
        s = (s or "").lower().strip()
        # Strip every leading vendor/brand word ("Intel Core i9-13900K" and
        # "i9-13900K" are the same part), not just the first one.
        while True:
            t = re.sub(r"^(nvidia|geforce|amd|radeon|intel|core|ryzen)\s+", "", s)
            if t == s:
                break
            s = t
        # A roman numeral is a number: "Kingdom Come: Deliverance II" is the second game, and
        # fuzzy matching used to hand it the first one because neither name held a digit.
        s = re.sub(r"(?<![a-z0-9])(xvi|xv|xiv|xiii|xii|xi|x|ix|viii|vii|vi|v|iv|iii|ii)(?![a-z0-9])",
                   lambda m: str(_ROMAN[m.group(1)]), s)
        return re.sub(r"[^a-z0-9]", "", s)

    def match(self, name, table):
        """(catalogue name | None, why-not). Ambiguity is refused, never guessed."""
        if not name:
            return None, "missing"
        k = self._key(name)
        hits = [n for n in table if self._key(n) == k]
        if len(hits) == 1:
            return hits[0], None
        if not hits:
            # "RTX 4060 Ti" against a catalogue that holds the 8 and 16 GB variants.
            variants = [n for n in table if self._key(n).startswith(k) and
                        re.fullmatch(r"\d+gb", self._key(n)[len(k):] or "x")]
            if len(variants) > 1:
                return None, f"ambiguous memory variant: {', '.join(variants)}"
            close = difflib.get_close_matches(k, [self._key(n) for n in table], 1, 0.93)
            # A near match that differs in a digit is a different title, not a typo:
            # "Black Ops 7" is 0.96 similar to "Black Ops 6", and "Path of Exile" to
            # "Path of Exile 2". Refuse; a person names the intended game explicitly.
            if close and re.sub(r"\D", "", close[0]) == re.sub(r"\D", "", k):
                return [n for n in table if self._key(n) == close[0]][0], None
            return None, "not in catalogue"
        return None, f"ambiguous: {', '.join(hits)}"

    _PARTNER = (r"palit|sapphire|gigabyte|asus|msi|zotac|xfx|powercolor|pny|inno3d|gainward|"
                r"galax|colorful|asrock|nitro\+?|pulse|infinity\s*3|aero(\s*oc)?|gaming(\s*oc)?|"
                r"eagle|windforce|ventus|tuf|rog|strix|dual|hellhound|reaper|fighter|challenger|"
                r"twin\s*edge|prime|founders\s*edition|oc")

    def match_gpu(self, name):
        """A board maker's name and a memory size are not different chips. "Palit GeForce RTX
        5070 Infinity 3 12GB" is an RTX 5070, and "RTX 5060 8GB" is the catalogue's RTX 5060 -
        but only when the size agrees with what the catalogue says that chip carries, so a
        misread "RTX 5060 16GB" is refused, not renamed."""
        got, why = self.match(name, self.gpus)
        if got or not name:
            return got, why
        s = re.sub(r"(?<!\w)(" + self._PARTNER + r")(?!\w)", " ", name, flags=re.I)
        s = re.sub(r"\s+", " ", s).strip()
        m = re.search(r"\s*\b(\d+)\s*gb\s*$", s, flags=re.I)
        size = int(m.group(1)) if m else None
        bare = s[:m.start()].strip() if m else s
        for cand in (s, bare):
            got2, why2 = self.match(cand, self.gpus)
            if got2:
                if size is not None and self.gpus[got2].get("vram") not in (None, size) \
                        and self._key(got2) == self._key(bare):
                    return None, (f"memory size {size} GB does not match the catalogue's "
                                  f"{got2} ({self.gpus[got2]['vram']} GB)")
                return got2, None
        return None, why


def resolve(row, cat):
    """Map one model row onto catalogue vocabulary. `problems` lists what could not be."""
    problems = []
    out = {"game": None, "gpu": None, "cpu": None}
    for field, table in (("game", cat.games), ("gpu", cat.gpus), ("cpu", cat.cpus)):
        got, why = (cat.match_gpu(row.get(field)) if field == "gpu"
                    else cat.match(row.get(field), table))
        out[field] = got
        if why and not (field == "cpu" and why == "missing"):
            problems.append(f"{field} '{row.get(field)}': {why}")
    out["resolution"] = norm_resolution(row.get("resolution"))
    out["settings"] = norm_preset(row.get("preset"))
    caption = row.get("caption_text")
    g = cat.games.get(out["game"]) if out["game"] else None
    verified = bool(g and g.get("flags_verified"))
    derived = []
    # For each of these the order is: what the model read in the field, what the on-screen
    # caption says, and only then what the catalogue knows about the game, and only when
    # the catalogue's flags for it were checked. Anything still empty is held back.
    out["upscaling"] = (norm_upscaling(row.get("upscaling"))
                        or norm_upscaling(_caption_upscaler(caption)))
    if out["upscaling"] is None and verified and not (
            g["supports_dlss"] or g["supports_fsr"] or g["supports_xess"]):
        out["upscaling"] = "Native"
        derived.append("upscaling Native: the catalogue lists no upscaler for this game")
    out["frame_gen"] = norm_frame_gen(row.get("frame_gen")) or _caption_fg(caption)
    for k, label in (("resolution", "resolution"), ("settings", "preset"),
                     ("upscaling", "upscaling"), ("frame_gen", "frame generation")):
        if out[k] is None:
            problems.append(f"{label} '{row.get(label if k != 'settings' else 'preset')}' "
                            "not understood")
    out["ram_gb"] = row.get("ram_gb")
    if out["ram_gb"] is None:
        problems.append("RAM not stated")
    rt = row.get("ray_tracing")
    if rt is None:
        rt = _caption_rt(caption)
    if rt is None and verified and not g["supports_rt"]:
        rt = False
        derived.append("ray tracing off: the game has no ray tracing (catalogue)")
    out["ray_tracing"] = rt
    if rt is None:
        problems.append("ray tracing not stated")
    out["derived"] = derived

    avg, low = row.get("avg_fps"), row.get("low_1pct_fps")
    if not isinstance(avg, (int, float)) or avg <= 0:
        problems.append("no average FPS")
    if isinstance(low, (int, float)) and isinstance(avg, (int, float)) and low > avg:
        problems.append("1% low above the average")
    if parse_timestamp(row.get("timestamp")) is None:
        problems.append("no usable timestamp")
    if not (row.get("evidence") or "").strip():
        problems.append("no evidence given")
    return out, problems


def annotate(resolved, row, cat):
    """What the current engine says for this row, and how far apart that is.

    This ranks rows; it must never accept or reject one. The reasoning is in the
    numbers the project already holds: the engine is 6.7% out on what it was fitted
    on and 30% out on free gameplay, and the rows worth the most are exactly the
    ones it gets wrong (a DLSS row on a mid-range card read 52% fast, which is how
    the upscaler-cost defect was found). A gate that auto-approved rows within 40%
    of the engine would pull the data toward the model and wave through every
    plausible fabrication; one that auto-rejected rows beyond 40% would throw away
    the discoveries. So the gap decides the *order* a person reads in, not the
    verdict.
    """
    if not (resolved["game"] and resolved["gpu"] and resolved["resolution"]
            and resolved["settings"] and resolved["upscaling"] and resolved["frame_gen"]
            and isinstance(row.get("avg_fps"), (int, float)) and row["avg_fps"] > 0):
        return None
    from core import scoring_engine as se
    cpu = cat.cpus.get(resolved["cpu"]) or cat.cpus.get("AMD Ryzen 7 9800X3D")
    pred = se.estimate_fps(
        cpu, cat.gpus[resolved["gpu"]], cat.games[resolved["game"]], resolved["resolution"],
        resolved["settings"], resolved["upscaling"], resolved["frame_gen"],
        int(resolved["ram_gb"] or 32), ray_tracing=bool(resolved["ray_tracing"]))
    gap = (pred - row["avg_fps"]) / row["avg_fps"] * 100
    return {"engine_fps": round(pred), "gap_pct": round(gap, 1),
            "cpu_assumed": resolved["cpu"] is None}


def load_queue():
    rows = []
    if not os.path.isdir(QUEUE):
        return rows
    for fn in sorted(os.listdir(QUEUE)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(QUEUE, fn), encoding="utf-8") as f:
            doc = json.load(f)
        for i, r in enumerate(doc["rows"]):
            rows.append({"id": f"{doc['video_id']}:{i}", "video_id": doc["video_id"],
                         "url": doc["url"], "row": r})
    return rows


def load_decisions():
    """Latest decision per row id; the log itself is append-only."""
    out = {}
    if os.path.exists(DECISIONS):
        with open(DECISIONS, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    d = json.loads(line)
                    out[d["id"]] = d
    return out


def row_key(res):
    """The configuration a resolved row describes, as `existing_keys` spells it."""
    return (res["game"], res["cpu"], res["gpu"], res["resolution"], res["settings"],
            res["upscaling"], res["frame_gen"], int(bool(res["ray_tracing"])))


def loadable(res, problems):
    """Whether `load.py` could write this row: every name resolved, nothing unstated."""
    return not problems and bool(res["cpu"])


def existing_keys():
    """Configurations already in the table, so a re-harvested video adds nothing."""
    from core import db_manager
    conn = db_manager.get_connection()
    keys = {(r[0], r[1], r[2], r[3], r[4], r[5], r[6], int(r[7] or 0)) for r in conn.execute(
        "SELECT game, cpu, gpu, resolution, settings, upscaling, frame_gen, ray_tracing"
        " FROM benchmarks")}
    conn.close()
    return keys
