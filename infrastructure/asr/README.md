# ASR — Cohere Nano + Maya

CPU-only speech-to-text with a public voice-notes UI and a private keyed API. Native
Compose stack, two active models, no GPU dependency.

- UI: `https://stt.l3b.cc.cd` (public, no login, rate-limited)
- API: `https://asr.l3b.cc.cd/v1/*` (private LAN / WireGuard + Bearer key; no UI)
- Phone API: `POST https://stt.l3b.cc.cd/v1/audio/transcriptions` (public, Bearer key required; one path only, see below)
- Stack: native Compose at `/srv/compose/asr` · `asr-ui` (public UI + Cohere engine) and `asr-maya` (private Maya worker)
- Image: `l3b/stt:1.6.4` (`sha256:a51811f276564703ebc8b74eb10083e4bae207613a42b26b2aafea5a59c6a818`), built on `l3b/asr:0.8.57-2` with a static UI binary and a small shell supervisor
- Runtime: CrispASR 0.8.57 CPU build, `cohere_v2` and `qwen3` backends
- Models: `CohereLabs/cohere-transcribe-2.0-nano` (Q4_K, 271 MiB) and `maya-research/maya-transcribe` converted to Q8_0 GGUF (961 MiB). Both Apache 2.0.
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
  roughly twice as fast); `-ck 35` matches Cohere's native chunk length and was 14%
  faster than the default 30 s on a 6.8-minute file. Maya uses its own 30 s chunking.
- **Maya sidecar, not hot-swap.** Qwen3-ASR and Cohere use different runtimes and model
  files. A second private worker avoids global model swapping and protects the phone
  `/v1` route. The UI serializes one job at a time across both models.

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

## Model selector (14 December 2026)

The UI exposes exactly two friendly labels:

| Model | State | Role |
|---|---|---|
| Cohere Nano | enabled, default | English and 13 other languages; existing baseline |
| Maya | enabled | Indian-accented English and Hindi–English code-switching; Q8_0 GGUF on the private `asr-maya` worker |

Maya is `maya-research/maya-transcribe` (Apache-2.0, revision
`a7acd1a9e0a2476114e7456ef42a71fc3344fdb1`), converted to F16 GGUF with
`models/convert-qwen3-asr-to-gguf.py` and quantized to Q8_0 with `crispasr-quantize`. The
sidecar runs `--backend qwen3 -l hi --context "style: mixed"`; the UI proxy sets the same
context per request. Maya returns Devanagari/mixed script, so the Go proxy romanizes only
Devanagari spans with the MIT-licensed `github.com/budhash/gomanize` engine v1.2.1
(lexicon and re-ranker enabled) before returning JSON. Latin English words, names, numbers, and
punctuation are preserved; danda becomes a period and sentences keep initial capitals.
English-only Maya text passes through unchanged. This runs in-process in milliseconds and
only for `POST /api/transcribe` with `model=maya`; Cohere and both keyed `/v1` paths are
untouched. Measured on the lab host with 4 threads; process RSS ~1.29 GB during inference:

| Clip | Audio | Warm latency | Notes |
|---|---:|---:|---|
| `hi_ritvik` synthetic Hindi/Hinglish | 7.8 s | ~5.2–6.0 s | Natural Roman Hinglish; `mg` became `emji` |
| `en_siddhant` synthetic Indian English | 8.0 s | ~2.4 s | Exact words; lowercase and unpunctuated |
| Existing English `test30` | 30 s | ~8.8 s | Slower and less accurate than Cohere for English-only audio |

Same-clip comparison through the live UI proxy, warm, 4 threads (14 December 2026):

| Clip | Cohere | Maya | Accuracy read |
|---|---:|---:|---|
| 8.0 s `en_siddhant` Indian English | 0.69 s | 2.33 s | Cohere and Maya both transcribed every word correctly; Cohere added punctuation and sentence case. Cohere is faster, so Maya is not claimed to be better for pure Indian English. |
| 7.8 s `hi_ritvik` Hindi/Hinglish | 1.07 s | 5.14 s | Maya was near-exact (only `MG` became `emji`; `shuny`/`shunya` spelling). Cohere made several errors, including `Pentales` for `paintalis`, `no` for `nau`, and `yik the bay` for `ek dabaen`. |

