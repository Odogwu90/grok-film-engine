# Grok Film Engine

Automated 9:16 short-drama production engine built for **PyNexus Global Studio** (Windows & Linux).
Turns a Markdown script (or a plain 2-sentence story idea) into a finished vertical MP4 with consistent character faces, locked preset voices, lip-synced speech, Whisper-timed subtitles, a 0–3 s hook box, optional ducked music, and -14 LUFS loudness.

## What You Need

1. **Python 3.10+** (tested on Python 3.12 / 3.13)
2. **FFmpeg & FFprobe** on your PATH (`ffmpeg -version`)
3. **xAI API key** from [console.x.ai](https://console.x.ai) (only needed for live generation; mock mode runs offline for $0)

## Install

```bash
cd film-engine
pip install -r requirements.txt
```

Optional (recommended for automatic word-timed subtitles and dialogue QC):
```bash
pip install faster-whisper
```
If `faster-whisper` is installed in a separate virtualenv, set `"whisper_python"` in your config file to that venv's Python path (e.g. `C:\\path\\to\\.venv-whisper\\Scripts\\python.exe`).

## Set Your xAI API Key

**Windows (PowerShell):**
```powershell
$env:XAI_API_KEY = "xai-..."
```
Or save it permanently in Windows Environment Variables (or your office's `.env` / `START_OFFICE.bat`).

**Linux / macOS:**
```bash
export XAI_API_KEY="xai-..."
```

## Quick Start (CLI)

### 1. Run from a Markdown script
```bash
python -m film_engine run The_Gateman_Part1.md --out projects/gateman_p1
```
The engine generates one portrait per character and one image per location, builds `refs/cast_sheet.jpg` and `refs/places_sheet.jpg`, and **pauses for cast approval** so you never waste video credits on a face you don't like.

### 2. Regenerate any single character or location (optional)
```bash
python -m film_engine regen-ref --out projects/gateman_p1 --name Chidi --note "looks 28 years old, sharp jawline"
```

### 3. Approve cast and shoot, QC, and cut the final MP4
```bash
python -m film_engine approve-cast --out projects/gateman_p1
```
Outputs:
- `projects/gateman_p1/final.mp4` (1080×1920, 30 fps, -14 LUFS, hook box + burned-in subtitles + Part N end card)
- `projects/gateman_p1/contact_sheet.jpg`
- `projects/gateman_p1/report.json` (duration, cut plan, QC scores, total USD cost)

### 4. Start from a plain story idea
```bash
python -m film_engine run "A billionaire's daughter works undercover as a housemaid" --out projects/housemaid_p1
```

### 5. Offline Mock Mode ($0 API spend)
```bash
python -m film_engine run The_Gateman_Part1.md --out projects/test_mock --mock --auto-approve
```

## Estimated Cost Per Film (xAI API)

Default pricing in `config.default.json` (configurable as xAI pricing changes):
- **Script writer (`grok-4.6`)**: ~$0.02 per script
- **Cast & location images (`grok-imagine-image-2.0`)**: ~$0.04 per image (9 images ≈ $0.36)
- **Reference-to-video (`grok-imagine-video-1.5`, 720p)**: $0.14 per second
  - 10 shots × 8 s = 80 s ≈ **$11.20**
  - With 2–3 auto-retakes: **$13–$18 per episode**
- **Safety cap**: `budget.max_usd_per_film` defaults to **$25.00** and stops before overspending.

## Untold Lives Finishing Law (approved 31 Dec 2026, Episode 1 v2)

Every film is finished the same way:

- Hook caption in the top box for the first 3 s, burned-in subtitles throughout.
- Light cinematic grade on the story shots only (not on the Part card or the outro).
- The signature theme `assets/music/untold_lives_theme.mp3` under the whole film up to the end of the Part card:
  in silent gaps about 4 dB under the speech level, ducked to about 18 dB under while people speak
  (sidechain, attack 150 ms, release 400 ms), +5 dB swell in the hook, +4 dB on silent reveal moments,
  +6 dB over the last 6 s before the Part card, 0.5 s fade in, fade out into the outro.
- The next-part teaser card, then the Untold Lives outro once at the end with its own sound.
- -14 LUFS, peaks at or below -1.5 dBTP, 1080x1920, 30 fps.
- An "A story of……" Facebook caption (`facebook_caption.txt`) and a cover (`cover.jpg`).

Settings live in `music` and `grade` in `config.default.json`. A track dropped into `music/` overrides the theme; `music.enabled: false` turns music off.
Full recipe: `docs/UNTOLD_LIVES_LAW.md`. Theme sources and rights: `assets/music/README.txt`.

### Join parts into one episode

```bash
python -m film_engine episode projects/part1 projects/part2 --out projects/episode1 --title "The Rich Gateman" --label "Episode 1" --summary "a gateman mocked at the gate..."
```

The join uses each part's clean story segments, leaves out the middle Part cards and outros, hard-cuts between parts,
keeps only the first part's hook, merges the subtitles with offsets, and ends with the last part's teaser card and one outro.
Parts must have been cut with this engine version (it writes `work/part_timeline.json`).

## Plugging Into Your PyNexus Global Office (Dell, Port 8765)

The engine includes its own lightweight web UI on port **8766** (zero extra web frameworks required):
```bash
python -m film_engine serve --port 8766
```
Then add one link/button in your Make a Film page on port 8765 pointing to `http://127.0.0.1:8766`, OR import `FilmEngineController` from `film_engine.office_integration` directly inside `office\server.py`.

## Running Tests

```bash
python -m unittest discover -s tests -v
```


## Offline Directing Brain (No AI, No API Cost)

By default, `writer.provider` is set to `"brain"`: a pure-Python offline directing brain with Nigerian-English *Untold Lives* story formulas (Hidden Identity, Revenge, Betrayal, Family Secret, Comeback, Comedy Skit), character/place/dialogue banks, multi-part series continuity, and an idea recycler (`film_engine/brain/history.json`) that avoids repeats and weights future picks by your 1–5 star ratings.

```bash
# Generate a 5-part series offline via CLI:
py -m film_engine write --brain --genre hidden_identity --parts 5 --setting Lagos --out projects/my_series

# Rate a finished film (1-5 stars) to teach the brain what you like:
py -m film_engine rate --out projects/my_series --stars 5
```

## Local NVIDIA RTX Mode ($0 Per Film)

Set `"generation.provider": "local_rtx"` in `config.default.json` to run FLUX.1-schnell (portraits), Wan 2.2 (5B or 14B video clips), Kokoro TTS (fixed offline voices), and LatentSync (lip-sync) on your own NVIDIA RTX PC via ComfyUI. See **[docs/RTX_SETUP.md](docs/RTX_SETUP.md)** for the plain-English setup guide.
