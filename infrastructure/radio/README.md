# Radio deployment

Use this runbook for the two Homelab installations. General setup, development,
wire protocol, and architecture are maintained in the
[Radio repository](https://github.com/Harsh-2002/Radio).

## Current deployment

| Station | Serving build | Runtime and persistent state |
| --- | --- | --- |
| [Production](https://radio.l3b.cc.cd/) | `9e9d1d8` | [Portainer stack `radio`](compose.yaml), ID `184`; state at `/data/apps/radio-production/data` |
| [Dev](https://dev.l3b.cc.cd/) | `9e9d1d8` | Native `radio.service`; state at `/data/apps/radio` |

The production binary was compared byte-for-byte with its tested dev artifact
at promotion.
Both use the same Jellyfin library, but keep separate station clocks,
databases, sessions, and runtime configuration. Public listeners receive a
guest session; admin APIs still require an authenticated admin.

- Production image:
  `registry.l3b.cc.cd/radio@sha256:240cba55cb548c56eb8dc326fb5360d0694d4077881522d86d32f375ce0fb8bf`.
- Production rollback image (`6f8c550`):
  `registry.l3b.cc.cd/radio@sha256:22ef5fcc37582de5cae0f89600c324649836273721775db54d476db177e4578f`.
- Production runs non-root as UID 65532 in a shell-less, read-only image.
  `/data/apps/radio-production/jellyfin.key` is mounted read-only and points
  to a private credential. Dev reads its own private file.
- Optional FFmpeg crossfade is enabled on dev only. Its helper is managed at
  `/usr/local/lib/radio-codec/` and configured in `20-crossfade.conf` under
  `/etc/systemd/system/radio.service.d/`.

## Network and access

Caddy sends production to `radio:8080` on Docker's `l3b` network; Radio
publishes no host port. Dev uses the reserved `10.1.3.1:4100` listener. The
exact host handlers in the [Caddyfile](../l3b/Caddyfile) run before the
private source gate.

Both hosts have exact DNS-only Cloudflare `A` records using the public WAN
address (TTL 300). AdGuard's internal wildcard resolves to the LAN address.
Caddy advertises HTTP/3. Both sites answered forced HTTP/3 readiness requests,
and dev served an AAC playlist and audio segment over HTTP/3.

Portainer stores `RADIO_IMAGE`, `RADIO_JELLYFIN_USER_ID`, and
`RADIO_TRUSTED_PROXY`. Caddy overwrites `X-Forwarded-For` with one client
address. Recheck the exact Caddy bridge address in the stack variables if
the proxy is recreated. Keep port 4100 reserved for Radio; if retiring dev,
restore its private proxy and DNS route before reusing the port.

## Release and rollback

1. Build once from the tested Radio source, then extract `/radio` from the
   image and roll it out to native dev. Keep the previous executable.
2. Check dev readiness, real audio, and the changed feature. Promote only
   when production is authorized.
3. Push the same image to the private registry, pull the pinned digest on
   the Docker host, and redeploy the existing Portainer stack with the new
   `RADIO_IMAGE`. The stack uses a pre-pulled image.
4. Confirm the running digest and compare the production executable with the
   dev artifact. Check readiness, live AAC and MP3, and the affected UI.

Roll back dev with the previous executable, or production with the previous
image digest after checking schema compatibility. Preserve the data directory.
If Portainer loses Docker after a daemon restart, compare the host socket
inode with the mounted socket. Restart only Portainer when its mount is stale,
then recheck the environment before deploying.

## Health and verification

- `GET /healthz` checks the process; `GET /readyz` checks SQLite and the
  catalog. Verify real playback separately.
- Use `journalctl -u radio.service -o cat -f` on dev and `docker logs -f radio`
  for production. Useful log messages include `Voting opened`,
  `Next track locked`, `Now playing`, `Playback timing`, and
  `Listeners switched audio format`.
- Build `6f8c550` on dev was checked for ballot carryover, stable queue rows
  at cutoff, and MP3 fallback under a forced HLS failure. After promotion on
  2026-12-07, three staggered Chromium clients played AAC and MP3 for 25
  seconds without buffering, seek, speed-change, or end events. The blocked
  autoplay client fetched no AAC fragments before the tap.
- Physical iPhone PWA launch, Safari/Android playback, Firefox playback,
  and Wi-Fi-to-cellular handoffs are not covered by those Chromium checks.
- Build `9e9d1d8` pushes listener-count changes immediately over SSE. On dev
  and production, a separate Chromium tab reflected AAC and MP3 play/pause
  within 10 ms of server acknowledgement. Two tabs sharing a session counted
  once, and an AAC disconnect without a stop report cleared in about 9 seconds.

For crossfade diagnostics, the dev log reports `playout crossfade committed`.
After changing the helper, verify the two-codec fixture and both live
transports. Stop using the helper by removing only its systemd drop-in,
reloading systemd, and restarting the native service.

Earlier rollout notes and the retired design proposal are available in Git
history. Use this runbook for current procedures.
