# Immich

> **Current state (20 December 2026):** native Compose stack `immich` at `/srv/compose/immich` (mirrored in [`infrastructure/l3b/immich.compose.yaml`](../l3b/immich.compose.yaml)) runs **Immich v4.0.0** with **PostgreSQL 19.0 / VectorChord 1.5.0** at `https://photos.l3b.cc.cd`. The Portainer IDs, `/data/immich/...` paths, and PostgreSQL 14 references below are historical; see [Upgrade to v4.0.0 and PostgreSQL 19](#upgrade-to-v400-and-postgresql-19-20-december-2026).

Immich runs on VM 204 `ctr` as the Portainer Stack `immich` (ID `147`) on the `Aether` endpoint. It is available at `https://photos.l3b.cc.cd`.

## Storage and access

| Purpose | Path |
| --- | --- |
| Portainer Stack state and runtime environment | `/data/portainer/compose/147/` |
| Preserved recovery environment source | `/data/apps/immich/.env` |
| Uploaded assets, thumbnails, encoded video, profiles, and backups | `/data/immich/media` |
| Machine-learning models | `/data/immich/model` |
| PostgreSQL 14 data | `/data/immich/postgres` |

The service binds only to VM 204's LAN address at `10.1.1.4:2283`. Caddy provides the TLS endpoint. `photos.l3b.cc.cd` is an intentional public, DNS-only exception with native Immich authentication; Tinyauth is deliberately not placed in front of its API so browser and mobile clients work normally.

`immich-server` uses the passed-through Intel UHD 630 render device and Quick Sync (`qsv`) for video transcoding. Machine learning uses OpenVINO on CPU, matching the preserved deployment.

## Recovery contract

The recovered database was created by Immich `v3.1.0` and was upgraded to `v3.2.2` after a protected pre-upgrade PostgreSQL dump at `/data/immich/backups/immich-pre-v3.2.2-20260921T173432Z.sql.gz` (mode `0600`). It uses PostgreSQL 14 with the pinned VectorChord image and Valkey 9 cache image in `compose.yaml`. The upgrade completed with all containers healthy, Caddy returning the native login page, and a real Quick Sync encode passing. Immich does not support downgrades; read release notes and take a fresh backup before changing `IMMICH_VERSION`.

The preserved `.env` is owned by `root`, mode `0600`, and contains the recovered database password. Its values are entered into the Portainer Stack environment during recovery and are never committed. Portainer owns the running Stack; do not run a separate `docker compose up` from `/data/apps/immich`. `.env.example` is illustrative only.

## Operations

Use Portainer to inspect, redeploy, or stop the `immich` Stack. Update the tracked `compose.yaml` first, then redeploy that same definition through the Stack; do not edit an independent Compose file on `ctr`.

For a read-only host check:

```bash
ssh ctr 'sudo docker ps --filter name=immich --format "table {{.Names}}\t{{.Status}}"'
```

Validate the server locally and through Caddy:

```bash
curl --fail --silent --show-error http://10.1.1.4:2283/api/server/ping
curl --resolve photos.l3b.cc.cd:443:10.1.1.3 https://photos.l3b.cc.cd/api/server/ping
```

Do not use automatic image-updaters for Immich. Upgrades are deliberate, reviewed operations because they can include database migrations.

## Identity

Immich uses native Pocket ID OIDC. The dedicated confidential `immich` client is restricted to the `infrastructure-admins` group and uses issuer `https://auth.l3b.cc.cd`, scope `openid email profile`, `RS256` ID tokens, and `client_secret_post` token authentication. It permits exactly these redirect URIs:

- `https://photos.l3b.cc.cd/auth/login`
- `https://photos.l3b.cc.cd/user-settings`
- `app.immich:///oauth-callback`

The mobile callback is required for the official iOS and Android applications. Pocket ID's backchannel-logout callback is `https://photos.l3b.cc.cd/api/oauth/backchannel-logout`.

The existing Immich account was explicitly linked through **User Settings → OAuth** before normal OIDC use. It matches Pocket ID's verified email `iam.anuragvishwakarma@gmail.com`, so the library remains under the same user rather than a new account. Auto-registration and auto-launch are both disabled. Native password login remains enabled as a deliberate break-glass path. The current OIDC client ID and secret are fields in the existing `HomeLab` → `Immich Photos` 1Password item; no separate or duplicate vault item exists.

## 2026-11-03 backups marker

Redeploying the stack (to add Watchtower labels) recreated `immich` and exposed
a latent gap: `/data/apps/immich/media/backups` did not exist, so the server's
system-integrity check failed with

```text
Failed to read (/data/backups/.immich): ENOENT
microservices worker exited with code 1
```

and the container entered a restart loop while `photos.l3b.cc.cd` returned 502.
Immich requires a `.immich` marker file in every media subfolder. The five other
folders already had one; `backups` had never been created. Fixed with:

```sh
sudo install -d -o 1000 -g 1000 -m 755 /data/apps/immich/media/backups
sudo install -o 1000 -g 1000 -m 644 /dev/null /data/apps/immich/media/backups/.immich
```

The container then started healthy and the site returned 200. Keep the folder in
any future restore; it is not created automatically on an existing media tree.

## 2026-11-04 ONNX Runtime telemetry disabled

Immich Machine Learning runs ONNX Runtime, whose **telemetry is on by default**
in the upstream Docker build and reports to
`mobile.events.data.microsoft.com`. AdGuard's query log proved it here: 46
resolutions of that host from `10.1.3.1` (the Docker gateway) in one day, plus
older entries for `v10.events.data.microsoft.com`.

Two independent controls were applied:

1. `ORT_DISABLE_TELEMETRY: "1"` in the `immich-ml` service environment
   (Portainer stack 147 and the tracked Compose file).
2. AdGuard user rules, so the endpoint fails even if a future image forgets the
   variable:

   ```text
   ||mobile.events.data.microsoft.com^
   ||v10.events.data.microsoft.com^
   ||self.events.data.microsoft.com^
   ```

Verified after the change: `dig mobile.events.data.microsoft.com @10.1.1.10`
returns `0.0.0.0`, a container resolves it to `::`, and the container reports
`ORT_DISABLE_TELEMETRY=1`. Note that `10.1.1.1` is the **router**, not AdGuard —
testing against it bypasses the homelab filters entirely; the resolver is
`10.1.1.10`.

## Upgrade to v3.4.2, 19 November 2026

Upgraded v3.3.6 -> v3.4.2 (crossing 3.4.0). Release notes: 3.4.0 adds workflow filters and
triggers, JPEG XL, many security fixes and a CSP change (no `unsafe-inline`); 3.4.1 and 3.4.2
are bug fixes (3.4.1 also bundles FUTO Backups 1.16.0). No manual migration steps were listed.

Procedure used (Immich cannot be downgraded): `pg_dump` of the `immich` database
(`docker exec immich-postgres pg_dump -U postgres -d immich`, gzip, root-only mode 0600,
integrity-checked, 73 tables), pre-pulled both images, then
`infrastructure/portainer/stack-update.py 147 --sub 'immich-server:v3.3.6=immich-server:v3.4.2'
--sub 'immich-machine-learning:v3.3.6=immich-machine-learning:v3.4.2'
--env L3B_IMMICH_IMMICH_VERSION=v3.4.2`.

Verified: all four containers healthy, server and `photos.l3b.cc.cd` report 3.4.2 and return
200, migrations ran with no error, row counts equal the pre-upgrade dump (9,594 assets, 2 users),
media folders and the `backups/.immich` marker intact, `/dev/dri/renderD128` still mapped. The new
FUTO Backups ("Yucca") state generated a master key under `/data/backups/yucca` on first start;
it is a log WARN, not an error. Not tested: an actual upload, a video encode with Quick Sync,
OIDC login, or the mobile app.

**The live Portainer stack pins the image tags in its compose text** and has the `L3B_IMMICH_*`
variables, so it differs from the tracked `compose.yaml` (which uses `${IMMICH_VERSION}`). Bump
the tags in the live stack. The paths in the older sections above (`/data/immich/...`, VM 204)
are from the retired layout; the host paths are `/data/apps/immich/{media,postgres}`.
## Native Compose backend isolation

On 11 December 2026 the Valkey 9 image digest was refreshed. Both Immich
application images remain on v3.4.2.

The live stack is `/srv/compose/immich/docker-compose.yaml`. Its external
`immich` network was created with `docker network create --internal immich`.
Postgres and Valkey attach only to `immich`; the web service attaches to
both `immich` and `l3b`. Machine learning remains on `l3b`.
The handover was verified by checking network membership, backend DNS
resolution from the web container, container health, and the HTTPS ping.

## Upgrade to v4.0.0 and PostgreSQL 19, 20 December 2026

Upgraded native Compose stack `immich` from Immich v3.4.2 / PostgreSQL 14.19 /
VectorChord 0.4.3 / pgvector 0.8.1 to Immich **v4.0.0** with **PostgreSQL 19.0**,
**VectorChord 1.5.0**, pgvector 0.8.1, and the existing Valkey 9 cache image.
Immich v4.0.0 is a major release: Postgres 19 is recommended and now the default; the
server caches ephemeral data in `/cache`; ML model revision defaults to `v2`; Helmet
CSP/HSTS/frame headers are on by default; form bodies are disabled outside explicit
endpoints; and mobile apps below v3 are unsupported. API/SDK changes (cursor search,
nullable fields, removed `resized`, etc.) do not affect our setup beyond keeping the
web/mobile clients current.

### Cold backup (before any changes)

- `/BACKUP/immich-pre-v4.0.0-20261219T183015Z` (root-only `0700`):
  - `immich-pre-v4.0.0.sql.gz` (68 MiB, 86 `CREATE TABLE` statements) and
    `immich-globals-pre-v4.0.0.sql.gz` from live PostgreSQL 14.19;
  - `postgres-data-pg14.tar` (534 MiB) cold copy of `/data/apps/immich/postgres`
    taken after stopping all four containers; verified with `tar -d` (no diffs);
  - `media/` full 88 GiB cold copy (29,826 files) verified by cold rsync dry-run,
    identical byte total `93,759,985,588`, including all six `.immich` markers;
  - `docker-compose.yaml`, `secrets.env`, `pre-upgrade-info.txt`, and `SHA256SUMS`
    (all checksums verified with `sha256sum -c`).
- Baseline: 9,747 assets, 2 users, 43 albums, 19,778 `asset_file` rows,
  9,512 `smart_search` rows, 8,304 `face_search` rows, 86 public tables, and 200
  rows in the legacy `migrations` table.
- Pre-pulled `immich-server:v4.0.0`,
  `immich-machine-learning:v4.0.0`,
  `postgres:19-vectorchord1.5.0-upgrade` (digest `03b67618…`), and
  `postgres:19-vectorchord1.5.0`.

### Procedure and the legacy `vectors` extension

1. Updated the live stack to the digest-pinned v4.0.0 images and added
   `/data/apps/immich/cache:/cache` (owner `1000:1000`, mode `0755`); set
   `L3B_IMMICH_IMMICH_VERSION=v4.0.0` in `/srv/compose/immich/secrets.env`.
2. The first start of the `19-vectorchord1.5.0-upgrade` image failed inside
   `pg_upgrade` with `could not load library "vectors" ... No such file or directory`
   in database `immich`. The database still carried the legacy pgvecto.rs `vectors`
   0.2.0 extension and schema from the original 2025 restore, and `postgresql.conf`
   still listed `shared_preload_libraries = 'vchord.so, vectors.so'`. This matches
   Immich issue #34216. `face_search` and `smart_search` were already on pgvector
   `vector(512)` with VectorChord indexes, and no external object depended on the
   legacy extension.
3. Started the previous PostgreSQL 14 image temporarily on the stopped data
   directory (no network), verified dependencies, then ran
   `DROP EXTENSION IF EXISTS vectors RESTRICT; DROP SCHEMA IF EXISTS vectors;` and
   `ALTER SYSTEM SET shared_preload_libraries = 'vchord.so';`; also edited the copied
   `postgresql.conf` line to `vchord.so`.
4. Re-ran the upgrade image. `major-upgrade.sh` archived the old cluster to
   `/data/apps/immich/postgres/14.bak` and reported `Major upgrade 14 -> 19 complete`.
   PostgreSQL started as 19.0; Immich applied its migrations (`No schema drift
   detected`) and recreated `vchord=1.5.0`.
5. Switched to the plain image
   `ghcr.io/immich-app/postgres:19-vectorchord1.5.0@sha256:a1c18549…` and recreated only
   `immich-postgres` with `scripts/stack up immich immich-postgres`, so the upgrade
   image's "only for upgrading" warning no longer applies. After verification removed
   `14.bak` from the live volume; the `/BACKUP` cold copy remains.
6. **v4.0.0 core plugin workaround (Immich issue #34214):** on first start the core
   plugin row was stuck at version 2.0.1 while the image ships 2.0.2, causing a
   duplicate-key error on `plugin_name_uq`. Stopped `immich`, ran
   `UPDATE plugin SET version = '2.0.2' WHERE name = 'immich-plugin-core'`, and
   restarted; the plugin loaded cleanly as `immich-plugin-core@2.0.2`.

### Verified after upgrade

- All four containers (`immich`, `immich-ml`, `immich-postgres`, `immich-redis`)
  healthy on the current images; old v3.4.2, PG14, and upgrade images were removed
  after verification.
- `https://photos.l3b.cc.cd/api/server/version` returns `4.0.0` (featureLevel 5);
  `/api/server/ping` returns `pong`; `/auth/login` and `/` return HTTP 200 with the
  Helmet CSP/HSTS/frame headers present. Public feature flags show OAuth and password
  login still enabled.
- Database: PostgreSQL 19.0, `vchord=1.5.0`, `vector=0.8.1`; tables 86 -> 89 (added
  `asset_upload`, `futo_backups_api_keys`, `futo_backups_restic_endpoints`); row counts
  preserved (9,747 assets, 2 users, 43 albums, 19,778 asset files, 9,512 smart-search
  rows, 8,304 face-search rows); Immich migrations completed with no schema drift and
  `kysely_migrations` records v4.
- Media: 29,826 files / `93,759,985,588` bytes unchanged in `/data/apps/immich/media`;
  all six `.immich` markers intact (including `backups/.immich`); `/cache` mount present
  and empty on first start; `ORT_DISABLE_TELEMETRY=1` retained.
- Live data path: `data_directory=/var/lib/postgresql/data/19` maps to
  `/data/apps/immich/postgres/19`; Postgres uses the SSD template (`/data` is an SSD);
  `shared_preload_libraries` resolves to `vchord.so`.
- Observed benign warnings/limits: `IMMICH_MACHINE_LEARNING_URL` is deprecated in v4
  (still supported; new config uses `IMMICH_CONFIG_MACHINE_LEARNING_URLS`); the log
  records "Lost leadership"/"Acquired leadership" around the Postgres restart. ML
  inference, a real upload/Quick Sync encode, OIDC login, passkeys, FUTO Backups,
  Apprise notifications, and physical mobile apps were not exercised in this
  maintenance window. Existing CLIP model config is preserved by the v4
  `KeepClipModelForExistingInstances` migration; model cache is retained.

### Rollback

Immich does not support application downgrades and the PostgreSQL 19 data directory
is one-way. To roll back, stop all four containers, restore `/data/apps/immich/postgres`
from `postgres-data-pg14.tar` (or the `.sql.gz` dump), restore
`/srv/compose/immich/docker-compose.yaml` and `secrets.env` from the backup, restore
media from backup if modified, then pull the old pinned images and start with
`scripts/stack up immich`.
