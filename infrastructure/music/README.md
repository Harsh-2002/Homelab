# Buzz deployment

Use this runbook for the production Buzz service at
[https://music.l3b.cc.cd](https://music.l3b.cc.cd/). Application behaviour,
the wire contract, and security limits are maintained in the
[Buzz repository](https://github.com/Harsh-2002/Buzz); this file covers the
tracked host deployment.

## Current deployment

| Service | Serving build | Runtime and persistent state |
| --- | --- | --- |
| [Buzz](https://music.l3b.cc.cd/) | `eb9b230`, `registry.l3b.cc.cd/music@sha256:db8a920c21fe67b05a9ab33ec9544666a3d1b403e3e497fe1073a4da231c0b7e` | Native Compose `music`; state at `/data/apps/music-player/data` |

- The image is pinned by digest in `MUSIC_IMAGE` in the protected
  `/srv/compose/music/secrets.env`; the stack uses `pull_policy: never`, so a recreate uses
  the pre-pulled verified image. Keep the previous digest recorded for
  rollback.
- Production runs non-root as UID/GID 65532 in a shell-less Distroless
  image with a read-only root filesystem. The image runs `/music healthcheck`
  against `/readyz`; probe `/healthz` and `/readyz` from outside the container.
- `/data/apps/music-player/data` (bind-mounted at `/data`) must be writable by
  UID/GID 65532 with directory mode `0700`. It holds `music.db` (plus
  `-wal`/`-shm`), `secret.key`, `token.key`, and cached `artifacts/`.
  The database and both keys belong together; treat any copy as a secret.
- The migrated station is under `/data/apps/music-player/data/radio/` with
  its original `radio.db`, `auth.key`, and `install-id`. It uses the existing
  read-only station Jellyfin credential and library reader.

Deploy verified Buzz changes to production as part of completing them. Test
the exact image with fixtures first, take a verified backup, and record the
previous digest and rollback location with each release.

### Smooth Party handoffs, Radio long-track recovery and skeleton loading — 2026-12-25

Build `eb9b230`
(`registry.l3b.cc.cd/music@sha256:db8a920c21fe67b05a9ab33ec9544666a3d1b403e3e497fe1073a4da231c0b7e`)
replaces the intermediate `bb9bae2` image (`3f3b36a66a24eb31af905ea582de6d4092dec305a6b8bb14bebeb1d01df738ce`).
It changes:

- **Radio:** station tracks are capped at 20 minutes with a 32 MiB normalized
  rendition limit. Over-limit, empty, invalid or unparseable renditions are
  suppressed and their round entry invalidated; locked fallback and startup
  recovery skip them instead of retrying the same slot forever. Production was
  stuck on the 61-minute “50rry (feat. ISÁK) - Gamers Mix”; after the swap the
  log showed `Track cannot be prepared; skipping it`, then `Now playing` for
  `Happier` with `Fly Away` planned. The long track is recorded suppressed, the
  station returns `on_air`, and the checkpoint advances.
- **Party audio handoffs:** starting or joining a queue/Radio Party keeps the
  current song or station audible while the room stream plan resolves. Ending
  a queue Party negotiates the personal stream while Party audio still plays
  and commits it synchronously after release; a paused Party hands back paused.
  Ending a Radio Party returns the adopted station to ordinary personal Radio
  without restarting it.
- **Skeleton loading:** shared `Skeleton`, `TrackRowsSkeleton`,
  `CardGridSkeleton` and destination-aware `RouteSkeleton` primitives with a
  palette-derived sheen (static under reduced motion, outlined in forced
  colors). Used for session connect, Radio connect, Party opening/people,
  Playlist load-more and slow route navigation after 180 ms, without replacing
  existing content or Search results.

Verified before the swap: `make test` (fixture contracts, backend suite,
`svelte-check`), 164 unit tests, `make build`, preview suite 11/11, 138
browser specs across Catalog, navigation cache, Playlists, Search, Now Playing,
Party, sidebar, error and Settings suites (all passed), targeted
Party/Radio/no-flicker/sign-in/handoff/skeleton specs, exact-image composed
Radio 2/2 (including ending a Radio Party while the station keeps playing) and
composed Party/guest specs 11/11 (two sign-in rate-limited tests passed on
rerun after a fresh service). The full historical fixture browser suite was not
rerun from scratch after this final patch.

Production checks at the pinned digest: healthy with 0 restarts,
`/healthz` and `/readyz` ok (database and Jellyfin), `/setup` 200 with the
hash-only CSP and `Buzz` title, Party capabilities still exposing the
500-entry cap, new skeleton chunks served, and served Radio showing `Happier`
with `Fly Away` planned.

Verified cold backup:
`/BACKUP/buzz-smooth-handoff-skeleton-20261225T065208Z` (275M; 37 data files
byte-identical checksummed, plus protected Compose files and the stopped data
directory). No schema change. Rollback: stop `music`, restore
`/srv/compose/music/secrets.env` to the previous documented digest
`registry.l3b.cc.cd/music@sha256:56ccfa10d02abeae4aa9bf21c0b3907aa8e33d6922758d6e675c83168eb6f387`
(or the intermediate `3f3b36a66a24eb31af905ea582de6d4092dec305a6b8bb14bebeb1d01df738ce`),
restore the new backup if the pre-suppression station state is wanted, then run
`sudo /home/dev/Homelab/scripts/stack up music music`.

### Unified Party player, Radio and PWA resilience — 2026-12-25

Build `5c9e90d`
(`registry.l3b.cc.cd/music@sha256:56ccfa10d02abeae4aa9bf21c0b3907aa8e33d6922758d6e675c83168eb6f387`)
makes `/party` a normal-shell hub with Invite, permissions/source, People and
Party settings, and routes hosts and signed-in members through the normal
PlayerBar, Now Playing, Queue and library. Starting a Party preserves the
current queue or Radio stream; joining starts listening and lands in the
shared player; ending returns the queue to the host. Server-side permissions,
seeded/batch queue edits (500 entries, duplicates preserved), member-only
play context and persisted Party settings are included. Radio↔personal
switching, shuffle preservation, backend late-transition/MP3/HLS/scheduler
fixes, weak-network PWA timeouts/cache fallback and responsive dialogs are
included.

The exact candidate image digest passed a disposable fixture preflight:
`/healthz` and `/readyz` ok, built-in `/music healthcheck` exit 0, demo
password sign-in, seeded duplicate queue/context, member batch append, and
revoked member playback returning `403 forbidden`; no error logs. Verification
included `svelte-check` 0 errors, 164 unit tests, `make test`/`make build`,
preview suite 11/11, composed Party specs 11/11, and the full fixture browser
suite with its two remaining assertions fixed and rerun passing.

Production verified at the pinned digest: container healthy with no restarts,
`/healthz` and `/readyz` ok (database and Jellyfin), `/setup` 200, CSP and
`<title>Buzz</title>` intact, Party capabilities exposing the 500-entry cap,
and the served Party chunk byte-identical to the built release. Station
state was preserved across the restart (same current slot/track and
checkpoint, rounds/votes/entries counts unchanged, on-air); one existing
next-track preparation warning for an AAC rendition over the unchanged 32 MB
cap was observed.

Verified cold backup: `/BACKUP/buzz-party-radio-pwa-20261225T055210Z`
(275M; 37 data files byte-identical checksummed, plus protected Compose files
and the stopped data directory).
Rollback: stop `music`, restore the protected pin in `secrets.env` (or the
backup Compose files) to
`registry.l3b.cc.cd/music@sha256:3e0ef91f6642acc1c7fd20e9ab92fe643c87f92f8dd883ccb28f253ed981ff43`,
restore `/BACKUP/buzz-party-radio-pwa-20261225T055210Z/data` to
`/data/apps/music-player/data` (the release adds additive Party columns and
tables; restore the pre-rollout backup), then run
`sudo /home/dev/Homelab/scripts/stack up music music`.

### Now Playing heart placement and UI audit closeout — 2026-12-22

Build `3aac434`
(`registry.l3b.cc.cd/music@sha256:3e0ef91f6642acc1c7fd20e9ab92fe643c87f92f8dd883ccb28f253ed981ff43`)
scopes the TrackRow heart grid rule so the Now Playing heart aligns with the
title and cover edge, adds the static `Buzz` document title, quiet field focus
states, the light/dark offline fallback, mobile playlist row spacing, and
closes the remaining stale compact-sidebar, party-lease, 320 px row and UI
focus tests. Shared fixture tests now restore appearance and likes. The
candidate image passed a disposable fixture preflight (healthy, built-in
healthcheck, no error logs). Verification: `svelte-check` 0 errors, 162 unit
tests, `make test` and `make build`, preview suite 11/11 with cold-route CLS 0,
`audit-ui`/`check-pwa` 0 errors, full browser suite 602 passed with the one
catalog boot-focus race fixed and `catalog.spec.ts` rerun 30/30. Production
verified: pinned digest running and healthy, `/healthz` and `/readyz` ok
(database and Jellyfin), `/setup` 200 across repeated probes, CSP present,
`<title>Buzz</title>`, light offline fallback served, radio on air, and no
error/panic logs.

Verified cold backup: `/BACKUP/buzz-ui-audit-20261222T112742Z` (21 files,
~199M, byte-identical, including Compose/config and the stopped data directory).
Rollback: stop `music`, restore the protected pin in `secrets.env` (or the
backup Compose files) to
`registry.l3b.cc.cd/music@sha256:9d533639bc487ac84c7583c19a5abe3b3ae85804d954ed48da422969e3db59ae`,
restore `/BACKUP/buzz-ui-audit-20261222T112742Z/data` to
`/data/apps/music-player/data`, then run
`sudo /home/dev/Homelab/scripts/stack up music music`.

### Pocket ID OIDC single sign-on — 2026-12-18

Build `9d32fc1`
(`registry.l3b.cc.cd/music@sha256:9d533639bc487ac84c7583c19a5abe3b3ae85804d954ed48da422969e3db59ae`)
adds configurable external OIDC sign-in (Pocket ID compatible) with
Quick Connect-backed Jellyfin account links. Settings and links live in
additive `oidc_settings` and `oidc_links` SQLite tables; OIDC stays disabled by
default and no production provider or links were configured. The candidate
image passed fixture preflight (health/readiness, built-in healthcheck, OIDC
state/routes, Jellyfin login, library projection) before the swap. Production
verified: pinned digest running and healthy, `/healthz` and `/readyz` ok,
`/api/v1/auth/state` includes disabled OIDC metadata, new OIDC routes respond,
OIDC tables exist, and no container errors.

Verified cold backup: `/BACKUP/buzz-oidc-sso-20261218T120647Z` (17 files, 156M,
byte-identical, including Compose/config and the stopped data directory).
Rollback: stop `music`, restore the protected pin in `secrets.env` (or the
backup Compose files) to
`registry.l3b.cc.cd/music@sha256:b8e0c0232cc8c9873e167f17109d0e9788c1cff2bc50cedd1c5b5a66c1b652f3`,
restore `/BACKUP/buzz-oidc-sso-20261218T120647Z/data` to
`/data/apps/music-player/data` (required before starting the previous build),
then run `sudo /home/dev/Homelab/scripts/stack up music music`.

### Buzz Docker health check — 2026-12-15

The image runs `/music healthcheck` against the container's `/readyz` endpoint
every 30 seconds, with a 5-second timeout, a 30-second startup grace period,
and three failures before marking it unhealthy. The release image passed
both healthy and unhealthy fixture checks and all six Radio browser tests.
Production reported `healthy` and passed the readiness and station checks.

Verified cold backup: `/BACKUP/buzz-healthcheck-20261215T114223Z`. To roll
back, restore the protected image pin to
`registry.l3b.cc.cd/music@sha256:8751062643f35007115dc7eec6ddf8a7d5d91e19d6ecf2e2df7171cba97b6207`
and run `sudo /home/dev/Homelab/scripts/stack up music music`.

### Now Playing side-panel overflow — 2026-12-14

The right panel keeps Save, Play all, and the queue buttons within its
background when a track is selected from Related. The new geometry check
reproduced the overflow on the previous image. All 19 Now Playing panel
checks passed against the candidate across two fixture runs.

The first rollout rolled back on an ingress 502 during startup. The retry
waited for readiness and passed ingress, Radio access, and station state checks.
Rollback backup: `/BACKUP/buzz-related-panel-20261214T080001Z`; restore the
protected image pin to `registry.l3b.cc.cd/music@sha256:81ab0a0ba7338da00c53dd78fdd96d4c7bec804bcac7e9756cb2a255776a12de`
and run `sudo /home/dev/Homelab/scripts/stack up music music`.

### Single-line Radio credits — 2026-12-12

Signed-in Radio keeps the artist and album on one line. Overflowing credits
scroll during local playback and stop on pause or with reduced motion. Six
Radio browser tests and phone/desktop layout checks passed. Production
readiness, redirect, private access, and station state passed.

Rollback backup: `/BACKUP/buzz-radio-credits-20261212T110911Z`; previous
image `registry.l3b.cc.cd/music@sha256:580688284f0ad402ce6384240c40acafd4b9b30cc230cb1389e584fc2bf300d2`.

### Denser desktop Radio waveform — 2026-12-12

Wide signed-in Radio draws more closely spaced waveform bars while keeping
the waveform height and gap above the progress line. Six Radio browser tests
and responsive canvas pixel checks passed against the release image.
Production readiness, redirect, private access, and station state passed.

Rollback backup: `/BACKUP/buzz-radio-density-20261212T110353Z`; previous
image `registry.l3b.cc.cd/music@sha256:cfd82688bbc91c10e11f0e95394c3ff93121cd09dc04772af48c65b0e36a4f22`.

### Desktop Radio waveform — 2026-12-12

The wide signed-in player uses a taller waveform with thinner bars and
more space above the progress line. Six Radio browser tests and responsive
geometry checks passed against the release image. Production readiness,
redirect, private access, and station state preservation passed.

Rollback backup: `/BACKUP/buzz-radio-waveform-20261212T105828Z`; previous
image `registry.l3b.cc.cd/music@sha256:b1285c14f7b4836d0da8941a3e354dab7e872aa011d99c7f107d8de29e6deffc`.

### Queue-first Radio — 2026-12-12

The owner selected the queue-first preview. Wide signed-in Radio now uses a
centered column with a compact player and a single list for Next, voting,
and Recently played. Narrow and public Radio retain their existing layouts.
Six Radio browser tests passed against the release image, and production
readiness, redirect, private access, and station state preservation passed.

Rollback backup: `/BACKUP/buzz-radio-queue-first-20261212T105347Z`; previous
image `registry.l3b.cc.cd/music@sha256:226a4598f53c536c6c023886925882a7f17c334296d3198486fe5c8560181e65`.

### Radio player above the schedule — 2026-12-12

Wide signed-in Radio puts the player across the top. Next and the voting queue
are below it on the left, and Recently played is on the right. Narrow and
public Radio retain their stacked layout. Six Radio browser checks passed
against the release image; production readiness, redirect, private access,
and station state preservation passed.

Rollback backup: `/BACKUP/buzz-radio-player-first-20261212T103130Z`; previous
image `registry.l3b.cc.cd/music@sha256:1df977f0c8b6792ca50013f5ac37589dbf4ecb2369320877054d09a086a7b2b5`.

### Wide Radio layout and repository refresh — 2026-12-12

Signed-in Radio uses separate player and schedule columns when the content
area is wide enough. Mobile and standalone public Radio keep their existing
layouts. Six Radio browser checks passed against the release image. Production
readiness, redirect, private access, and station state preservation passed.

Rollback backup: `/BACKUP/buzz-radio-columns-20261212T102436Z`; previous
image `registry.l3b.cc.cd/music@sha256:04207b5f5af294e3860a853617971222acf8a1de9d2243b5bb60183124b1aee7`.

### Mobile and desktop UI polish — 2026-12-12

The release tightens Home, Now Playing, and sign-in spacing, pins the Liked
Songs and Downloads shortcuts, and keeps the sidebar compact by default on
narrow desktops. Tablet navigation includes Radio. The Radio queue aligns
with its player, mobile song titles have more room, and Party, Playlists,
and desktop Now Playing show fewer duplicate controls.

The release image passed 10 composed browser checks and 152 settled
layout samples. Targeted fixture checks for Party and sign-in layout shifts
also passed. Production readiness, redirect, private access, and station
state preservation passed.

Rollback backup: `/BACKUP/buzz-ui-polish-20261212T101425Z`; previous
image `registry.l3b.cc.cd/music@sha256:2f079edde9c3b26107c1e093adabe10a26bdd69f5cd7c2ccef18b37ad6aea10d`.

### Missing album track numbers — 2026-12-12

Buzz hides missing track numbers on album pages and omits the number column
when no song has a positive number. Three album browser checks passed
against the release image. Production readiness, redirect, private access,
and station state preservation passed.

Rollback backup: `/BACKUP/buzz-album-numbers-20261212T091826Z`; previous
image `registry.l3b.cc.cd/music@sha256:afcae85268e0d2f30fb1d7c5cecbcee3d34fb06534abe87c652f386ac2f0f739`.

### Larger Home buttons on phones — 2026-12-12

The Home action buttons are at least 48 px tall on phones, with extra
horizontal padding when they have room. All three still fit in one row at
320 and 390 px with default text size. Seven browser checks passed against
the release image; production readiness, redirect, private Radio access
and station state preservation passed.

Rollback backup: `/BACKUP/buzz-home-buttons-20261212T091357Z`; previous
image `registry.l3b.cc.cd/music@sha256:b2f5fba424ee859385925372b739374c125d1bb8ffac8ad4c73f81112990b0f9`.

### Home playback and shortcuts — 2026-12-12

The Home playback button reserves space for the timer and Pause/Resume
labels. It shares a row with Liked Songs and Live Radio at standard mobile
and desktop text sizes. Nine browser checks passed against the pinned release
image with fixtures. Production readiness, redirect, private Radio access,
and preservation of station state passed.

Rollback backup: `/BACKUP/buzz-home-actions-20261212T091016Z`; previous
image `registry.l3b.cc.cd/music@sha256:f189687ead930ea2300b0c4b1111b1d3acbbbe8f84b3603d5b760c8a4f6563c1`.

### Radio player layout — 2026-12-12

Private Radio uses an icon-only play/pause control. The public station retains
its status, listener count, and labeled playback control. The separate close
button was removed from the station page and mini-player.

All six Radio browser checks passed against the release image with fixtures.
Production readiness, the Radio redirect, anonymous access denial, and
preservation of station slots and votes passed. Radio remained private.
Rollback backup: `/BACKUP/buzz-radio-player-20261212T085916Z`; previous
image `registry.l3b.cc.cd/music@sha256:a9c56a77e62153d92ac6e62c24985aa02928fcf51c460b92a463f1bc28eeae5a`.

### Radio configuration cleanup — 2026-12-12

`MUSIC_RADIO_JELLYFIN_LIBRARY_ID=all` preserves the station's existing
all-audio scope under the same Jellyfin reader. Radio uses the scheme in
`MUSIC_JELLYFIN_URL`; it no longer reads the separate HTTP or all-audio
flags. `MUSIC_RADIO_PUBLIC` is retired; access is controlled by Settings
and remained public during this release. Unsupported server arguments
now fail at startup with a configuration help message.

Readiness, live AAC and MP3, public access, and preservation of station
state passed. Rollback files and the verified stopped data are under
`/BACKUP/buzz-config-cleanup-20261212T084135Z`. Restore the previous
Compose configuration along with the previous digest
`registry.l3b.cc.cd/music@sha256:183ae4ad94ebffeefa0271612c6cf95c258fa3fd5fc4b267ef749b0a98f87653`;
the previous image uses the two old catalog flags.

### Radio favorites and access settings — 2026-12-12

The signed-in Radio heart now uses the listener's Jellyfin favorite and Buzz
recommendations. The shared station still has its own queue and votes. Public
listeners can listen and vote without a heart or share action. Jellyfin
administrators manage access under **Settings → Playback → Public Radio**.
The choice persists in `music.db`; the live Compose file no longer sets
`MUSIC_RADIO_PUBLIC`. Production remained public during the upgrade.

The release preserved the current station program and saved votes. Production
readiness, AAC and MP3 delivery, and anonymous denial on admin settings and
library lookups passed. The Settings switch, restart persistence, and
favorites write-through were exercised with fixtures.

Rollback: `/BACKUP/buzz-radio-access-20261212T083548Z` contains the verified
stopped data and previous Compose configuration. The previous Buzz image was
`registry.l3b.cc.cd/music@sha256:4194327d03e109389966cc42b952cda47369cbd3fdf82b720e32f182d732fd0e`.
Keep standalone Radio stopped for this rollback; both Buzz releases serve
the migrated station from the `music` stack.

### Buzz cutover — 2026-12-12

Public [Radio](https://music.l3b.cc.cd/radio) shares the station with signed-in
Buzz listeners. `radio.l3b.cc.cd` redirects to that route. The standalone
container is stopped and its data directory is retained. Guest cookies from
the old hostname do not carry over. Buzz sign-in and personal state remain on
the existing origin.

Verified production readiness, anonymous station access and account isolation,
AAC and MP3 frames, and persistence of the current program, confirmed next slot
when present, and saved votes. AAC delivered a segment in 0.02 s; the first
cold MP3 frame took 9.91 s in this probe. The first cutover attempt rolled
back on an eight-second MP3 probe timeout; the restored standalone station
also needed 9.64 s for its first MP3 bytes.

The verified stopped backup and rollback configuration are in
`/BACKUP/buzz-cutover-20261212T081721Z`. The prior Music image is
`registry.l3b.cc.cd/music@sha256:0cf5ec3f00724ddee20d832cb66d4097f9b1290a5dc07f2effa7b9d39536d777`.
For rollback, stop Buzz, preserve its current data separately, restore the
stopped Music data and protected Compose files from the backup, and restart
Music. Restore the previous Caddyfile, start the standalone Radio writer from
its retained state, and verify both readiness probes. Never run both writers
against the same station directory.

## Network and access

Caddy sends `music.l3b.cc.cd` to `music:8090` on Docker's `l3b` network;
Music publishes no host port. The handler in the
[Caddyfile](../l3b/Caddyfile) runs before the private source gate, with
`flush_interval -1` for the `/events` Server-Sent Events streams and no
response compression or request-body limit (audio downloads are GETs).

Production has an exact DNS-only Cloudflare `A` record using the public WAN
address; AdGuard's internal wildcard resolves to the LAN address. The
service is public by owner decision: every browser user signs in with
Jellyfin, and Party rooms reach guests through in-app links. There is no
Tinyauth gate in front of it.

Portainer stores `MUSIC_IMAGE` and `MUSIC_TRUSTED_PROXY`. Caddy overwrites
`X-Forwarded-For` with one client address, and Music only accepts that
header from `MUSIC_TRUSTED_PROXIES`. Set the stack variable to the current
Caddy bridge IP (a single IP or CIDR; the app accepts a comma-separated
list of IPs or CIDRs). Recheck the exact Caddy bridge address if the proxy
is recreated; with an empty list every client would share one set of rate
limits.

## Environment

| Variable | Source | Meaning |
| --- | --- | --- |
| `MUSIC_IMAGE` | Portainer stack variable | Verified image digest, pre-pulled on the host |
| `MUSIC_TRUSTED_PROXY` | Portainer stack variable | Current Caddy address on the `l3b` network |
| `MUSIC_PUBLIC_ORIGIN` | `compose.yaml` | `https://music.l3b.cc.cd` |
| `MUSIC_JELLYFIN_URL` | `compose.yaml` | `http://jellyfin:8096` on the Docker network |
| `MUSIC_TRUSTED_PROXIES` | `compose.yaml`, from `MUSIC_TRUSTED_PROXY` | Proxies allowed to supply `X-Forwarded-For` |
| `MUSIC_ADDR`, `MUSIC_DATA_DIR` | Image defaults | Kept unset in the stack: `0.0.0.0:8090` and `/data` |

## Release and rollback

1. Build once from the tested Music git commit (`make test`, `make build`,
   then the production image). Use a disposable instance for preflight
   testing when needed; the production image has no fixture mode.
2. Push the image to `registry.l3b.cc.cd/music`, pull the pinned digest on
   the Docker host, and redeploy the Portainer stack `music` with the new
   `MUSIC_IMAGE`.
3. Confirm the running digest matches the tested digest. Check
   `/healthz`, `/readyz`, sign-in, playback, and the changed feature.

Take a stopped backup of `/data/apps/music-player/data` before changing the
image. Roll back by redeploying the previous digest and preserving the
data directory and keys. Music records no schema version; if the previous
binary cannot read the current database, restore the pre-rollout backup
instead of pointing it at the newer database.

## Health and verification

- `GET /healthz` checks the process; `GET /readyz` checks SQLite and the
  Jellyfin ping. Use `docker logs -f music`.
- `curl -fsS https://music.l3b.cc.cd/readyz` returns
  `{"status":"ok","checks":{"database":"ok","jellyfin":"ok"}}`.
- Check the response security headers on `/`.
- Sign in with Jellyfin and play a track; confirm real audio through the
  proxy, not only a ready probe.
- Party drill: create a public room, join with its link from a second
  browser or device as a guest, confirm the guest sees no library/auth
  state, then make the room private or rotate the link. Joining from two
  networks should show different hashed source addresses in the
  `party.guest.join` log lines.
- Physical-device checks (iPhone/Android, Safari/Firefox, installed PWA,
  background audio) are owner-run; browser checks here do not cover them.

## Backups

Include `/data/apps/music-player/data` in the existing host backup (see
[`DATA-MAP.md`](../DATA-MAP.md)). The safest snapshot is stopped: stop the
container (allow at least 20 s), archive the whole data directory —
database, WAL/SHM files if present, both keys, and `artifacts/` — keep the
archive off-host, then start it again. Do not copy only `music.db` from a
running service; recent writes may still be in `music.db-wal`.

## First production deployment, 2026-12-11

Build `3597dc6` of the Music repository was built with
`docker build --network host`, pushed to the private registry and deployed as
Portainer stack `music` (ID 186) with the digest above. The tracked
[Caddyfile](../l3b/Caddyfile) lags the live file, so the Music handler was
inserted into `/data/apps/caddy/Caddyfile` directly (backup
`Caddyfile.bak.music-20261211`), validated and gracefully reloaded; the exact
DNS-only `A` record `music.l3b.cc.cd` was created in Cloudflare.

Checked through the public hostname: TLS valid, `/readyz` ok (database and
Jellyfin), password sign-in with the `__Host-music_session` cookie (Secure,
HttpOnly, path `/`), first library build in about six seconds, signed-out
library `401`, sign-out `204`. Security headers on the shell: hashed script
policy without `unsafe-inline`, `no-referrer`, `nosniff`, `frame-ancestors
none`. Physical iPhone/Android and Safari/Firefox checks are owner-run.

## Update 2026-12-11: Mono default, sign-in redesign, launch screen

Build `d831f4e` (digest above, deployed to stack 186 with only `MUSIC_IMAGE`
changed) adds Mono as the default palette (stored choices are unchanged), the
`Sign in with Jellyfin` page without the server label, one continuous launch
screen, dark-tile iOS touch icons for Dark, Tinted and Clear, a quiet Now
Playing panel and themed sort selects. Verified through `music.l3b.cc.cd`:
readyz ok, Mono tokens, one logo, no `Server:` line, no CSP violations.
Previous image (build `3597dc6`):
`registry.l3b.cc.cd/music@sha256:3e75785486ddba3386a9925050cf069bedec574bda9874673e20e027931a6f6a`.
Installed iOS apps keep their old icon and launch image until removed and
re-added.

## Preview history merged into production, 2026-12-11

The preview instance's play history (485 `history_events`, same Jellyfin server
and account, deterministic track IDs) was merged into the production database
with `INSERT OR IGNORE` (`UNIQUE(user_id, event_id)`), taking production from 54
to 539 events. Production's profile name, appearance, library preferences and
resume position were kept, and the preview's play sessions, download artifacts
and derived `rec_*` tables were not copied: the recommender rebuilds its profile
on the next catalog request because the imported rows carry newer insertion
IDs. The container was stopped briefly; the merge ran on a staged copy with an
`integrity_check` before the swap. Backup of the pre-merge database:
`/var/tmp/archive/music-prod-db-before-history-merge-20261211.tar.zst`; the
preview data archive is `/var/tmp/archive/music-preview-data-20261211.tar.zst`.

## Git history rewritten, 2026-12-11

The Music repository history was rewritten once: commit authorship now uses the
GitHub noreply address and the superseded launch-image blobs were dropped
(pack size 67 MB to 3.8 MB; the final tree is byte-identical). Every commit hash
changed, so the build hashes above are the new ones; the registry image tags
(`music:76e6d8c`, `music:9862057`) keep the old short hashes, and the image
digests are authoritative. The pre-rewrite repository is kept offline as
`/var/tmp/archive/Music-before-rewrite-20261211.bundle` (restore with
`git clone <bundle>`). Old object IDs may stay retrievable on GitHub until its
garbage collection.

## Update 2026-12-11 (second release): no flicker, guest phone audio

Digest above (repository build `09bd5b1` after the history rewrite; registry tag
`music:df18fac`) deployed to stack 186 with only `MUSIC_IMAGE` changed. It adds
in-place like and playlist updates (no catalog purge or page refetch, covers
never recreated) and opt-in guest phone listening in public Party rooms: a
host switch, off by default, lets guests stream the room's current and next
song through Music using the host's upstream session, authorised only by the
guest room cookie (caps: 2 per guest, 12 per room, 32 process-wide; audio ends
on kick, leave, private switch, room end or switch off). No new configuration.
Verified through `music.l3b.cc.cd`: readyz ok, sign-in page, no CSP violations.
Previous image (digest `833c2707...`, repository build `d831f4e`):
`registry.l3b.cc.cd/music@sha256:833c27070109431093ee609088d41c0ff516c07f7125d6725fb1d09fceb34040`.

## Update 2026-12-11 (third release): single Search entry

Build `5133dbb` (digest in the table above, deployed with only `MUSIC_IMAGE`
changed) removes the duplicate search field from the desktop sidebar: Search is
now one menu item. Previous image (build `09bd5b1`):
`registry.l3b.cc.cd/music@sha256:e7c1604035a24402b624532be06915ee38c6f91ed33be708e67f2ee4195a0c35`.

## Update 2026-12-11 (fourth release): Devices, synced theme mode, player fixes

Digest in the table above (repository build `06df49c`, registry tag
`music:b32bbc4`) adds **Devices / Play on** (multi-device control: device list,
live presence, remote transport, take-over, transfer with proof before the old
player stops, server-held queue and shuffle/repeat/autoplay, a combined Play on
and Party sheet), account-synced theme mode (default `system`, signed-out pages
always System+Mono), the left-aligned sign-in header, the reload-restore fix
(pending playback report flushed on page hide; fresher state wins) and a single
sidebar Search entry. **Schema:** additive only (`devices`, `account_playback`,
`connect_command_log`, `appearance_preferences.mode/mode_set`,
`history_events.segment_id`); older binaries ignore the new columns. Verified
after the swap: readyz ok, 698 history events kept, profile name and Mono
appearance row intact, sign-in page left-aligned and following the system colour
scheme in Mono, no CSP violations.

**Deployment path changed (Portainer retired 2026-12-11):** the stack now lives
in `/srv/compose/music/` (root-only). Update `MUSIC_IMAGE` in `secrets.env`, then
`sudo sh -c 'cd /srv/compose/music && docker compose --env-file secrets.env up -d'`.
Take a database backup first with the container stopped (`docker stop music`;
archive `/data/apps/music-player/data/music.db*`). Rollback image (previous
release, build `5133dbb`):
`registry.l3b.cc.cd/music@sha256:6018f2afd7f749f70249d2d89a0cbf97bf7597db8dd99c65f3a903761dd96940`.
Pre-release database backup: `/var/tmp/archive/music-prod-db-before-devices-release-20261211.tar.zst`;
previous `secrets.env` values: `/var/tmp/archive/music-secrets.env.before-devices-20261211`.
Not verified: an authenticated smoke test of Devices against the real library
(1Password CLI was not signed in), and everything that needs a physical phone.

## Git history rewritten again, 2026-12-11

The Music history was rewritten a second time so every commit uses the owner's
global Git identity (`Harsh-2002 <av7312002@gmail.com>`); contents are
unchanged (identical final tree, 79 commits, pack about 4 MB) and every commit
hash changed again. The build hashes in this file are the current ones; registry
tags and image digests are unchanged and remain authoritative. Pre-rewrite
backup: `/var/tmp/archive/Music-before-rewrite2-20261211.bundle`.

## Update 2026-12-11 (fifth release): controller timeline, device rows

Build `454818d` (digest in the table above), deployed with the native Compose
procedure: cold backup of `music.db` to `/BACKUP/music-pre-timeline-20261211`
(verified byte-identical), `MUSIC_IMAGE` changed in
`/srv/compose/music/secrets.env`, `scripts/stack config music`, then
`scripts/stack up music`. Fixes the controller timeline (the Go playback record
now carries the raw anchored position plus `serverTime`; the playing device
sends drift corrections), the `Not/A)Brand` device name, the Settings > Devices
row and the Play on sheet layout, and drops the idle App card. No schema
change. Verified after the swap: readyz ok, integrity ok, 733 history events,
profile and Mono/system appearance intact, sign-in page left-aligned in both
colour schemes, new client code served. Previous image (rollback, build
`f040f96` lineage `b32bbc4`):
`registry.l3b.cc.cd/music@sha256:cf510fcda642b06cb9842d8806c1ecf2597fc95a5f1fea8f9f1d603c5430eda3`.

## Update 2026-12-11 (sixth release): live account sync

Build `677b552` (digest in the table above), deployed with the native Compose
procedure (cold backup `/BACKUP/music-pre-livesync-20261211`, verified
byte-identical; `MUSIC_IMAGE` in `/srv/compose/music/secrets.env`;
`scripts/stack config music`; `scripts/stack up music`). Likes, playlists, the
profile name, the appearance and the library settings now change live on an
account's other open devices: the Go service publishes an `account` event on
the per-account device stream after each successful change (`favorite-track`,
`favorite-album`, `playlists`, `profile`, `appearance`, `library`), and the
tab that made the change skips its own echo through the `X-Music-Client` header.
A waiting app update is also applied silently when the app is hidden and
nothing is playing, downloading or in a Party room. No schema change.
Verified after the swap: readyz ok, integrity ok, 733 history events, profile
and Mono/system appearance intact, sign-in page left-aligned in both colour
schemes, live-sync code served. Rollback image (previous release, build
`454818d`):
`registry.l3b.cc.cd/music@sha256:5392aba61f460ba72a96fb0da87afa1c60b53d9561edec38b98033c7954388b4`.
Not verified: an authenticated check against the real library, and phones
(background and lock-screen behaviour, the installed app).

## Handoff, device detection and Party redesign, 2026-12-11

Build `bc81f6a` (digest in the table above) deployed with the Compose procedure
(`MUSIC_IMAGE` in `/srv/compose/music/secrets.env`; `scripts/stack config music`;
`scripts/stack up music`). Cold backup `/BACKUP/music-pre-handoff-20261211`
(`music.db`, verified byte-identical). The backup was taken about a minute
after the swap because the first copy step failed on file permissions (the
container was stopped throughout, and nothing had written yet). It changes:
failed state reports retry and the active player reconciles the server record;
handoff negotiates from the command payload and pre-warms paused loads;
device rename is removed (`PUT /api/v1/devices/{id}` returns 405; the
`name_custom` column stays and is cleared on re-registration); device naming
and detection are hardened (Brave, Edge/Opera on phones, webviews, ghost
duplicates); the Output row shows the chosen sink or System default/AirPlay/
Cast; the Party room has one Invite sheet, one people list and one Listen
control; account stores resync when the device stream reopens. No schema
change. Verified after the swap: readyz and healthz 200, no errors in the
log, new client code served (`System default`, handoff marks), rename route
405. Rollback image (previous release, build `677b552`):
`registry.l3b.cc.cd/music@sha256:09944b755430ef01aca35bbe6e6b88b9af5981668e87ccda5f93012e6b4a877f`.
Not verified: an authenticated check against the real library, phones
(background and lock-screen behaviour, AirPlay, installed app) and real
Jellyfin transcode start times.

## One splash and the phone tab bar, 2026-12-12

Build `e4442e6` (digest in the table above) deployed with the Compose
procedure (`MUSIC_IMAGE` in `/srv/compose/music/secrets.env`;
`scripts/stack config music`; `scripts/stack up music`). Cold backup
`/BACKUP/music-pre-splash-20261212` (`music.db`, taken with the container
stopped and verified byte-identical before the swap). It changes: the iOS
launch images (`/splash/*`, 304 PNGs) and their `apple-touch-startup-image`
links are gone, so the page splash is the only one on every surface (browser
tab, installed app, guest link) and never reveals onto an unrendered app;
`ICON_VERSION` is 3, so an existing iPhone install sees the one-time re-add
note in Settings (its captured launch image stays until it is re-added); the
phone tab bar is borderless, icon-only, 60 px, the four icons grouped 80 px
apart with a 64 × 40 active pill and a solid current icon; the mini player has
no expand chevron and a 44 px play button. No schema change. Verified after
the swap: readyz and healthz 200, no errors in the log, served HTML has no
startup-image links and sets the single splash, the served CSS carries the new
tab bar, `/splash/*` is gone. Rollback image (previous release, build
`bc81f6a`):
`registry.l3b.cc.cd/music@sha256:ceed21949fb449c62d6ce11495897cc992d7d6108009f0f2b2281e17d5b1013e`.
Not verified: phones (the installed iPhone app still showing its old launch
image until re-added, the blank moment before first paint, the tab bar on real
iOS and Android) and an authenticated check against the real library.

## Lock-screen cover and Invite sheet, 2026-12-12

Build `c3e9db1` (digest in the table above) deployed with the Compose procedure
(cold backup `/BACKUP/music-pre-lockart-20261212`, `music.db` copied with the
container stopped and verified byte-identical before the swap). The Media
Session cover is now an embedded 640 px `data:` image with `sizes` and `type`
(iOS could not load the page's `blob:` URL and showed a generic note), and the
Invite sheet drops its repeated hints and frames. No schema change. Verified:
readyz and healthz 200, no log errors, the data-URL artwork code is served.
Rollback image (previous release, build `e4442e6`):
`registry.l3b.cc.cd/music@sha256:6090a7d6a5534e35cfb1b87b897831592964165eadabcabb1e9af58caf0f24b3`.
Not verified: a real iPhone lock screen.

## Party as one shared room, tap to play and device fixes, 2026-12-12

Build `91505b5` (digest in the table above) deployed with the Compose
procedure (cold backup `/BACKUP/music-pre-party-20261212`, `music.db` copied
with the container stopped and verified byte-identical before the swap). A
deploy ends any live Party room (rooms are in memory). It changes:

- **Party:** one room for members and guests; everyone can play, pause, skip
  and add songs, the server advances the queue on its own timer, guests search
  the host's library through opaque tokens (rate limited), a song is queued
  once, phone listening is on by default for a guest link, and starting a party
  is a name and one button. Guest entries carry the adder's display name and a
  `mine` flag, never a member id or Jellyfin name.
- **Tap to play:** play badges on album, playlist, artist and genre cards, the
  Search top result and the desktop sidebar; Downloads rows and suggested songs
  play; Home shelf songs, Search top song and Related rows queue the list on
  screen.
- **Devices:** a tab whose client record is lost re-registers itself and never
  turns Play on off; Forget is refused for the caller's own device; the Output
  row is removed; the doubled `queue_add` command is fixed.
- **Now Playing:** the cover, blended background and heart recover after a
  device switch or transfer; the top bar no longer runs the Playing from line
  under its buttons; the lock-screen cover is the 320 px cover as an embedded
  image.
- Splash: focus moves to the heading only if nothing else has it when the
  splash leaves.

No schema change. Verified before the swap: whole Go module under `-race`, 555
browser specs across three lanes plus preview and release, the real-server
Party and device specs, and `tear` race hunts on the final binary (180 Jam
runs, 80 device-identity runs, no failures). Verified after: readyz and
healthz 200, no log errors, the guest search route answers 401 without a guest
cookie, `PUT /devices/{id}` is 405, the lock-screen data-URL code is served.
Rollback image (previous release, build `c3e9db1`):
`registry.l3b.cc.cd/music@sha256:3b20acb042c0196f770ec831b2b0c79be77db8c6719217edd29c346367295578`.
Not verified: real phones (autoplay prompt, background audio and the lock
screen for Party, the installed app), an authenticated check against the real
library, and Brave on Windows.

## Lock-screen cover as small JPEGs, 2026-12-12

Build `4566f08` (digest in the table above) deployed with the Compose
procedure (cold backup `/BACKUP/music-pre-artwork-20261212`, verified
byte-identical before the swap; a deploy ends live Party rooms). The Media
Session cover is now a short ascending list of embedded JPEGs (128, 256 and up
to 320 px) drawn from the cover the player already holds: iOS shows one image
from the list, older versions only a small one, and drops an image whose size
it cannot read (the previous single 320 px image could be a WebP). No schema
change. Verified: readyz and healthz 200, no log errors, the JPEG list code is
served. Rollback image (previous release, build `91505b5`):
`registry.l3b.cc.cd/music@sha256:feea77a1a9d625dae713100332bb0f03140be0594fdc48f0a2a2edfc541795e8`.
Not verified: a real iPhone lock screen and Control Center (iOS version
unknown); after the swap, fully close and reopen the installed app once.

## Persistent Party rooms, QR join, offline polish, 2026-12-12

Build `20245b8` (digest in the table above) deployed with the Compose
procedure (cold backup `/BACKUP/music-pre-persist-20261212`, `music.db` copied
with the container stopped and verified byte-identical before the swap). This
first deploy still ended live Party rooms (the previous build kept them in
memory); later restarts keep them. It changes:

- **Party rooms survive a restart.** New additive tables (`party_rooms` and
  five child tables; hashes only, no plaintext secret) are written through a
  coalescing writer (250 ms; bans, link and invite changes flush at once; a
  SIGTERM flushes everything) and restored before the server answers. A
  restart under 2 minutes continues playing; a longer outage restores paused.
  SIGKILL loses at most the last 250 ms of ordinary writes. The previous image
  ignores the new tables, so rollback needs no migration.
- **QR code** in the Invite sheet (on-device, lazy chunk), one "party"
  vocabulary, whole-row Add in Party search, guest card without a blank line.
- **Offline:** a dismissible offline line; the lock-screen and Control Center
  cover for downloaded songs; likes made offline are kept on the device and
  sent on reconnect; a downloaded song shows its heart; Settings > Downloads >
  "Download Liked Songs automatically" (installed app only).
- **Gaps:** art for songs without an album through the track route; the Home
  cover and the sidebar play buttons respond on touch; one Play button per
  Downloads row for assistive tech.

Verified before the swap: whole Go module under `-race`, 568 browser specs
across three lanes plus preview and release, the real-server Party and device
specs, `tear` hunts (100 Party-room runs on this build, 120 restart/kill runs
with one real SIGKILL-ban bug found and fixed). Verified after: readyz and
healthz 200, no log errors, guest search route answers 401 without a cookie,
the new setting and offline-dismiss code are served. Rollback image (previous
release, build `4566f08`):
`registry.l3b.cc.cd/music@sha256:f4c3ef3b4922bfe7f8aeebba3caee1db82af9d0a63f2efb95efbffb6036fdcb4`.
Not verified: real phones (QR scan, offline lock screen, installed app) and a
restart with a live guest connected; after the next deploy, check the log for
`party rooms restored`.

## In-app error pages and guest end screens, 2026-12-12

Build `7035da4` (digest in the table above) deployed with the Compose
procedure (cold backup `/BACKUP/music-pre-errorpages-20261212`, verified
byte-identical before the swap). Party rooms are restored from the database on
start, so this restart did not end live parties. It changes: a root
`+error.svelte` (not found, offline, failed page; the player and tab bar stay
and playback continues) replacing SvelteKit's bare "500 Internal Error"; one
centred end card for every guest end state; "Waiting for a song" when nothing
is queued; Forget and Show QR code labels aligned with the text above. No
schema or API change. Verified: readyz and healthz 200, no log errors, the new
code is served. Rollback image (previous release, build `20245b8`):
`registry.l3b.cc.cd/music@sha256:d3c5fb2f41a1f1453c6ed3e19f16d42295529cd01393a5e6dd63115f5dce05cb`.
Not verified: a real phone.

## Install nag lines removed, About rebuilt, 2026-12-12

Build `b3dd74b` (digest in the table above) deployed with the Compose
procedure (cold backup `/BACKUP/music-pre-about-20261212`, verified
byte-identical before the swap). The Downloads page and Settings no longer
carry "install to keep downloads" or the Offline and Downloads explanation
lines. Settings > About shows the purpose line, the app version (from
`frontend/package.json`, injected at build as `__APP_VERSION__`; bump it per
release) and the Jellyfin server name and version. No schema or API change.
Verified: readyz and healthz 200, no log errors, the new About code is served
and the old line is not. Rollback image (previous release, build `7035da4`):
`registry.l3b.cc.cd/music@sha256:a00b2b395e93f1461645c912f659aa29114418a8a7f6346213bf48994b2f993f`.

## Now Playing open and close transition, 2026-12-12

Build `b4afda6` (digest in the table above) deployed with the Compose
procedure (cold backup `/BACKUP/music-pre-transition-20261212`, verified
byte-identical before the swap). Opening and closing Now Playing is a short
view transition (page fade and settle; on a phone the mini-player cover grows
into the big cover and back), skipped for reduced motion, Save-Data, low-power
devices and swipe-back gestures. See `docs/ARCHITECTURE.md` in the Music repo.
No schema or API change. Verified: readyz and healthz 200, no log errors, the
transition code and styles are served. Rollback image (previous release, build
`b3dd74b`):
`registry.l3b.cc.cd/music@sha256:20f080c421b3544465e0bd70e2c43a7fae9e20cbdef23e8fc8e09060f83b9255`.
Not verified: how it feels on a real iPhone (iOS Safari 18 or later).

## Deployment backup cleanup, 2026-12-12

At the owner's request, removed all 11 standalone Music deployment backup
directories under `/BACKUP/music-pre-*`, the two Music production database
archives under `/var/tmp/archive`, and the associated saved Compose environment
file. These historical copies are no longer available for database recovery.
The running database, registry images, and shared backup sets were left intact.
The previous release image (`b3dd74b`) is still available locally for image-only
rollback.
