# Radio

The owner approved public listening at [dev.l3b.cc.cd](https://dev.l3b.cc.cd)
on 2026-12-07. New listeners automatically receive a guest session. Radio's
admin API still requires an admin session.

- Native `radio.service` runs in public mode with persistent state under
  `/data/apps/radio`. The service reads its Jellyfin credential from a private file.
- Caddy serves this exact hostname ahead of the private source gate and streams
  to Radio on `10.1.3.1:4100`. Radio uses the internal Jellyfin upstream for audio.
- Cloudflare's exact DNS-only `A` points to `150.129.31.154` (TTL 300); the
  internal AdGuard wildcard still points to `10.1.1.10`.
- Keep port 4100 reserved for Radio. Before reusing it, restore the private
  Caddy handler after the source gate, validate and reload the live config,
  then point the Cloudflare `A` record back to `10.1.1.10`.
  Apply only the Radio route change to `/data/apps/caddy/Caddyfile`.

Verified on 2026-12-07: public and internal DNS return their intended
addresses; an external HTTPS request loaded the Radio page; a new guest
retrieved the HLS playlist and an AAC segment. A guest admin request returned
403, and the Caddy audit still denied the private development hosts.

## Streaming update

On 2026-12-07 at 12:46 IST, `radio.service` was restarted with Radio
revision `f39f9f0`. The running executable matched the tested binary and
the public health, readiness, UI and manifest checks passed. Two AAC clients
and one MP3 client played together for 20 seconds in Chromium without
reconnecting, buffering or hitting a media HTTP error. This check did not
cover a track handoff, physical Safari or Android.

HLS gives playlists, segments and optional waveform requests independent
budgets on each authenticated lease. The player honors `Retry-After`
on playback negotiation and reuses valid leases on retry.

At 13:09 IST the service was updated to `681cd66`. Repeated unexpected
native HLS endings now trigger fallback instead of endless native reloads.
Playback corrects drift without automatic hard seeks. Duplicate passive
feedback for the same listener and song is acknowledged without counting it
twice. Before the update, two independent lease probes fetched byte-identical
AAC over ten advancing playlist refreshes. After the update, two AAC clients
and one MP3 client played together for 45 seconds in Chromium without
buffering, reconnects or media HTTP errors. Physical Safari and Android
remain unverified.

At 13:33 IST the native service was updated to static build `b02d4ee`.
Radio aligns clients when joining; playback then runs independently without
automatic seeks or rate changes. The default frontend build omits Radio's
console diagnostics. In a live Chromium check, three staggered clients
played continuously for 25 seconds, including a forced tap-to-play client
with 220 ms simulated media-request delay. That client requested no AAC
