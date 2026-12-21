# Transcription service (mini PC)

Upload a clip or a whole film from anywhere, get Greek subtitles back. It runs
whisper.cpp large-v3 on the mini PC's integrated GPU (Radeon 760M, Vulkan):
about a third of real time, so a 90-minute film takes about 30 minutes, with
the hallucination guard, glossary and subtitle formatting from `gsubs/`.

| | |
|---|---|
| URL | `https://subs.davideghiotto.it` (Cloudflare tunnel `mini-pc` → `http://localhost:8811`) |
| Sign-in | the homelab's accounts (`accounts.davideghiotto.it`, shared cookie), then `ALLOWED_EMAILS` / `ADMIN_EMAILS` |
| Scripts | personal tokens made on the page: `GSUBS_URL` + `GSUBS_TOKEN`, `make_subtitles.py --engine remote` |
| On the box | `~/g-subs`: `src/` (code, replaced on deploy), `data/`, `models/`, `.env` (mode 600) |
| Container | `g-subs`, image built on the box, read-only, non-root, `/dev/dri/renderD128` |
| Metrics | `~/ops/metrics/gsubs.prom`, read by node-exporter's textfile collector |

## How a job goes

1. **Upload** in pieces of `UPLOAD_CHUNK_MB` (64 MB, under Cloudflare's 100 MB
   request limit). Resumable: choosing the same file again continues where it
   stopped. The job is refused up front if it would break the disk rules below.
2. **Extract**: a separate thread turns the upload into 16 kHz mono FLAC
   (about 2 MB a minute) and **deletes the video at once**, so uploads never
   pile up behind a long transcription queue.
3. **Transcribe**: one job at a time on the GPU, in 5-minute parts cut at
   silences. Each finished part is saved, so a restart resumes. Before each
   part the thermal gate checks the APU (below).
4. **Guard and format**: subtitle-credit hallucinations are re-transcribed,
   the glossary is applied, lines are fitted to 2 × 42 characters.
5. **Review** on the page, download `.srt` or `.vtt`. Audio is deleted after
   `AUDIO_TTL_HOURS` (until then a job can be redone), subtitles after
   `RESULT_TTL_DAYS`.

## Resources: why these settings

Measured on the 9 benchmark clips (5 min of audio); energy is the APU package
power from `amdgpu/power1_average`, integrated over the run.

| whisper.cpp setting | Time | CPU time | Energy / audio hour | Peak °C | Words wrong |
|---|---|---|---|---|---|
| **large-v3 q5_0, beam 5, flash attention** (preset `qualita`) | 93 s | 45 s | 11.5 Wh | 75 | **5.9%** |
| large-v3-turbo q8_0, beam 5 (preset `veloce`) | 45 s | 27 s | 5.4 Wh | 79 | 7.4% |
| large-v3 f16, beam 5 | 127 s | 57 s | 15.5 Wh | 82 | 5.8% |
| large-v3 q5_0, beam 3 | 80 s | 36 s | 9.7 Wh | 80 | 11.9% |
| large-v3 q5_0, beam 1 | 55 s | 22 s | 6.7 Wh | 79 | 29.8% |
| large-v3 q5_0, beam 5, no flash attention | 139 s | 56 s | 18.1 Wh | 90 | 5.9% |

The two presets are the Pareto front: nothing else is both faster and more
accurate. Threads (2, 4, 6) change nothing because the GPU does the work, so
the container gets `cpus: 4` and a low `cpu_shares`, and the box's other apps
keep their CPU. Electricity is about 0.4 cents per hour of audio.

**Heat.** During the benchmark the APU stayed at 75–80 °C. The worker pauses
between parts when the CPU or GPU reaches `PAUSE_C` (88 °C) and resumes below
`RESUME_C` (75 °C); the page and the metrics say when it is paused.

**Disk.** The service never holds more than `QUOTA_GB` (20 GB), refuses an
upload that would leave the host with less than `MIN_FREE_GB` (40 GB) free,
caps one file at `MAX_UPLOAD_GB` (8 GB), and a janitor removes abandoned
uploads after `STALE_UPLOAD_HOURS`, expired audio and results, and orphans.

## Monitoring

`gsubs.prom` is rewritten every 30 s: `gsubs_up`, `gsubs_busy`,
`gsubs_jobs{status}`, `gsubs_queue_audio_seconds`,
`gsubs_transcribed_audio_seconds_total`, `gsubs_transcribe_wall_seconds_total`,
`gsubs_thermal_paused`, `gsubs_thermal_pause_seconds_total`,
`gsubs_disk_used_bytes`, `gsubs_disk_quota_bytes`, `gsubs_last_job_rtf`.
Temperatures and power are already in Prometheus from node-exporter
(`node_hwmon_temp_celsius`, `node_hwmon_power_watt`).

## Deploy

```sh
service/deploy.sh            # rsync gsubs/ + service/ to ~/g-subs/src, build, up --wait, health check
service/deploy.sh --models   # first time: also put the two models in ~/g-subs/models
```

First time on the box: copy `service/.env.example` to `~/g-subs/.env`
(`chmod 600`) and fill in the emails. Then add the tunnel rule
(`subs.davideghiotto.it` → `http://localhost:8811`) in the homelab repo's
`cloudflare/tunnels.json` and `tools/cloudflare/tunnels.py apply`.
Each person also needs an account on accounts.davideghiotto.it (an invite).

## API

All under `/api`, JSON. Browser calls carry the shared cookie and an
`x-gsubs: 1` header (so sibling subdomains cannot post with the cookie);
scripts send `Authorization: Bearer gst_…`.

| Call | What |
|---|---|
| `GET /me` | who you are, presets, languages, chunk size |
| `GET /status` | temperatures, power, queue and its ETA, disk |
| `POST /jobs` `{name,size,language,preset,glossary}` | start an upload; 507 if there is no room |
| `PUT /jobs/{id}/upload?offset=N` | append one piece (raw body) |
| `POST /jobs/{id}/complete` | upload finished; queue it |
| `GET /jobs`, `GET /jobs/{id}` | status, progress, ETA |
| `GET /jobs/{id}/subtitles?format=srt\|vtt\|json` | the result (json adds a `problems` list per line) |
| `PUT /jobs/{id}/subtitles` | save edited lines |
| `POST /jobs/{id}/retry`, `POST /jobs/{id}/cancel`, `DELETE /jobs/{id}` | |
| `GET/POST /tokens`, `DELETE /tokens/{id}` | personal tokens (made only from the page) |