Accuracy ranks first, latency second: Maya wins the Hinglish clip; the Indian-English clip
is a word-accuracy tie with Cohere ahead on formatting and latency. On these two samples
neither model dominates, so Cohere stays the default and Maya is the Indian
speech/code-switching option.

Tara (`Trelis/tara`, Apache-2.0, revision
`23ff1cf8e761ffcb8eb26840c3c8d78f16d8b219`) was evaluated three ways on the same host:

- HF Transformers, mixed-code prompt: **36.2 s for 7.8 s audio** (~0.21× real time), peak RSS **9.4 GB**.
- sherpa-onnx int8 Whisper: **30.3 s for 7.8 s audio** (~0.26×), and the export cannot
  inject Tara's `<|mixedcode|>` token.
- CrispASR Whisper F16: **137 s for 7.8 s audio** (~0.06×).

The quality was promising and its earlier offline evaluation scored 0% on the
`hi_ritvik` clip, but this CPU cannot provide interactive latency. Tara was
therefore removed from the selector and is not deployed; these benchmark notes and its
model caches are retained. The public keyed `/v1` path
remains Cohere-only; the selector affects only the browser `/api/transcribe` path.

On `hi_ritvik`, Maya's Roman output matched the 22-word reference except
`MG`→`emji` and `shuny`/`shunya` spelling; the earlier 4.5% figure counted only the
`emji` substitution. Cohere kept the meaning but produced several word errors,
including `Pentales` for `paintalis`, `no` for `nau`, and `yik the bay` for
`ek dabaen`. On `en_siddhant`, both transcribed every word; Cohere added punctuation
and sentence case. These are smoke tests, not a Hinglish benchmark;
Anurag's own voice and a larger Hinglish set still need testing.

## Web UI

`https://stt.l3b.cc.cd/` is the public voice-notes interface. It has no login. The
private keyed API lives on `https://asr.l3b.cc.cd/v1/*`; the `asr` host does not serve
the UI.

- No site header, footer, brand bar, or persistent privacy line. One scrolling transcript
  feed and a bottom composer.
- Large mic button, live timer and a compact inline 10-bar waveform with slow,
  smoothed movement, pause/resume, upload, and direct per-note copy (with check
  feedback), download, and delete with undo. No overflow menu.
- Search, export/import JSON, text export, settings (model, language, silence removal,
  Automatic/Light/Dark), and storage management live in the tabbed gear sheet.
- Model selector: **Cohere Nano** (default, English + 13 languages) and **Maya**
  (Indian-accented English and Hindi–English code-switching). The selected model is
  stored locally and sent as `model` on `/api/transcribe`. Missing model means Cohere;
  any other value is rejected. Maya ignores the UI language selector and returns
  **Roman Hinglish** while preserving Latin English words and names. Existing history
  is not rewritten.
- Historical Devanagari transcripts use the self-hosted Noto Sans Devanagari subset; no
  external font request.
- History is stored **only** in the browser (IndexedDB). It reads chronologically:
  oldest at the top, newest at the bottom. The feed opens at the latest note, keeps
  new transcripts in view, and preserves the reader's position when they scroll up
  and resize. There is no server-side transcript store, account, or sync. Browser
  storage is origin-isolated but not encrypted at rest; clearing site data clears
  history.
- The browser never receives the ASR key. `asr-ui` injects it server-side for
  `POST /api/transcribe`; direct calls to `/v1/*` still require the Bearer key and
  remain Cohere-only.
- The proxy rebuilds multipart uploads with only `file`, `model`, an allowlisted
  `language`, `vad`, and the fixed Maya `context=style: mixed`; `response_format` is
  fixed to JSON and the upstream filename is fixed. Same-origin checks include scheme
  and port. Cohere requests go to the in-container engine; Maya requests go to the
  private `asr-maya` service.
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

