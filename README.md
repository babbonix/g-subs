# Clip Marker Studio

A small local web app for marking start/end points in videos, saving clip
definitions as JSON, rendering those clips with ffmpeg, and transcribing Greek
dialogue in the rendered clips with Whisper.

## Workflow

1. Put video files in this directory (for example under `movies/`).
2. Start the studio server and define clips in the browser.
3. Render clips with `make_clips.py`.
4. Generate `.srt` subtitles for the clips with `make_subtitles.py`.

## Requirements

- Python 3.10+
- `ffmpeg` and `ffprobe` on `PATH`
- For subtitles: the [OpenAI Whisper](https://github.com/openai/whisper) CLI
  (`pip install -U openai-whisper`) and its model data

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

Rendered MP4s are written to `<video-folder>/<video-name>/clips/`, named from
each clip label. Existing outputs are skipped unless `--overwrite` is passed.
Quality options: `--crf` (default `20`, lower is better) and `--preset`
(default `veryfast`).

## Generating subtitles

```bash
python3 make_subtitles.py
python3 make_subtitles.py movies/GR_zootopia-2/clips
python3 make_subtitles.py --model large-v3
```

By default this scans every `clips/` directory and transcribes each clip in
Greek (`--language el`) using the `medium` model. Subtitles are written next to
each clip as `<clip>.srt`; existing `.srt` files are skipped. Nothing is burned
into the video, so a player like VLC can load the subtitle automatically.

Useful options:

- `--model NAME` — Whisper model or path (default `medium`)
- `--language CODE` — language code (default `el`)
- `--device DEVICE` — e.g. `cpu` or `cuda`
- `--whisper PATH` — Whisper CLI executable (also checks `WHISPER_CLI`,
  `PATH`, then `~/whisper/venv/bin/whisper`)
- `--dry-run` — print commands without transcribing

## Layout

- `server.py` — local static server, media streaming with Range support, and
  clip sidecar read/write API
- `index.html`, `styles.css`, `app.js` — browser UI
- `make_clips.py` — ffmpeg clip renderer
- `make_subtitles.py` — Whisper subtitle generator
- `movies/` — ignored; holds your videos and generated clips/subtitles
