# Radio deployment

**Cut over on 2026-12-12.** The production station now runs in
[Buzz](../music/README.md). `radio.l3b.cc.cd` redirects to
`https://music.l3b.cc.cd/radio`. The standalone writer is stopped and its data
is retained for rollback. Do not bring it up during routine operation.

The following is the standalone deployment record. General setup, development,
wire protocol, and architecture are maintained in the
[Radio repository](https://github.com/Harsh-2002/Radio).

## Last standalone deployment

| Station | Serving build | Runtime and persistent state |
| --- | --- | --- |
| [Production](https://radio.l3b.cc.cd/) | `3aa659e` | [Portainer stack `radio`](compose.yaml), ID `184`; state at `/data/apps/radio-production/data` |

The production binary was compared byte-for-byte with its tested dev artifact
at promotion.
Public listeners receive a guest session; admin APIs still require an
authenticated admin. The former native dev station is disabled and its public
proxy route was removed. Its separate data directory is retained.

- Production image:
  `registry.l3b.cc.cd/radio@sha256:3c0f299d343d6d41b380e893736c24a394c8ccf256d8f4e4d55f29bcc4638bb9`
  (`3aa659e`: likes and votes patch in place, so a heart never dims, flips back
  or shifts the page when you like or when live updates arrive; promoted
  2026-12-11). Previous image
  `registry.l3b.cc.cd/radio@sha256:cf6659cdcdf3d567a2038d829afdea47129e77fcbf822ba3ffb83d842b0643a7`
  (`09bef89`: before **Tap to listen** the timer shows the audible position,
  the station position minus the target delay, so it no longer steps back by
  about 13.5 s when the listener joins; promoted 2026-12-11). Previous image
  `13aca92` (the timer re-anchors to the station clock so it cannot freeze at
  `0:00`):
  `registry.l3b.cc.cd/radio@sha256:d4cec4a8ebc53f5593661b7a99f980c6aea6f818ac3263db6c5423df7c037245`.
  Older image `b4e5cd7` (footer credits removed):
  `registry.l3b.cc.cd/radio@sha256:22e079bc32d76253665108127b58025f212ac46f4b3ec82e9bda6bf97629d7f4`.
- Production rollback image (`86dd84f`, `sha256:8bd2f799256a4c9ed4fde55c7dba0585f56dfe3d4f85fec4e0fccdce0b29ff21`):
  `registry.l3b.cc.cd/radio@sha256:8bd2f799256a4c9ed4fde55c7dba0585f56dfe3d4f85fec4e0fccdce0b29ff21`; older rollback (`d059cd4`):
  `registry.l3b.cc.cd/radio@sha256:fdff1840829ae7000a5289e71be837f1ad683f806fe47e09eec852ea104eca6e`.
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
3. Build with `docker build --network host` (the host has no default Docker bridge). Push the same image to the private registry, pull the pinned digest on
   the Docker host, and redeploy the existing Portainer stack with the new
   `RADIO_IMAGE`. The stack uses a pre-pulled image.
4. Confirm the running digest and compare the production executable with the
   tested artifact. Check readiness and the affected behavior.

Roll back with the previous image digest after checking schema compatibility.
Both current images use schema 3. The original `6b9f8d7` binary rejects it.
A pre-release SQLite backup passed an integrity check. Preserve the production
data directory during rollback.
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
- Build `25fc22f` resumed AAC and MP3 after `SIGTERM` and AAC after `SIGKILL`
  in disposable Chromium tests. The current song, confirmed next track, and
  waiting vote survived all three checks. The production smoke test verified
  real-library AAC and MP3 playback and separate Next and Voting queue
  sections. Production was not deliberately restarted again for testing.
- Build `3aa25d1` shortens the player labels to **Next** and **Queue**. The exact
  binary recovered playback after both saved tracks were unavailable in a
  disposable Chromium test. Production passed the two-codec browser smoke test
  with the new headings.
- Build `4a1b50b` keeps **Next** visible through a buffered handoff. The exact
  binary passed AAC and MP3 handoffs in disposable Chromium. Production
  passed AAC/MP3 playback and confirmed-next checks. Wait for station status
  `on_air` before browser checks; `/readyz` can pass while audio is warming.
- Build `8814445` uses a chevron-only Queue toggle and less space when Next is
  empty. Phone-width, desktop, and keyboard checks passed before promotion;
  the production browser check passed with AAC and MP3.

Earlier rollout notes and the retired design proposal are available in Git
history. Use this runbook for current procedures.
