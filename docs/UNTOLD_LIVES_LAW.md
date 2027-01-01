# The Rich Gateman - Episode 1: assembly and music recipe

Status: proposal for the engine law. NOT yet applied to the engine, not committed, not pushed.
Waiting for Okpara to approve the episode.

Update 31 Dec 2026, v2 mix: Okpara said "The songs are supposed to fill the silent scenes moderately loud."
The music mix defaults below are the v2 values. v1 used a bed 12 dB under the dialogue loudness, sidechain threshold 0.03, ratio 6, attack 40 ms, release 450 ms.

## Output
- /workspace/films/rich_gateman_episode1/The_Rich_Gateman_Episode1.mp4 - 1080x1920, 30 fps, H.264 CRF 18, AAC 192k 48 kHz, 163.47 s, -14.0 LUFS
- /workspace/films/rich_gateman_episode1/The_Rich_Gateman_Episode1_small.mp4 - 720x1280 phone version, 21.8 MB
- Cover: /workspace/films/rich_gateman_episode1/cover_rich_gateman_episode1.jpg

## Timeline (episode time)
| time | content |
|---|---|
| 0.000 - 76.733 | Part 1 story: gateman_p1/work/seg00..seg09 (clean segments, no burned text), Part 1 "Part 2" card and outro removed |
| 76.733 | hard cut straight into Part 2 (no dissolve: a 0.4 s crossfade was tried and left visible ghost images) |
| 76.733 - 158.267 | Part 2 story: gateman_p2/work/seg00..seg10, Part 2 opening hook caption removed |
| 158.267 - 159.467 | Part 2 "Part 3" teaser card (gateman_p2/work/seg_card.mp4, 1.2 s) |
| 159.467 - 163.467 | Untold Lives outro (branding/untold_lives_outro.mp4, 4 s) once, with its own sound |

Part 2 audio gets a 30 ms fade-in at the join to avoid a click. Each part's segments are conformed to 30 fps CFR before joining.

## Picture
- NO on-screen hook caption (owner rule, 1 Jan 2027: Facebook's AI said it spoiled the movie). The opening hook music swell stays. Config: cut.hook_caption = false.
- Subtitles throughout: Part 1 cues unchanged; Part 2 cues shifted by +76.733 s; no hook lines at all. File: work/subs_episode.ass (same Sub/Hook styles as the parts).
- Subtle cinematic grade on the story only (card and outro untouched):
  eq=contrast=1.06:saturation=1.07:gamma=0.98, colorbalance=rs=0.02:bs=-0.02:rh=0.02:bh=-0.02, vignette=angle=PI/5

## Signature theme
- /workspace/films/branding/untold_lives_theme.mp3 (and .wav), built by /workspace/films/branding/build_theme.py
- Sources and rights: /workspace/films/branding/untold_lives_theme_LICENSE.txt
- Remix of Okpara's own Suno instrumentals "Savior Of The Helpless" (intro, build/climax, resolve) and "Prime Deceit Score" (tension body), both E-flat major / C minor, joined with 3-4 s equal-power crossfades. 229 s long.

## Music mix (reusable function)
/workspace/films/branding/mix_signature_music.py -> mix_music(dialogue_wav, music_path, out_wav, story_end, card_end, swells)

Defaults (v2):
- Music plays from 0 to the end of the Part card (card_end = 159.467 s). The outro is not mixed; it keeps its own sound.
- Gap level: the music is set so that in gaps with no dialogue it sits gap_below_speech_db = 4 dB under the speech level
  (speech level = median RMS of 0.5 s dialogue windows louder than -25 dBFS; music level = median RMS of the theme over the used section).
- Ducking while people speak: sidechaincompress keyed by the dialogue, threshold 0.02, ratio 4, attack 150 ms, release 400 ms, knee 4.
- Measured on Episode 1 v2 (0.5 s windows): music in gaps about 4.4 dB under the speech level (v1: about 12.3 dB under);
  music while people speak about 18.2 dB under the dialogue in that window.
- Swells (volume automation on the music, linear ramps), unchanged from v1:
  - Hook: +5 dB from 0 to 3 s, back to 0 by 4 s.
  - Reveal 1 (Part 1 ends, "Chidi...?" / police): +4 dB from 72.5 to 78.5 s (1 s ramps).
  - Reveal 2 (the chairman arrives, "The chairman? Today?"): +4 dB from 90.0 to 97.0 s (1 s ramps).
  - Cliffhanger: +6 dB from 152.27 s (6 s before the Part 3 card) through the end of the card.
- Fade in 0.5 s at the start; fade out over the last 1.2 s of the card into the outro.
- Loudness: linear gain -1.29 dB plus a peak limiter (limit 0.84) on the story+card mix, then the outro appended. Final episode: -14.0 LUFS, true peak -1.3 dBFS.
- v2 video is the v1 video stream copied unchanged (picture identical, PSNR inf).

## Checks
- Whisper (small.en) on the final episode recognised every dialogue line of Part 1 and Part 2, including the last line "Mr. Bayo... do you know who this gateman really is?" (155.9-158.3 s).
- v2: Whisper (small.en) again recognised every dialogue line of Part 1 and Part 2, including the last line (155.9-158.3 s).
- Join at 76.73 s is a clean hard cut, no ghosting. Part 3 card and the outro appear once at the end.

## Proposed engine law (after approval)
- config: music.enabled = true, music.default = branding/untold_lives_theme.mp3, bed_below_db 12, duck threshold 0.03 / ratio 6, hook swell +5 dB (0-3 s), cliffhanger swell +6 dB (last 6 s before the Part card), fade in 0.5 s, fade out 1.2 s, target -14 LUFS.
- Episode mode: join consecutive parts with hard cuts, drop the middle end cards and outros, keep one hook at the start, one teaser card and one outro at the end.

## Page watermark (owner rule, 1 Jan 2027)
- Every NEW film carries the page watermark **"The Untold Lives"**: small, white, bold, about 58% opacity, soft shadow, top-right corner.
- Safe margins for 1080x1920: about 170 px from the top and 48 px from the right (clear of the Facebook/Reels top bar and right-side buttons, and far from the subtitles at the bottom).
- Visible through all story shots for the whole film, but NOT over the teaser/THE END card or the Untold Lives outro (they already carry the branding).
- Burned once, in the final finish (finish_joined in film_engine/cutter.py), which both the single-film cut and the episode join use. Parts are joined from clean segments, so an episode never gets the watermark twice.
- Config (default ON): "watermark": {"enabled": true, "text": "The Untold Lives", "opacity": 0.58, "font_size": 38, "margin_top": 170, "margin_right": 48, "shadow": true}. Font: Windows C:\Windows\Fonts\arialbd.ttf, Linux DejaVu/Liberation Sans Bold.
- Films finished before 1 Jan 2027 (The Rich Gateman) are not re-rendered.