**Public exposure is the UI plus one keyed engine path.** Caddy has a positive `stt`
path allowlist for the UI, `/api/*`, `/stats*`, and `POST /v1/audio/transcriptions` for
the phone Shortcut; all other `/v1/*`, `/health`, `/inference*`, `/backends`, and `/load`
paths are not routed on `stt` and return 403 to public clients. `asr` remains behind the
private source gate. The UI proxy applies one active request per IP, six requests/hour
per IP, a sixty-request/hour global budget, a six-deep queue, two upload slots, and one
ASR worker. Before a job enters the queue it decodes the staged file with `ffprobe` and
rejects anything over 600 seconds, so the ten-minute limit cannot be bypassed by a
direct upload. `GET /internal/stats` on the private `asr` host exposes queue depth,
limits, and rejection counters for monitoring; it is not routed on the public `stt`
host.

Build and deploy through native Compose:

```bash
docker build --network host -t l3b/stt:1.6.4 -f infrastructure/asr/Dockerfile.single infrastructure/asr
sudo cp infrastructure/asr/compose.yaml /srv/compose/asr/docker-compose.yaml
scripts/stack config asr
scripts/stack up asr asr-ui maya
```

The engine base image `l3b/asr:0.8.57-2` must exist locally; rebuild it with
`infrastructure/asr/Dockerfile` and `/data/apps/asr/build` if needed. The supervisor
starts Cohere on `127.0.0.1:8080`, waits for health, then starts the UI on `0.0.0.0:3000`;
Maya is a separate private worker. The UI reaches Maya over the internal `asr` network.
If either asr-ui process exits, its shell supervisor stops the sibling and Docker's
restart policy applies. The standalone `l3b/stt-ui` image remains available for UI-only
development.

If the ASR key is rotated, update `/srv/compose/asr/secrets.env` and recreate both
services with `scripts/stack up asr asr-ui maya`. The supervisor removes
`CRISPASR_API_KEYS` from the UI process environment, so the UI only receives
`ASR_API_KEY`. `asr-ui` is read-only, non-root, 2 GB memory, 768 MB `/tmp`, 320 pids;
`asr-maya` is read-only, non-root, 2 GB memory, 256 MB `/tmp`, 128 pids. The public UI
keeps the 64 MB/ten-minute upload cap, one active request per IP, six requests/hour per
IP, a sixty-request/hour global budget, a six-deep queue, and one worker.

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
| `POST /api/transcribe` on `stt` | none (public, queued/rate-limited) | UI proxy → Cohere or Maya, key injected server-side |
| `GET /api/health` on `stt` | none (public) | UI + ASR health |
| `GET /api/stats` on `stt` | none (public) | public aggregate service metrics |
| `GET /stats` on `stt` | none (public) | visual stats dashboard |
| `GET /api/queue/{job}` on `stt` | none (public) | queue position only; `X-Job-Id` is sent by the UI |
| `GET /internal/stats` on `asr` | none (private network) | aggregate metrics plus model, limits, and per-process resources |
| `GET /health` on `asr` | none (private network) | ASR engine health |
| `POST /v1/audio/transcriptions` on `asr` | Bearer + private network | Cohere-only OpenAI-compatible API |
| `POST /v1/audio/transcriptions` on `stt` | Bearer, one path only | Phone Shortcut; Cohere engine |
| `GET /v1/models`, `/backends` on `asr` | Bearer + private network | engine metadata |
| `POST /inference`, `/load` on `asr` | Bearer + private network | native API / model hot-swap |

```bash
curl -s https://asr.l3b.cc.cd/health

curl -s https://asr.l3b.cc.cd/v1/audio/transcriptions \
  -H "Authorization: Bearer $CRISPASR_API_KEY" \
  -F "file=@meeting.wav" \
  -F "response_format=json"
```

