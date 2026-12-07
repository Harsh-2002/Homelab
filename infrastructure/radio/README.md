# Radio

## Production

[radio.l3b.cc.cd](https://radio.l3b.cc.cd/) is the public, invite-free station.
Caddy sends that exact hostname to `radio:8080` on `l3b`; Radio publishes no
host port. The Cloudflare DNS-only `A` record uses the public WAN address; the
internal AdGuard wildcard still resolves the hostname to the LAN address.

- Portainer stack `radio`, ID `184`, runs the [checked-in Compose definition](compose.yaml).
  Radio release `02893f5` (PWA launch assets and footer spacing). The pinned image is
  `registry.l3b.cc.cd/radio@sha256:d3a6d24b03baebe697263f99867f848a3670dccff7ffce75b606167627f0364d`.
  Previous release `cc23bdf` is retained in the registry for rollback.
- The shell-less Distroless image runs as UID 65532 with a read-only root
  filesystem. The only writable application mount is
  `/data/apps/radio-production/data`. The separate Jellyfin key file
  `/data/apps/radio-production/jellyfin.key` is mounted read-only.
- This is a fresh station database, separate from the native dev instance.
  Both use the same Jellyfin library; production does not run the optional
  FFmpeg crossfade helper.
- Portainer stores `RADIO_IMAGE`, `RADIO_JELLYFIN_USER_ID`, and the exact Caddy
  bridge IP as `RADIO_TRUSTED_PROXY`. Caddy replaces the forwarded client
  address so Radio can enforce per-network guest/action quotas. After a Caddy
  recreation, check its bridge IP and update the stack setting if it changed.

For updates, build the image once from the tested Radio source. Extract its
`/radio` binary and roll it out to the native dev station first, keeping the
previous executable for rollback. Verify dev readiness, real playback through
Caddy, and the changed feature. Only then push that same image to the private
registry, pull the immutable digest onto the Docker host, and redeploy the
same Portainer stack with the new `RADIO_IMAGE`. Repeat the checks on
production and verify that both services run the same executable. Their
databases and runtime configuration remain separate.
Roll back production by redeploying the previous image digest if compatible
with the current database. Preserve the data directory during an image rollback.
If Portainer cannot talk to Docker after a daemon restart, compare the host
socket inode with the socket mounted in Portainer; restart just Portainer if
the mount is stale, then recheck the environment before redeploying.

Verified 2026-12-07: LAN and public HTTPS readiness, real library playback over
AAC and MP3 in three staggered Chromium sessions for 25 seconds, no AAC
segments before a forced tap, and no midstream buffering, seek, speed change,
or end events during observation. Physical Safari and Android were not tested.

PWA update, 2026-12-07: the refreshed icons, 36 iOS launch PNGs, service-worker
cache update, footer spacing, and playback were checked on dev before promoting
the same image. Chromium verified that the emulated 390 × 844 @3x device matched
the correct portrait asset. Native home-screen launch was not tested on hardware.

## Native dev station

Dev-only release `6f8c550` was staged on 2026-12-07. It carries votes for
unplayed eligible tracks into the next round and breaks vote-count ties by
oldest active vote. Only the playing song consumes its votes. The Up Next
list keeps its rows in place at vote cutoff, and the installed compact
portrait layout starts the decorative fade below the header.

Playback recovery now bounds retries and can switch to MP3 after an HLS
failure. Read the service log with `journalctl -u radio.service -o cat -f`;
look for `Voting opened`, `Next track locked`, `Now playing`, `Playback timing`,
or `Listeners switched audio format`. The production release remains `02893f5`.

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
segments before the tap. Physical iPhone Safari and Android were not tested.

## Crossfade

The public dev station enables the shared AAC/MP3 crossfade through
`/etc/systemd/system/radio.service.d/20-crossfade.conf`. The helper and its
libraries are installed together under `/usr/local/lib/radio-codec/`, owned by
root. The `source-image` file records the Jellyfin image digest the runtime
was copied from. Radio runs the local helper; it neither mounts the Docker
socket nor starts a codec container per request.

Both transports overlap only the last and first ~0.84 seconds, and use a
normal transition when the mix cannot be prepared or committed on time.
Radio retains the final AAC frames even with crossfade disabled.

After updating the helper, run the two-codec fixture with
`RADIO_TEST_FFMPEG=/usr/local/lib/radio-codec/ffmpeg go test ./internal/audio -run TestFFmpegCrossfade`
from Radio's `backend/` directory. Check the live station's readiness and
both transports after restart. The `playout crossfade committed` journal
message confirms that Radio applied a prepared mix. To turn mixing off,
remove only the crossfade drop-in, reload systemd, and restart `radio.service`.

Verified on 2026-12-07: the codec fixture decoded the overlap in both formats,
the service logged a committed live mix, and Chromium played across that
boundary over AAC and a single continuous MP3 connection.
