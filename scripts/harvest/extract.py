"""
Ask Gemini to transcribe the benchmark results in a YouTube video.

    set GEMINI_API_KEY=...            (an environment variable; never a file in the repo)
    python scripts/harvest/extract.py <youtube-url> [more urls]
        [--description "system specs copied from the video description"]
        [--model gemini-3.5-flash-lite]   (falls back to the next model if one is busy)
    Without --description the video's own public description is fetched.

Writes harvest/queue/<video id>.json: the rows, whatever the model declared
unreadable, and the raw response, which is kept so a bad row can be traced.
Nothing here touches the database. `review.py` is next.

The model is given the URL, not a download: the Gemini API reads YouTube links
directly, and that keeps the tool clear of the video-downloading terms. It samples
the video at a low frame rate, so a number on screen for less than a second can be
missed; that shows up as fewer rows, not wrong ones, which is the failure we can
afford.

Structured output (a response schema) and "return null rather than guess" make a
malformed or invented row *less likely*. They do not make it impossible, and they
say nothing about a well-formed row with the wrong value. That is what the review
step is for, and why `accuracy_check.py` exists.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harvest_lib as lib

# A busy or retired model is the service's problem, not the request's: try the next one
# quickly instead of waiting on the first. Order is the one tried; --model goes first.
FALLBACKS = ["gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-3.7-flash",
             "gemini-3.5-flash", "gemini-3.8-flash"]
TRIES_PER_MODEL = 2
PAUSE_S = 5
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def fetch_description(url):
    """The video's public description (parts list, test system, chapters), or ''.

    Read from the watch page, no key needed. The model sees the description anyway; this
    puts the same text in the prompt as the thing to attribute numbers by, and it is what
    ties a number to a card and a CPU when the screen does not.
    """
    import re
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            page = resp.read().decode("utf-8", "replace")
        m = re.search(r'"shortDescription":"(.*?)","isCrawlable', page, re.S)
        return json.loads('"' + m.group(1) + '"')[:2500] if m else ""
    except Exception:
        return ""


def call_gemini(url, description, model, key):
    """Returns (response, model that answered)."""
    models = [model] + [m for m in FALLBACKS if m != model]
    for m in models:
        for attempt in range(1, TRIES_PER_MODEL + 1):
            try:
                return _call_one(url, description, m, key), m
            except urllib.error.HTTPError as e:
                if e.code not in (404, 429, 503):
                    # The body names the problem (quota, unsupported video, bad request);
                    # the key is in a header and is never echoed.
                    sys.exit(f"  Gemini returned HTTP {e.code}: "
                             f"{e.read().decode('utf-8', 'replace')[:600]}")
                print(f"  {m}: HTTP {e.code}"
                      + (" (not available)" if e.code == 404 else ""), flush=True)
                if e.code == 404:
                    break
                if attempt < TRIES_PER_MODEL:
                    time.sleep(PAUSE_S)
    sys.exit("  every model was unavailable; try again in a few minutes")


def _call_one(url, description, model, key):
    prompt = lib.PROMPT
    if description:
        prompt += ("\nThe video description gives the test system. Use it to attribute each "
                   "number to the right hardware, and fill `cpu` and `ram_gb` from it only "
                   "where it says so:\n---\n" + description.strip() + "\n---\n")
    body = {
        "contents": [{"parts": [{"fileData": {"fileUri": url}}, {"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                             "responseSchema": lib.RESPONSE_SCHEMA},
    }
    req = urllib.request.Request(
        ENDPOINT.format(model=model), data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.load(resp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--description", default="")
    ap.add_argument("--model", default=FALLBACKS[0])
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        sys.exit("  GEMINI_API_KEY is not set. Create a key in Google AI Studio and set it "
                 "as an environment variable; do not put it in a file in this repository.")
    os.makedirs(lib.QUEUE, exist_ok=True)

    for url in args.urls:
        vid = lib.video_id(url)
        description = args.description or fetch_description(url)
        print(f"  {vid}: asking {args.model} "
              f"({'description: ' + str(len(description)) + ' chars' if description else 'no description'}) ...")
        raw, used = call_gemini(url, description, args.model, key)
        try:
            text = raw["candidates"][0]["content"]["parts"][0]["text"]
            doc = json.loads(text)
        except (KeyError, IndexError, ValueError) as e:
            sys.exit(f"  could not parse the response for {vid} ({e}); raw kept at "
                     f"{lib.DATA}/{vid}.raw.json")
        rows = doc.get("rows", [])
        # A row with no timestamp is a row the model cannot point to. Drop it here and
        # say so rather than hand a person something unverifiable.
        kept = [r for r in rows if lib.parse_timestamp(r.get("timestamp")) is not None]
        out = {"video_id": vid, "url": url, "model": used, "rows": kept,
               "unreadable": doc.get("unreadable", []), "dropped_no_timestamp": len(rows) - len(kept)}
        with open(os.path.join(lib.QUEUE, f"{vid}.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
        with open(os.path.join(lib.DATA, f"{vid}.raw.json"), "w", encoding="utf-8") as f:
            json.dump(raw, f, indent=1, ensure_ascii=False)
        print(f"  {vid}: {len(kept)} rows queued, {len(rows) - len(kept)} dropped for no "
              f"timestamp, {len(out['unreadable'])} declared unreadable")
    print("  next: python scripts/harvest/review.py")


if __name__ == "__main__":
    main()