The public UI's `/api/transcribe` accepts `file`, `model` (`cohere` or `maya`; absent
means `cohere`; any other value is rejected), `language`, and `vad`. The private
`/v1` API remains Cohere-only and ignores UI model selection.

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
- `asr-ui` 2 GB memory, observed RSS ~305–380 MB idle; `asr-maya` 2 GB, ~183 MB idle
  and ~1.2–1.5 GB under load with the Q8_0 model. Both are read-only roots, non-root
  UID 10001, all capabilities dropped.
- Cohere supports 14 languages: English, French, German, Italian, Spanish, Portuguese,
  Greek, Dutch, Polish, Mandarin, Japanese, Korean, Vietnamese, Arabic. **No Hindi.**
  Maya is the Hindi/Hinglish path; it is not an English-first model.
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
- `infrastructure/asr/compose.yaml` — two-service native Compose stack (`asr-ui`, `asr-maya`)
- `infrastructure/asr/ui/main.go` — static server, duration probe, key-injecting proxy, and Maya romanization
- `infrastructure/asr/ui/main_test.go` — romanization and English-passthrough tests
- `infrastructure/asr/ui/GOMANIZE-NOTICE.md` — romanizer attribution and licenses
- `infrastructure/asr/ui/static/` — main UI plus `stats.html`, `stats.css`, `stats.js`, and the Noto Devanagari subset
- `infrastructure/asr/ui/Dockerfile` — standalone Alpine UI image for development
- `infrastructure/l3b/Caddyfile` — public UI plus private API route split
- Live Caddyfile backups: `/data/apps/caddy/Caddyfile.bak.asr`,
  `/data/apps/caddy/Caddyfile.bak.asr-ui`

## Updating

Model update:

1. Download the replacement GGUF from `cstr/cohere-transcribe-2.0-nano-GGUF` (or the
   upstream Cohere repo), verify its SHA-256 against the Hugging Face LFS OID, and place
   it at `/data/apps/asr/models/nano-q4.gguf` (`root:root`, `0644`).
2. `scripts/stack restart asr asr-ui`; check `/health` and one transcription. No image
   rebuild needed.

Maya model update: replace `/data/apps/asr/models/maya-transcribe-q8_0.gguf` with the
converted Q8_0 GGUF, verify its SHA-256, then `scripts/stack restart asr maya` and run
one Hindi/Hinglish clip and one malformed clip.

Runtime update:

1. Download the new CrispASR CPU release, extract it under `/data/apps/asr/build/`,
   and update the image tag/digest in `Dockerfile`/`Dockerfile.single`.
2. `docker build --network host -t l3b/asr:<version> -f infrastructure/asr/Dockerfile /data/apps/asr/build`
3. `docker build --network host -t l3b/stt:<version> -f infrastructure/asr/Dockerfile.single infrastructure/asr`
4. Update the image tag in `compose.yaml`, then `scripts/stack up asr asr-ui maya`.
5. Verify `/health`, Cohere and Maya transcription, the keyed API, both container
   health checks, and `docker stats asr-ui asr-maya`; keep the previous image until
   it passes.

UI update:

1. Edit `infrastructure/asr/ui/` and rebuild the combined image:
   `docker build --network host -t l3b/stt:<version> -f infrastructure/asr/Dockerfile.single infrastructure/asr`.
2. Update the `asr-ui.image` tag in `compose.yaml`, then `scripts/stack up asr asr-ui maya`.
3. Verify `/`, Cohere and Maya models, upload/recording, Roman Hinglish rendering,
   copy/delete/clear, queue feedback, the `Latest` pill, and history persistence.

## Checksums

```
nano-q4.gguf             8371a9b6f043166d2775094de78bf070f949959abb5739be247c5300b8deb3b6
ggml-silero-v6.3.0.bin   93ecafbf3a42360a17ae2149ed24745587ce599d981c386ea48ab6fabcffdbd1
maya-transcribe-q8_0.gguf  448723bb27515d421160002f62cc0c52dd5d73def89432bac10c608b15017cf1
```
