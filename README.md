# Clip Marker Studio

A small local web app for marking start/end points in videos, saving clip
definitions as JSON, rendering those clips with ffmpeg, and transcribing Greek
dialogue in the rendered clips with Whisper large-v3, locally or on the
[transcription service](service/README.md) that runs on the mini PC.

## Workflow

1. Put each video and its clip JSON in a folder named after the video, for
   example `movies/foo/foo.mp4` and `movies/foo/foo.clips.json`.
2. Start the studio server and define clips in the browser.
3. Render clips with `make_clips.py`.
<<<<<<< Updated upstream
4. Generate `.srt` subtitles for the clips with `make_subtitles.py`, or
   transcribe the whole film once and cut it per clip with `--slice`.
5. Review and fix the subtitles in the studio's **Sottotitoli** panel.
=======
4. Extract audio from the clips with `make_audio.py`.
5. Generate `.srt` subtitles for the clips with `make_subtitles.py`.
>>>>>>> Stashed changes

## Requirements

- Python 3.10+
- `ffmpeg` and `ffprobe` on `PATH`
- For subtitles, one of:
  - nothing: a token for the transcription service (`GSUBS_URL`, `GSUBS_TOKEN`)
  - [whisper.cpp](https://github.com/ggml-org/whisper.cpp): `brew install whisper-cpp`
    on a Mac (uses Metal); the model downloads itself on first use
  - `pip install faster-whisper`, or the original `openai-whisper` CLI

No Python packages are needed for the server or clip renderer.

## Marking clips

```bash
python3 server.py              # http://127.0.0.1:8000/
python3 server.py --port 9000 --host 0.0.0.0
```

Open the URL in a browser, pick a video, and use the timeline or marker
buttons to create clips. Clip definitions autosave to
`<video-name>.clips.json` next to the video.

Keyboard shortcuts:

| Key | Action |
| --- | --- |
| `Space` | Play / pause |
| `←` / `→` | Seek 5 seconds |
| `[` | Set clip start at the playhead |
| `]` | Set clip end at the playhead |

## Rendering clips

```bash
python3 make_clips.py                  # all videos that have a .clips.json
python3 make_clips.py movies/foo.mp4   # one specific video
python3 make_clips.py --dry-run        # print ffmpeg commands only
python3 make_clips.py --overwrite      # re-render existing clip files
```

Rendered MP4s are written to the movie's `clips/` folder (for example
`movies/foo/clips/`), named from each clip label. Existing outputs are skipped
unless `--overwrite` is passed.
Quality options: `--crf` (default `20`, lower is better) and `--preset`
(default `veryfast`).

## Extracting audio

```bash
python3 make_audio.py
python3 make_audio.py movies/GR_zootopia-2/clips
```

By default this scans every `clips/` directory and extracts each clip's audio
to a `.wav` file next to the clip with the same base name. Existing non-empty
audio files are skipped. Use `--dry-run` to print ffmpeg commands without
extracting anything.

## Generating subtitles

```bash
python3 make_subtitles.py                                   # every clips/ folder
python3 make_subtitles.py movies/GR_zootopia-2/clips
python3 make_subtitles.py movies/GR_zootopia-2.mp4          # a whole film → GR_zootopia-2.srt
python3 make_subtitles.py --slice                           # film .srt → one .srt per clip
python3 make_subtitles.py --engine remote --preset veloce
```

Subtitles are written next to each file as `<name>.srt`; existing ones are
skipped unless `--overwrite`. Nothing is burned into the video.

`--engine` picks where the work runs (`auto`, the default, takes the first
that is set up):

| Engine | Needs | Notes |
| --- | --- | --- |
| `remote` | `GSUBS_URL`, `GSUBS_TOKEN` | the mini PC's GPU; only the audio is uploaded |
| `whisper-cpp` | `whisper-cli` | Metal on a Mac, Vulkan or CUDA elsewhere |
| `faster-whisper` | `pip install faster-whisper` | CPU, about 2× slower than whisper.cpp on a GPU |
| `openai-whisper` | the original CLI | slowest and least accurate; for comparison only |

