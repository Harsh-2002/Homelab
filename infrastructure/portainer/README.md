# Portainer

## Retired on l3b — 11 December 2026

All 29 running projects (42 containers) were verified through native Compose
under `/srv/compose/<stack>/docker-compose.yaml` without container recreation.
Use `--env-file secrets.env` from the stack directory where that protected file
exists. Existing bind mounts, network names, and running images were preserved.
For n8n, the handover targeted the five running services using `--no-deps` to
avoid rerunning the certificate initializer; the existing TLS volume matched.
Caddy and the AdGuard/Unbound project were the final handovers.

Backend isolation uses explicitly named internal networks. For Karakeep and
n8n, create the external Compose dependencies with
`docker network create --internal karakeep` and
`docker network create --internal n8n` on a fresh host. Karakeep reaches
Meilisearch and n8n reaches PostgreSQL on those networks; only their frontends
retain the ingress connection. Chrome and n8n's sandbox and search components
retain their existing network attachments. Verified Karakeep HTTPS and n8n
database-backed readiness after cutover.

Homepage was upgraded from `v2.7.0` to the verified stable `v2.10.0` image
through native Compose. The container became healthy and the private HTTPS
route continued to reject unauthenticated requests.

Portainer was stopped, archived cold, verified against the source and by
checksum, then its container was removed. The archive and checksum are under
`/BACKUP/portainer-retirement-20261211/`. The original data directory, Caddy route, exact Cloudflare record, and Homepage tile were removed after verification. The instructions below are historical.

## Image upgrades — 11 December 2026

Native Compose upgrades: Beszel hub 0.21.2, Frigate 0.18.4, Paperless-ngx
3.6.0, Karakeep 0.36.0 with Meilisearch v1.60.1, RustFS 1.0.7, Registry
3.1.4 (`registry:3`), Pocket ID v3.0.0, n8n 3.5.6 with PostgreSQL 18.7,
refreshed SearXNG `latest` and sandbox API/runner 1.19.0, refreshed Valkey
for Immich v3.4.2, and Ollama 0.40.21. Also verified Motrix 2.5.2, Homepage
v2.10.0, Home Assistant 2026.12.2, and Jellyfin 12.4. Cold rollback copies
are under `/BACKUP/upgrade-20261211/`; they contain credentials and must never
be committed or imported.

Final stage the same day: OpenCloud 7.2.4 -> **9.1.2** (the Production line, not
the Rolling 9.3.x) after a cold backup, applying the guide's configuration
patch (adds `auth_guest.service_account`, moves thumbnail settings) and
rebuilding the search index. `opencloud init --diff` must be run with
`--insecure false` and stdin closed or it loops on a prompt. AdGuard Home
0.107.80 -> **1.0.2** (same configuration schema), Unbound refreshed, and the
Caddy base image refreshed (the mounted custom binary was already the latest
2.11.9). Ollama moved to the internal `memory` network. A literal Soulseek
API key found in `infrastructure/arr/compose.yaml` was replaced by a required
variable; the key remains in Git history, so treat it as exposed and issue a
new one before the ARR stack is ever redeployed.

## Historical deployment

Portainer EE ran as a Docker Compose service on VM 204 `ctr`, with restored state in `/data/portainer` and its Compose files in `/data/apps/portainer`. It was served privately at `https://portainer.l3b.cc.cd` by Caddy, with its own login.

## Identity

Portainer uses native Custom OAuth/OIDC with Pocket ID. The provider client ID is `portainer`, its callback and redirect URL are exactly `https://portainer.l3b.cc.cd/`, and automatic user provisioning is enabled. The client secret is stored only in the `Pocket ID OIDC - portainer` API Credential item in the `HomeLab` 1Password vault; it is never committed.

Pocket ID is the normal sign-in path. The restored local Portainer administrator remains deliberately available as the break-glass fallback, so **Hide internal authentication prompt** remains off. After the first Pocket ID sign-in, confirm that `iam-anuragvishwakarma` has the intended environment role before relying on it for administration.

## Recovery and access

The restored Portainer state originated at the former `/EX/RECOVERY/2026-09-15/rootfs/opt/SRVR/Portainer/portainer_data` path. Recovery copied the database, cryptographic key material, configuration, and rollback copy into `/data/portainer` before the service was started. The external recovery tree was erased when the SSD was reformatted on 2026-09-23.

Recovery was validated on 2026-09-21 with the preserved database migrating from `2.45.0` to `2.45.1`. The live state and its local rollback copy under `/data/portainer` now require independent backups.

Portainer is configured to serve HTTP internally only at `10.1.1.4:9000`; Caddy terminates public-facing TLS and is the only supported browser entrypoint. The `--trusted-origins` setting is deliberately limited to `https://portainer.l3b.cc.cd`; the old `ctl.qzz.io` origin is not retained.

## Operations

```bash
cd /data/apps/portainer
sudo docker compose config --quiet
sudo docker compose up -d
sudo docker compose ps
curl --fail --silent --show-error http://10.1.1.4:9000/api/status
```

The live `.env` is local-only and must contain an immutable `PORTAINER_IMAGE` digest. Do not use an unreviewed `latest` tag: Portainer database schema upgrades are one-way. Take a Portainer backup and retain `/data/portainer/backups/portainer.db.bak` before deliberately moving to a new release.
