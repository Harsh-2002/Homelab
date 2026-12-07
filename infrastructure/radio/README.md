# Radio deployment

Use this runbook for the production station. General setup, development,
wire protocol, and architecture are maintained in the
[Radio repository](https://github.com/Harsh-2002/Radio).

## Current deployment

| Station | Serving build | Runtime and persistent state |
| --- | --- | --- |
| [Production](https://radio.l3b.cc.cd/) | `6b9f8d7` | [Portainer stack `radio`](compose.yaml), ID `184`; state at `/data/apps/radio-production/data` |

The production binary was compared byte-for-byte with its tested dev artifact
at promotion.
Public listeners receive a guest session; admin APIs still require an
authenticated admin. The former native dev station is disabled and its public
proxy route was removed. Its separate data directory is retained.

- Production image:
  `registry.l3b.cc.cd/radio@sha256:d884839f1c60d990f04658bca8d52882a37081ad93029312a7322822575d2f27`.
- Production rollback image (`9e9d1d8`):
  `registry.l3b.cc.cd/radio@sha256:240cba55cb548c56eb8dc326fb5360d0694d4077881522d86d32f375ce0fb8bf`.
- Production runs non-root as UID 65532 in a shell-less, read-only image.
  `/data/apps/radio-production/jellyfin.key` is mounted read-only and points
  to a private credential.

## Network and access

Caddy sends production to `radio:8080` on Docker's `l3b` network; Radio
publishes no host port. The production handler in the
[Caddyfile](../l3b/Caddyfile) runs before the
private source gate.

Production has an exact DNS-only Cloudflare `A` record using the public WAN
address (TTL 300). AdGuard's internal wildcard resolves to the LAN address.
Caddy advertises HTTP/3. Production answered a forced HTTP/3 readiness request.

Portainer stores `RADIO_IMAGE`, `RADIO_JELLYFIN_USER_ID`, and
`RADIO_TRUSTED_PROXY`. Caddy overwrites `X-Forwarded-For` with one client
address. Recheck the exact Caddy bridge address in the stack variables if
the proxy is recreated. Keep port 4100 unused until private DNS and proxy
routing are restored.

## Release and rollback

1. Build once from the tested Radio source. Use a disposable development
   instance for preflight testing when needed.
2. Check readiness, real audio for playback changes, and the changed feature.
   Promote only when production is authorized.
3. Push the same image to the private registry, pull the pinned digest on
   the Docker host, and redeploy the existing Portainer stack with the new
   `RADIO_IMAGE`. The stack uses a pre-pulled image.
4. Confirm the running digest and compare the production executable with the
   tested artifact. Check readiness and the affected behavior.

Roll back with the previous image digest after checking schema compatibility.
Preserve the data directory.
If Portainer loses Docker after a daemon restart, compare the host socket
inode with the mounted socket. Restart only Portainer when its mount is stale,
then recheck the environment before deploying.

## Health and verification

- `GET /healthz` checks the process; `GET /readyz` checks SQLite and the
  catalog. Verify real playback separately.
- Use `docker logs -f radio`. Useful log messages include `Voting opened`,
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
- Build `6b9f8d7` was checked in Chromium on dev and production: the credit
  opens a new tab and leaves the player tab in place.

Earlier rollout notes and the retired design proposal are available in Git
history. Use this runbook for current procedures.