`--preset qualita` (default) is large-v3; `--preset veloce` is large-v3-turbo,
about twice as fast with a few more errors. Every engine goes through the same
clean-up:

- **Guard.** Whisper sometimes writes a subtitle group's credit
  (`Υπότιτλοι AUTHORWAVE`) over music and drops the dialogue under it. Those
  stretches are transcribed again on their own.
- **Glossary.** Names and fixed spellings for a film, in `glossary.txt` next to
  the film (or `<film>.glossary.txt`). One name per line, as it should be
  written; `wrong => right` fixes a recurring mistake. Names are also given to
  the model as a hint.

  ```
  Τζούντι Χοπς
  Νικ Γουάιλντ
  Ζωούπολη
  Τζούτι Χόμπς => Τζούντι Χοπς
  ```
- **Subtitle format.** At most 2 lines of 42 characters, at most 7 s on screen,
  split where a viewer can read it.

### Benchmark

Nine Zootopia 2 clips dubbed in Greek, 5 minutes of audio, on the mini PC
(Ryzen 5 7640HS, Radeon 760M). Word error rate against a reference rebuilt
from all outputs.

| Setup | Words wrong | Time for 5 min | Energy / audio hour |
| --- | --- | --- | --- |
| openai-whisper medium, CPU (the old default) | 23.8% | 30 min | — |
| faster-whisper large-v3 + VAD + guard, CPU | 5.8% | 3.5 min | — |
| whisper.cpp large-v3 q5_0, GPU, beam 5 | **5.9%** | **1.5 min** | 11.5 Wh |
| whisper.cpp large-v3-turbo q8_0, GPU | 7.4% | 45 s | 5.4 Wh |
| whisper.cpp large-v3 f16, GPU | 5.8% | 2.1 min | 15.5 Wh |
| whisper.cpp large-v3 q5_0, GPU, beam 1 | 29.8% | 55 s | 6.7 Wh |

Beam 5 matters (with greedy decoding large-v3 drops whole lines), full
precision buys nothing over q5_0, and flash attention (on by default) saves a
third of the time and keeps the chip 15 °C cooler. CPU threads make no
difference once the GPU does the work.

## Reviewing subtitles

Automatic Greek transcription still gets some words wrong (homophone
spellings, names), so check each clip before using it. Rendered clips appear
in the studio's video picker under **Clip renderizzati**; picking one opens
the **Sottotitoli** panel and shows its `.srt` on the video.

- Click a cue's time to seek there; the cue under the playhead is highlighted.
- Edit the text in place; buttons set a cue's start/end to the playhead, split
  it at the playhead (the text is cut at the cursor, or at the nearest word),
  merge it with the next cue, delete it, or add a new cue at the playhead.
- A red `!` marks cues worth a second look: over 84 characters, over 20
  characters/second, on screen over 7 s, overlapping the next cue, or text
  Whisper tends to hallucinate (credits such as `Υπότιτλοι AUTHORWAVE`).
  Hover it for the reason; **Prossima segnalata** jumps to the next one.
- **Annulla** (or `Ctrl`/`Cmd`+`Z` outside a text field) undoes the last edit.
- **Segna come rivisto** records the clip as reviewed in `<clip>.subs.json`.

Edits autosave to `<clip>.srt`. The first save keeps the original Whisper
output as `<clip>.orig.srt`.

## Layout

- `server.py` — local static server, media streaming with Range support,
  clip sidecar read/write API, and subtitle read/write API (`/api/subtitles`,
  plus `/api/subtitles.vtt` for the player)
- `index.html`, `styles.css`, `app.js` — browser UI
- `make_clips.py` — ffmpeg clip renderer
<<<<<<< Updated upstream
- `make_subtitles.py` — subtitle generator (engines, glossary, `--slice`)
- `gsubs/` — shared core: engines, hallucination guard, glossary, subtitle
  formatting, chunking, thermal gate
- `service/` — transcription as a service for the mini PC; see its README
=======
- `make_audio.py` — ffmpeg audio extractor
- `make_subtitles.py` — Whisper subtitle generator
>>>>>>> Stashed changes
- `movies/` — ignored; holds your videos and generated clips/subtitles
