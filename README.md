# PerfHub

Frame-rate estimates for a CPU, GPU and RAM combination across <!--v:games-->176<!--/v--> PC games,
computed in the browser and checked against <!--v:measurements-->948<!--/v--> recorded benchmark results.

[![Checks](https://github.com/SuleymanKilincc/perfhub-ai/actions/workflows/checks.yml/badge.svg)](https://github.com/SuleymanKilincc/perfhub-ai/actions/workflows/checks.yml)
[![Live site](https://img.shields.io/badge/live-perfhub.suleymankilinc.com-2ea44f)](https://perfhub.suleymankilinc.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**[perfhub.suleymankilinc.com](https://perfhub.suleymankilinc.com)** — no
install, no account. Choose a processor, a graphics card, RAM, resolution and
preset, and every game in the catalogue is scored for that machine.

![Results for a Ryzen 5 7600 with an RTX 4070 at 1440p](screenshots/results.png)

## What it is, and what it is not

PerfHub predicts the **average frame rate of a benchmark run** and the range a
player should expect when a scene gets busy. It is a model fitted to
measurements, not a lookup table and not a language model. How much to trust a
given number depends on whether that game has been measured, and the interface
says which:

- **<!--v:fitted_games-->29<!--/v--> games are fitted.** Their cost profiles come from recorded
  benchmarks, and on those rows the engine is within <!--v:fitted_err-->6.8<!--/v-->% on average.
- **<!--v:gpfit_games-->16<!--/v--> more are fitted from free gameplay**: at least four rows on two
  cards and fewer than three benchmark rows. Such a profile predicts free play, not a
  benchmark loop. Held out and scored across scenes, this beat the derived profile
  for games with few benchmark rows (19% against 43% on the five that could be
  tested) and was worse for games with many, which therefore keep their own fit.
  Games whose only measurements are held out (texture packs, too little gameplay):
  <!--v:heldout_only_games-->3<!--/v-->. Their profiles are still derived.
- **<!--v:derived_games-->131<!--/v--> games are derived** from a hand-built profile and a genre prior.
  Tested by holding each measured game out and deriving it as if it had never
  been measured, that method is about <!--v:derived_err-->50<!--/v-->% out. These games are labelled as
  estimates, and the results list shows only measured games by default.

The full accounting — what has been fitted, what has been held out, every
known gap and every mistake along the way — is in
[CALIBRATION.md](CALIBRATION.md).

## Accuracy

Every figure on this page is regenerated from the recorded data by
`scripts/update_readme_figures.py`, and CI fails if one is out of date.

| Set | Rows | Mean error | Bias |
|---|---|---|---|
| Fitted benchmark runs | <!--v:fitted_n-->601<!--/v--> | **<!--v:fitted_err-->6.8<!--/v-->%** | <!--v:fitted_bias-->-0.5<!--/v-->% |
| Free gameplay, scene factor fitted on these rows (not held out) | <!--v:gameplay_n-->185<!--/v--> | <!--v:gameplay_err-->19.8<!--/v-->% | <!--v:gameplay_bias-->-1.4<!--/v-->% |
| Free gameplay, leave-one-game-out (games with a benchmark fit) | <!--v:gameplay_logo_n-->173<!--/v--> | **<!--v:gameplay_logo_err-->20.4<!--/v-->%** | <!--v:gameplay_logo_bias-->-1.8<!--/v-->% |
| Held out: card ran out of VRAM (memory-model test) | <!--v:vram_n-->12<!--/v--> | <!--v:vram_err-->21.2<!--/v-->% | <!--v:vram_bias-->+21.0<!--/v-->% |
| Held out: optional HD texture packs (not modelled) | <!--v:texture_n-->8<!--/v--> | <!--v:texture_err-->70.9<!--/v-->% | <!--v:texture_bias-->+64.4<!--/v-->% |
| Held out: DLSS Ray Reconstruction (not modelled) | <!--v:rr_n-->4<!--/v--> | <!--v:rr_err-->18.2<!--/v-->% | <!--v:rr_bias-->-9.2<!--/v-->% |

On the fitted set, <!--v:within10-->78<!--/v-->% of predictions land within 10% of the measured value and
<!--v:within20-->94<!--/v-->% within 20%.

The held-out rows are the ones the fit never sees, and they are reported
separately because they answer a different question. Free gameplay reads
lower than a benchmark loop: the model is fitted to benchmark averages, and
measured on one graphics card, Cyberpunk 2077's built-in benchmark runs 1.7x
faster than free play in its city at 1440p. Across <!--v:gameplay_logo_n-->173<!--/v--> free-play rows of
the games fitted from benchmarks the median ratio is far smaller, and games
differ a lot (Red Dead Redemption 2 reads 0.70 of the benchmark, Cyberpunk
and Black Myth: Wukong about 1.0). So the engine applies one
**scene factor** of <!--v:scene_factor-->0.891<!--/v--> to games fitted from benchmark loops, and none to games
fitted from free play. It was fitted on those same rows, which is why the
first free-gameplay line is not a held-out number; the second line refits the
factor without each game in turn, and that is the one to read. It removes the
systematic over-estimate (the bias was about +10%) but leaves the spread between
games, which one number cannot fix. A positive bias means the engine reads
faster than the measurement.

One configuration, shown with its error rather than chosen for it — Cyberpunk
2077 at Ultra, native, no ray tracing, RTX 4090 with a Ryzen 7 7800X3D:

| Resolution | Predicted | Measured | Error |
|---|---|---|---|
| 1080p | <!--v:cp_1080p_pred-->165<!--/v--> fps | <!--v:cp_1080p_meas-->140<!--/v--> fps | <!--v:cp_1080p_err-->+18<!--/v-->% |
| 1440p | <!--v:cp_1440p_pred-->127<!--/v--> fps | <!--v:cp_1440p_meas-->125<!--/v--> fps | <!--v:cp_1440p_err-->+2<!--/v-->% |
| 4K | <!--v:cp_4k_pred-->69<!--/v--> fps | <!--v:cp_4k_meas-->60<!--/v--> fps | <!--v:cp_4k_err-->+15<!--/v-->% |

## How the engine works

The engine, Cadence, models frame time rather than frame rate. A game costs
the processor some milliseconds per frame and the graphics card some
milliseconds per frame, and the slower of the two sets the pace:

```
ft = (ft_cpu^k + ft_gpu^k)^(1/k)        fps = 1000 / ft
```

Most of the behaviour people care about follows from that one equation instead
of being added as a special case:

| Behaviour | Why it happens |
|---|---|
| A faster GPU stops helping in CPU-limited games | the CPU term stops shrinking |
| Higher resolutions move the limit back to the GPU | only the GPU term grows with pixel count |
| Upscaling gains shrink once the CPU is the limit | upscaling only reduces rendered pixels |
| Frame generation helps most when the CPU is the wall | generated frames need no CPU simulation |

**Memory is modelled separately.** VRAM demand is estimated per game, preset
and resolution and compared with the card. What does not fit spills across
PCIe into system RAM, and if system RAM cannot absorb it either the result is
reported as unplayable rather than given an optimistic number.

**Ray tracing and quality presets are per game where they have been
measured.** Turning ray tracing on costs Far Cry 6 a factor of 1.10 in frame
rate and Hitman a factor of 3.25 to 3.67 across three independent
measurements; one global multiplier cannot describe both. Likewise, going from
High to Overkill costs Battlefield 6 about 1.25x on eight cards where the
shared preset ladder says 1.55x. Games measured both ways carry their own
value, and the rest fall back to the global one.

**Upscaling saves less on a slow card.** DLSS and FSR render fewer pixels, but
the upscaler's own pass is sized by the output resolution and runs at the
card's speed. Charged at a flat figure, it was right for an RTX 4090 and made
DLSS on a mid-range card read far too fast; it now scales with both.

**Features the hardware cannot run are not applied.** DLSS needs an RTX card;
ray tracing needs RTX, Radeon RX 6000 or newer, or Arc. A request the card
cannot honour renders without the feature and says why, in both engines.

**Hardware scores were rebuilt against published data.** The GPU ladder was
checked against a 1440p performance hierarchy and found systematically
compressed; the CPU scores ranked all-core throughput and were rebuilt as a
1080p gaming index.

## Known limitations

- <!--v:derived_games-->131<!--/v--> of <!--v:games-->176<!--/v--> games are estimates, as above.
- <!--v:cpu_only_games-->7<!--/v--> of the <!--v:fitted_games-->29<!--/v--> fitted games have only processor-limited measurements, so
  their graphics cost has never been tested; the interface flags this.
- The measurements are overwhelmingly NVIDIA: <!--v:nvidia_rows-->839<!--/v--> of <!--v:measurements-->948<!--/v--> rows, across
  <!--v:nvidia_cards-->25<!--/v--> cards. <!--v:amd_cards-->17<!--/v--> Radeon cards have <!--v:amd_rows-->103<!--/v--> rows between them, mostly one game, and
  Intel Arc has <!--v:intel_rows-->6<!--/v--> rows on <!--v:intel_cards-->2<!--/v--> cards. There are <!--v:laptop_rows-->0<!--/v--> laptop measurements.
- Memory is the weakest part of the model. Across <!--v:mem_pairs-->70<!--/v--> pairs of the same chip at 8 and
  16 GB, in <!--v:mem_games-->30<!--/v--> games, the measured 8 GB / 16 GB frame-rate ratio runs from
  <!--v:mem_measured_min-->0.40<!--/v--> to <!--v:mem_measured_max-->1.02<!--/v--> and the engine's from <!--v:mem_engine_min-->0.79<!--/v--> to <!--v:mem_engine_max-->0.99<!--/v-->: it knows an 8 GB card
  is at risk but not which games collapse. Where a card did run out of memory
  the engine read <!--v:vram_bias-->+21.0<!--/v-->% fast.
- Upscaling is the least-measured major feature: <!--v:upscaled_fitted_n-->16<!--/v--> benchmark rows have a DLSS or FSR
  mode on. The <!--v:upscaled_heldout_n-->98<!--/v--> held-out rows that use one read <!--v:upscaled_heldout_bias-->+6.1<!--/v-->% fast on
  average, which is why the upscaler's own cost is modelled per card.
- Pre-2019 GPU architectures are unvalidated, and the interface says so.
- Not modelled: MSAA, optional high-resolution texture packs, DLSS Ray
  Reconstruction, and how much a game's cost varies between areas of the same
  game.

The most useful single contribution is one game on one system at three
resolutions — see [Contributing](#contributing).

## Features

- Frame-rate estimates with an expected range; for <!--v:fps_low_games-->19<!--/v--> games the lower bound
  comes from that game's own measured 1%-low ratio
- A per-game breakdown of how busy the CPU, GPU, VRAM and system RAM are, and
  a machine-level note when a build is lopsided, naming the smallest part that
  would even it out
- DLSS, FSR and XeSS upscaling, 2x/3x/4x frame generation, ray tracing and
  path tracing, applied only where the game and the card support them
- VRAM and system-RAM pressure, including spill and out-of-memory conditions
- <!--v:cpus-->222<!--/v--> CPUs and <!--v:gpus-->164<!--/v--> GPUs, with desktop and laptop parts kept apart so the builder
  cannot offer a machine that does not exist
- Turkish and English interface; shareable result links

![Detail panel for Cyberpunk 2077](screenshots/detail.png)

## How this project was built

PerfHub is built by two contributors, and the split is deliberate.

**Süleyman Kılınç** — product direction and the measurement programme. That
means sourcing the <!--v:measurements-->948<!--/v--> benchmark results from published reviews and benchmark
videos, supplying and checking them, deciding what to measure next, and using
the site against real hardware. Several defects in the log were found that
way: an inflated VRAM figure for Red Dead Redemption 2 traced to MSAA, upscaling
having no effect in Assetto Corsa Competizione, laptop and desktop parts being
mixable in one build.

**Claude (Anthropic), through Claude Code** — the code and the analysis: the
engine and its calibration, both implementations, the web interface, the data
scripts and the reasoning recorded in CALIBRATION.md. Commits Claude wrote carry
a `Co-Authored-By` line.

None of the accuracy claims depend on taking either of our words for it. They
are regenerated by the scripts in `scripts/` from the recorded measurements, and
the calibration log includes the claims that turned out to be wrong.

## Architecture

```
perfhub-ai/
├── core/                         Engine used by every front end
│   ├── scoring_engine.py         Frame-time model
│   ├── balance_config.py         Fitted constants
│   ├── db_manager.py             SQLite access
│   └── hardware_detector.py      Hardware detection for the desktop app
├── frontend/                     React + Vite web interface
│   └── src/engine/
│       ├── cadence.ts            The engine, ported to TypeScript
│       ├── balance.generated.ts  Generated from balance_config.py
│       └── catalog.generated.json Generated from the database
├── backend/                      FastAPI service for the chat assistant
├── data/hardware_db.sqlite       Hardware, games and benchmark results
├── .github/workflows/checks.yml  CI: generated files, README figures, conformance, build
└── scripts/
    ├── validate_engine.py        Accuracy against the recorded benchmarks
    ├── calibrate_engine.py       Fits per-game costs and multipliers
    ├── calibrate_vram.py         Fits VRAM working sets
    ├── calibrate_fps_low.py      Fits per-game 1%-low ratios
    ├── export_engine_data.py     Generates the web engine's data and figures
    ├── update_readme_figures.py  Regenerates the numbers quoted on this page
    ├── conformance_test.py       Checks the two engines agree
    └── load_benchmarks_*.py      One script per batch of measurements
```

`core/` is the source of truth. The website runs a TypeScript port so that a
prediction needs no server: the engine and a ~140 KB catalogue ship with the
page. Two implementations can drift, so every constant and the catalogue are
generated rather than edited by hand, and `scripts/conformance_test.py` runs
both engines over several thousand generated cases and fails on any difference
across <!--v:conformance_fields-->18<!--/v--> output fields. CI runs it on every push, along with a check that the
generated files and the figures on this page match the database.

## Running locally

Requires Node 20 or newer; Python 3.11 for the scripts.

```bash
git clone https://github.com/SuleymanKilincc/perfhub-ai.git
cd perfhub-ai

# Web interface (http://localhost:3000)
cd frontend
npm install
npm run dev
```

The prediction engine needs nothing else. The chat assistant on the previous
interface (`/classic.html`) needs the backend and a `GEMINI_API_KEY`:

```bash
pip install -r backend/requirements.txt
uvicorn backend.main:app --reload
```

To check or refit the model:

```bash
python scripts/validate_engine.py            # accuracy report
python scripts/calibrate_engine.py --apply   # refit costs and multipliers
python scripts/export_engine_data.py         # regenerate the web data
python scripts/update_readme_figures.py      # regenerate the figures on this page
python scripts/conformance_test.py           # confirm both engines agree
```

## Desktop application

A Windows build with automatic hardware detection calls the same `core/`
engine; its interface predates the current website. Requires Windows, since
detection uses WMI.

```bash
pip install -r backend/requirements.txt
pip install PyQt6 wmi pywin32
python modern_desktop_app.py
```

Builds are on the [Releases page](https://github.com/SuleymanKilincc/perfhub-ai/releases).
They lag the website: the latest was built in April 2026, before the current
engine and its figures. They are also unsigned, so Windows shows an "Unknown
publisher" warning.

## Contributing

Measurements are worth as much as code. The most useful one is a single game on
a single system at 1080p, 1440p and 4K — that is what separates a game's CPU
cost from its GPU cost. Useful details: the exact CPU and GPU (including the
memory variant), RAM, preset, upscaling mode, whether frame generation and ray
tracing were on, and whether the numbers come from the game's built-in
benchmark or from free play. [CALIBRATION.md](CALIBRATION.md) lists what is
most needed. Open an issue with the numbers, or a pull request that adds a
`scripts/load_benchmarks_N.py`.

## License

MIT — see [LICENSE](LICENSE).

## Author

Süleyman Kılınç — [suleymankilinc.com](https://suleymankilinc.com) ·
[@SuleymanKilincc](https://github.com/SuleymanKilincc)
