# ASR — Cohere Transcribe 2 Nano

Private CPU-only speech-to-text for internal tools. One Portainer stack, one model, no
GPU dependency.

- URL: `https://asr.l3b.cc.cd` (LAN / WireGuard only)
- Stack: `asr` (Portainer ID 185, endpoint 2) · container `asr`
- Image: `l3b/asr:0.8.57` (`sha256:9514e38f9b01d4c2f92c428aa525d02c983eabac5975cf03b10e97284ac9e23e`)
- Runtime: CrispASR 0.8.57 CPU build, `cohere_v2` backend
- Model: `CohereLabs/cohere-transcribe-2.0-nano`, Apache 2.0, Q4_K GGUF (271 MiB)
- Data: `/data/apps/asr/models` (read-only in container), `/data/apps/asr/runtime.env`
- No persistent service state; models are reproducible and do not need a data backup.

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

## API

Health is public; transcription requires the Bearer key from
`/data/apps/asr/runtime.env` (`CRISPASR_API_KEYS`, 32 random bytes, never committed).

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

- Request body capped at 200 MB by Caddy; long audio should be compressed (mp3/m4a) or
  split. Container `/tmp` is a 512 MB tmpfs.
- Container memory 1.5 GB; observed RSS ~440–600 MB. Pids 256; all capabilities dropped;
  read-only root; non-root UID 10001.
- 14 languages: English, French, German, Italian, Spanish, Portuguese, Greek, Dutch,
  Polish, Mandarin, Japanese, Korean, Vietnamese, Arabic. **No Hindi or other Indian
  languages.**
- No native streaming and no speaker diarization. Word timestamps are supported by the
  model/runtime; this deployment returns text/segment timestamps, not per-word karaoke.
- CPU-only by design; do not add a GPU device to this stack.

## Files

- `infrastructure/asr/Dockerfile` — Debian slim + CrispASR CPU binary
- `infrastructure/asr/compose.yaml` — Portainer stack definition
- `infrastructure/l3b/Caddyfile` — `asr.l3b.cc.cd` private route (200 MB body)
- Live Caddyfile backup: `/data/apps/caddy/Caddyfile.bak.asr`

## Updating

Model update:

1. Download the replacement GGUF from `cstr/cohere-transcribe-2.0-nano-GGUF` (or the
   upstream Cohere repo), verify its SHA-256 against the Hugging Face LFS OID, and place
   it at `/data/apps/asr/models/nano-q4.gguf` (`root:root`, `0644`).
2. `docker restart asr`; check `/health` and one transcription. No image rebuild needed.

Runtime update:

1. Download the new CrispASR CPU release, extract it under `/data/apps/asr/build/`,
   and update the image tag/digest in `Dockerfile`/`compose.yaml`.
2. `docker build --network host -t l3b/asr:<version> -f infrastructure/asr/Dockerfile /data/apps/asr/build`
3. `python3 infrastructure/l3b/portainer-api.py deploy --name asr --file /data/apps/asr/compose.yaml`
4. Verify `/health`, one 30 s clip, and `docker stats asr`; keep the previous image until
   the new one passes.

## Checksums

```
nano-q4.gguf             8371a9b6f043166d2775094de78bf070f949959abb5739be247c5300b8deb3b6
ggml-silero-v6.3.0.bin   93ecafbf3a42360a17ae2149ed24745587ce599d981c386ea48ab6fabcffdbd1
```
