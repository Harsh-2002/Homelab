# Speak — STT application

The application source, Dockerfiles, Compose template, model supervisor, UI and detailed
runbook now live in the standalone repository:

**https://github.com/Harsh-2002/Speak**

Deployment on this host:

- Stack: `/srv/compose/asr/docker-compose.yaml`
- Container: `stt` on the `l3b` network
- Image: `l3b/stt:1.7.4`
- Models: read-only `/data/apps/asr/models` (`nano-q4.gguf`, `maya-transcribe-q4_k.gguf`,
  `ggml-silero-v6.3.0.bin`)
- Public origin: `https://stt.l3b.cc.cd` (UI + keyed `POST /v1/transcribe`)
- Caddy route, DNS policy and architecture inventory remain in this Homelab repository.

Use the Speak repository for application code, build/test instructions, API details,
model checksums and operational history.
