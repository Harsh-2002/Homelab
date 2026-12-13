# ASR — Cohere Transcribe 2 Nano

CPU-only speech-to-text with a public voice-notes UI and a private keyed API. One
Portainer stack, one model, no GPU dependency.

- UI: `https://stt.l3b.cc.cd` (public, no login, rate-limited)
- API: `https://asr.l3b.cc.cd/v1/*` (private LAN / WireGuard + Bearer key; no UI)
- Phone API: `POST https://stt.l3b.cc.cd/v1/audio/transcriptions` (public, Bearer key required; one path only, see below)
- Consumers: Hermes inbound/Telegram voice transcription uses this keyed API;
  the public `stt` UI remains independent.
- Stack: `asr` (Portainer ID 185, endpoint 2) · one supervised container `asr-ui` running the engine and UI
- Image: `l3b/stt:1.5.8` (`sha256:2d6724cdbc3d81243c45bab54ef6b0962dee310e28bc6a6990e55f4bf7f20d8d`), built on `l3b/asr:0.8.57-2` with a static UI binary and a small shell supervisor
- Runtime: CrispASR 0.8.57 CPU build, `cohere_v2` backend
- Model: `CohereLabs/cohere-transcribe-2.0-nano`, Apache 2.0, Q4_K GGUF (271 MiB)
- Data: `/data/apps/asr/models` (read-only in containers). API keys are interpolated by Compose from `/srv/compose/asr/secrets.env` (`L3B_ASR_UI_CRISPASR_API_KEYS`, comma-separated; `L3B_ASR_UI_ASR_API_KEY` is the UI proxy's key). `/data/apps/asr/runtime.env` and `ui.env` are leftovers from the Portainer layout and are not read by the running container.
- No server-side transcript state; history is IndexedDB in each browser only.

## Why this shape

- **CPU, not the Intel iGPU.** The UHD 630 (Gen9, 24 EU, no bf16/matrix cores) measured
  ~4.8× real time through Vulkan versus ~14× on the six CPU cores. vLLM XPU needs
  Arc/data-center hardware and OpenVINO has no Cohere Transcribe 2 support.
- **CrispASR, not llama.cpp.** This is a FastConformer encoder-decoder, not a
  decoder-only LLM; llama.cpp has no `cohere_v2` implementation. CrispASR is a
  whisper.cpp-derived C++/ggml engine with a dedicated backend and the useful CPU
  optimizations already enabled: Q4_K repack, direct convolution, fused GLU, encoder
  flash attention, and batch=8.
- **Q4_K, not Q5/Q8.** Measured on two 30 s clips: Q4_K 15.0×/13.2×, Q5_K 13.1×/11.0×,
  Q8_0 13.5×/11.8×. All three produced the same 4.8% aggregate WER. Q4_K is the fastest
  and smallest.
- **4 threads, no CPU pinning.** 2–6 threads differ by only a few percent because the
  workload is memory-bound. Pinning to cores 0–3 made container latency worse under host
  load; four unpinned threads gave the best measured result. Six threads was slower.
- **VAD on, 35 s chunks.** Silero VAD removes silence before decoding (meeting audio is
  roughly twice as fast); `-ck 35` matches the model's native chunk length and was 14%
  faster than the default 30 s on a 6.8-minute file.

## Measured performance

Host: i5-9400T (6C/6T, 3.1 GHz, `performance` governor), 31 GB RAM, Debian 13.
All times through `https://asr.l3b.cc.cd` unless noted.

| Audio | Time | Rate on the file |
|---|---|---|
| 30 s file (25.7 s speech + trailing silence), warm | 1.6–1.8 s | 17–19× (≈15× on speech) |
| 30 s file, first request after restart | ~2.1 s | 14× |
| 60 s meeting-style, half silence (VAD) | 2.2–2.4 s | ~26× |
| 6.8 min continuous speech (`vad=false`) | 29.3 s | 14.0× |
| 6.8 min continuous speech (`vad=true`) | 32.9 s | 12.5× |

Accuracy on two public 30 s samples with official references: 5 word errors in 105 words
= **4.8% WER / 95.2% word accuracy**. One clean sample was word-perfect; the other
accounted for all five errors (function words plus the name `oravec`). Published English
average for this model is 4.4–5.2% WER, so this is representative, not a lab best case.

For continuous audio, send `vad=false`; for meetings/interviews leave the server default
on. With VAD on, the response keeps one segment per speech region, so timestamps remain
usable.

## Web UI

`https://stt.l3b.cc.cd/` is the public voice-notes interface. It has no login. The
private keyed API lives on `https://asr.l3b.cc.cd/v1/*`; the `asr` host does not serve
the UI.

- No site header, footer, brand bar, or persistent privacy line. One scrolling transcript
  feed and a bottom composer.
- Large mic button, live timer and a compact inline 10-bar waveform with slow,
  smoothed movement, pause/resume, upload, and direct per-note copy (with check
  feedback), download, and delete with undo. No overflow menu.
- Search, export/import JSON, text export, settings (language, silence removal,
  Automatic/Light/Dark), and storage management live in the tabbed gear sheet.
- History is stored **only** in the browser (IndexedDB). It reads chronologically:
  oldest at the top, newest at the bottom. The feed opens at the latest note, keeps
  new transcripts in view, and preserves the reader's position when they scroll up
  and resize. There is no server-side transcript store, account, or sync. Browser
  storage is origin-isolated but not encrypted at rest; clearing site data clears
  history.
- The browser never receives the ASR key. `asr-ui` injects it server-side for
  `POST /api/transcribe`; direct calls to `/v1/*` still require the Bearer key.
- The proxy now rebuilds multipart uploads with only `file`, an allowlisted `language`,
  and `vad`; `response_format` is fixed to JSON and the upstream filename is fixed.
  Same-origin checks include scheme and port.
- Public upload limit is 64 MB / 10 minutes. Browser recordings are WebM/Opus
  (Chrome/Firefox) or M4A/AAC (Safari); the ASR image includes ffmpeg. WAV, MP3, FLAC
  and OGG are native.
- Queued uploads poll `GET /api/queue/{job}` and show `Waiting in queue` with the number
  of requests ahead and elapsed time. State changes are announced once through a separate
  polite live region; the per-second timer is not announced.
- When reading older notes, a `Latest` pill returns to the bottom of the chronological
  feed. It hides while a toast is showing and returns after the toast clears.
- Public aggregate stats live at `https://stt.l3b.cc.cd/stats` with a JSON backing at
  `/api/stats`: queue, success rate, p95 latency, uptime, traffic and rejections,
  queue/processing/end-to-end percentiles, audio minutes, container resources, and a
  30-minute series. The page shows the combined service only, not separate engine/UI
  process rows. `/internal/stats` adds model, limits, and per-process detail. No IPs,
  request IDs, audio, transcripts, or keys are exposed.
- No transcript or audio is stored server-side.
- No PWA, service worker, install prompt, or manifest. It is a web app; the only icon is
  `favicon.svg`, plus `og.png` for link previews.
- UI assets are self-hosted (Inter variable font, hand-drawn SVG icons). No external
  fonts, scripts, analytics, or CDN requests.

**Public exposure is UI-only.** Caddy has a positive `stt` path allowlist for the UI and
`/api/*`; `/v1/*`, `/health`, `/inference*`, `/backends`, and `/load` are not routed on
`stt` and return 403 to public clients. `asr` remains behind the private source gate.
The UI proxy applies one active request per IP, six requests/hour per IP, a
sixty-request/hour global budget, a six-deep queue, two upload slots, and one ASR
worker. Before a job enters the queue it decodes the staged file with `ffprobe` and
rejects anything over 600 seconds, so the ten-minute limit cannot be bypassed by a
direct upload. `GET /internal/stats` on the private `asr` host exposes queue depth,
limits, and rejection counters for monitoring; it is not routed on the public `stt`
host.

Build and deploy the supervised container:

```bash
docker build --network host -t l3b/stt:1.5.8 -f infrastructure/asr/Dockerfile.single infrastructure/asr
python3 infrastructure/l3b/portainer-api.py deploy --name asr --file /data/apps/asr/compose.yaml
```

`Dockerfile.single` builds the Go UI in Alpine, then copies it into the existing
`l3b/asr:0.8.57-2` engine image. The engine image must exist locally first. The
supervisor starts the engine on `0.0.0.0:8080` (Docker network only, never published),
waits for `/health`, then starts the UI on `0.0.0.0:3000`; if either process exits, the
other is stopped and Docker's restart policy applies. The standalone `l3b/stt-ui`
image remains available for UI-only development.

If the ASR key is rotated, update both `/data/apps/asr/runtime.env` and
`/data/apps/asr/ui.env`, then redeploy the stack. The supervisor removes
`CRISPASR_API_KEYS` from the UI process environment, so the UI only receives
`ASR_API_KEY`. The combined container is read-only, non-root, 2 GB memory, 768 MB
`/tmp`, and 320 pids; the engine is the 1.5 GB component. The public UI keeps the
64 MB/ten-minute upload cap, one active request per IP, six requests/hour per IP,
a sixty-request/hour global budget, a six-deep queue, and one worker.

## API

Health is public within the private network; transcription on `/v1/*` requires a Bearer
key from `L3B_ASR_UI_CRISPASR_API_KEYS` in `/srv/compose/asr/secrets.env` (comma-separated,
32 random bytes each, never committed). Changing the list needs `up -d --force-recreate
--no-deps --pull never asr-ui`; `restart` does not re-read it. The web UI uses `/api/transcribe`, which is unauthenticated by owner request
and protected by the queue, per-IP rate limit, and upload-size checks; `asr-ui` inserts
the key server-side.

| Path | Auth | Purpose |
|---|---|---|
| `GET /` on `stt` | none (public) | web UI |
| `POST /api/transcribe` on `stt` | none (public, queued/rate-limited) | UI proxy → ASR, key injected server-side |
| `GET /api/health` on `stt` | none (public) | UI + ASR health |
| `GET /api/stats` on `stt` | none (public) | public aggregate service metrics |
| `GET /stats` on `stt` | none (public) | visual stats dashboard |
| `GET /api/queue/{job}` on `stt` | none (public) | queue position only; `X-Job-Id` is sent by the UI |
| `GET /internal/stats` on `asr` | none (private network) | aggregate metrics plus model, limits, and per-process resources |
| `GET /health` on `asr` | none (private network) | ASR engine health |
| `POST /v1/audio/transcriptions` on `asr` | Bearer + private network | OpenAI-compatible API |
| `GET /v1/models`, `/backends` on `asr` | Bearer + private network | engine metadata |
| `POST /inference`, `/load` on `asr` | Bearer + private network | native API / model hot-swap |

```bash
curl -s https://asr.l3b.cc.cd/health

curl -s https://asr.l3b.cc.cd/v1/audio/transcriptions \
  -H "Authorization: Bearer $CRISPASR_API_KEY" \
  -F "file=@meeting.wav" \
  -F "response_format=json"
```

OpenAI-compatible fields are supported, including `language`, `response_format`
(`json`, `verbose_json`, `text`, `srt`, `vtt`), `vad`, `chunk_seconds`, and `hotwords`.
The server loads the model once and serializes inference through one worker; concurrent
requests queue. For two truly concurrent streams, `--server-workers 2` doubles memory
(~1.2 GB) with no aggregate throughput gain on this CPU.

### Limits and behavior

- The public UI caps uploads at 64 MB / 10 minutes. The proxy probes duration with
  `ffprobe` before queueing; direct API calls remain capped at 200 MB by Caddy but still
  benefit from the engine's own limits. The combined `/tmp` is a 768 MB tmpfs; ffmpeg
  temp files are removed after each request. The UI stages at most 70 MB while
  normalizing the multipart body.
- Combined container 2 GB memory, observed RSS ~377 MB at idle; 320 pids; all
  capabilities dropped; read-only root; non-root UID 10001.
- 14 languages: English, French, German, Italian, Spanish, Portuguese, Greek, Dutch,
  Polish, Mandarin, Japanese, Korean, Vietnamese, Arabic. **No Hindi or other Indian
  languages.**
- No native streaming and no speaker diarization. Word timestamps are supported by the
  model/runtime; this deployment returns text/segment timestamps, not per-word karaoke.
- CPU-only by design; do not add a GPU device to this stack.
- The public UI has no login by design. Caddy exposes UI/static and `/api/*` on `stt`, plus
  exactly one keyed engine path (below). Keep `asr` and the rest of its API behind the
  private source gate, and never route any other `/v1/*`, `/inference`, `/load` or
  `/backends` path onto `stt`.

## Public keyed endpoint for the phone Shortcut (13 December 2026)

Owner-approved so an iPhone Shortcut can transcribe from anywhere without WireGuard (the
OpenCode iOS composer mic is on-device and cannot use this service). Live Caddy handler
`@stt_keyed` on `stt.l3b.cc.cd`, before the public UI handler: only
`POST /v1/audio/transcriptions`; other methods get 405; a request without an
`Authorization: Bearer` header gets 401 at Caddy and never reaches the engine; the body
is capped at 20 MB; the engine still validates the key. Every other path on `stt` is
unchanged. There is no Caddy rate limit (the build has no such module), so the key is the
control. The phone has its own key, stored in 1Password (HomeLab vault, item `ASR phone
key (voice Shortcut)`), so it can be revoked without touching the UI proxy or other
clients.

Shortcut: Record Audio (finish on tap) -> Get Contents of URL (POST, header
`Authorization: Bearer <key>`, form fields `file` = recording, `response_format` = `text`,
`language` = `en`) -> Copy to Clipboard -> Show Notification. A 14 s clip returns in about
1 s.

Revoke: remove that key from the list in `secrets.env`, recreate `asr-ui`, and delete the
1Password item. Roll back the exposure: remove the `@stt_keyed` block from the live
Caddyfile (backup `/BACKUP/asr-public-20261213/Caddyfile`) and run
`docker exec caddy caddy reload --config /etc/caddy/Caddyfile`.

Verified 13 December 2026: 200 with the phone key (LAN, WAN address, and 405/403 from an
outside cloud fetch for the public path), 401 for no/wrong key and wrong scheme, 405 for
GET/PUT, 403 for `/v1/models`, `/inference`, `/load`, `/backends`, `/health` and other
sub-paths on `stt`, 413 at 22 MB, `asr` still unreachable from outside, other sites
unchanged. Not tested: a keyed POST from a genuinely external network, and the Shortcut
itself on the iPhone.

## Files

- `infrastructure/asr/Dockerfile` — Debian slim + CrispASR CPU binary + ffmpeg
- `infrastructure/asr/Dockerfile.single` — combined engine + UI image
- `infrastructure/asr/single/run.sh` — two-process supervisor
- `infrastructure/asr/compose.yaml` — one-container Portainer stack
- `infrastructure/asr/ui/main.go` — static server, duration probe, and key-injecting proxy
- `infrastructure/asr/ui/static/` — main UI plus `stats.html`, `stats.css`, and `stats.js`
- `infrastructure/asr/ui/Dockerfile` — standalone Alpine UI image for development
- `infrastructure/l3b/Caddyfile` — public UI plus private API route split
- Live Caddyfile backups: `/data/apps/caddy/Caddyfile.bak.asr`,
  `/data/apps/caddy/Caddyfile.bak.asr-ui`

## Updating

Model update:

1. Download the replacement GGUF from `cstr/cohere-transcribe-2.0-nano-GGUF` (or the
   upstream Cohere repo), verify its SHA-256 against the Hugging Face LFS OID, and place
   it at `/data/apps/asr/models/nano-q4.gguf` (`root:root`, `0644`).
2. `docker restart asr-ui`; check `/health` and one transcription. No image rebuild needed.

Runtime update:

1. Download the new CrispASR CPU release, extract it under `/data/apps/asr/build/`,
   and update the image tag/digest in `Dockerfile`/`Dockerfile.single`.
2. `docker build --network host -t l3b/asr:<version> -f infrastructure/asr/Dockerfile /data/apps/asr/build`
3. `docker build --network host -t l3b/stt:<version> -f infrastructure/asr/Dockerfile.single infrastructure/asr`
4. Update the `asr-ui.image` tag, deploy the stack, and verify `/health`, one 30 s clip,
   the keyed API, and `docker stats asr-ui`; keep the previous image until it passes.

UI update:

1. Edit `infrastructure/asr/ui/` and rebuild the combined image:
   `docker build --network host -t l3b/stt:<version> -f infrastructure/asr/Dockerfile.single infrastructure/asr`.
2. Update the `asr-ui.image` tag in `compose.yaml`, then redeploy the stack as above.
3. Verify `/`, mic recording, upload, copy/delete/clear, queue feedback, the `Latest`
   pill, and history persistence in a browser.

## Checksums

```
nano-q4.gguf             8371a9b6f043166d2775094de78bf070f949959abb5739be247c5300b8deb3b6
ggml-silero-v6.3.0.bin   93ecafbf3a42360a17ae2149ed24745587ce599d981c386ea48ab6fabcffdbd1
```
