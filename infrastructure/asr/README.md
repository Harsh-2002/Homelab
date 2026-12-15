# Speak — STT application

The application source, Dockerfile, Compose template, model supervisor, UI and detailed
runbook now live in the standalone repository:

**https://github.com/Harsh-2002/Speak**

Deployment on this host:

- Stack: `/srv/compose/asr/docker-compose.yaml`
- Container: `speak` on the `l3b` network
- Image: `speak:1.7.8`
- Models: read-only `/data/apps/asr/models` (`nano-q4.gguf`, `maya-transcribe-q4_k.gguf`,
  `ggml-silero-v6.3.0.bin`)
- Public origin: `https://speak.l3b.cc.cd` (UI + keyed `POST /v1/transcribe` and
  separately keyed `POST /v1/voice/requests`); `stt.l3b.cc.cd` remains a compatibility alias
- Caddy route, DNS policy and architecture inventory remain in this Homelab repository.

Use the Speak repository for application code, build/test instructions, API details,
model checksums and operational history.

Ask Lab accepts transcripts into `/data/apps/asr/voice` and queues them in the
dedicated **Assistant** chat in the Lab workspace. The regular OpenCode agent
executes them subject to its usual approvals; Home Assistant's registered
iPhone notification service delivers the final reply as plain text. If the
Assistant chat is deleted, Speak recreates it with the configured agent/model
and Lab workspace; a submitted or uncertain request is never replayed. The
active session state and Assistant template are persisted in
`/data/apps/asr/voice/session.json`. OpenCode and Home Assistant upstream
credentials and the separate phone submission key are kept in
`/srv/compose/asr/secrets.env`. Give the shortcut only `SPEAK_VOICE_KEY` via a
private transfer. See the [Shortcut handoff](https://github.com/Harsh-2002/Speak/blob/main/docs/ASK-LAB.md).

Rollback inputs are at `/BACKUP/asr-ask-lab-20261215`. Restore the saved Compose
file, secrets, and Caddyfile, recreate `stt`, and reload Caddy. Keep the voice
queue data for reconciliation rather than deleting it.
