# BookOrbit — self-hosted reading library

BookOrbit is an open-source, self-hosted library and reader for ebooks, PDFs, comics, and audiobooks. It runs on the single Docker host as the native Compose stack `bookorbit`; the book files, application data, and PostgreSQL data live in host bind mounts under `/data/apps/bookorbit`. The public endpoint is [https://read.l3b.cc.cd](https://read.l3b.cc.cd), through Caddy with BookOrbit's own login. The iOS and Android apps connect directly to this server. Pocket ID at `https://auth.l3b.cc.cd` is also reachable publicly so the Pocket ID OIDC sign-in works away from the LAN/VPN.

## Topology

| Item | Value |
| --- | --- |
| Stack | `/srv/compose/bookorbit/docker-compose.yaml` (native Compose) |
| App | `bookorbit`, `ghcr.io/bookorbit/bookorbit:3.13.0@sha256:35efa51e56a50dc37df2d864da497395f3900cf8dd747ce8d8dc12e721b3d898` |
| Database | `bookorbit-db`, `pgvector/pgvector:pg18-trixie@sha256:63e9cea029fb69c2afb405eadc3e39e40d0619028d7745d203c04fd3352d3f2d` (PostgreSQL 18 + pgvector) |
| URL | `https://read.l3b.cc.cd` — public via Caddy; exact WAN DNS A `150.129.31.154`; AdGuard resolves LAN/WireGuard clients to `10.1.1.10` |
| Authentication | BookOrbit native login at the app; Pocket ID OIDC at `https://auth.l3b.cc.cd` (public passkey-only IdP, Caddy public handler; DNS A `150.129.31.154`) |
| Ingress | Caddy `bookorbit:3000` on `l3b`; no host port is published |
| Networks | `l3b` for Caddy; dedicated internal `bookorbit` network for app↔PostgreSQL only |
| App data | `/data/apps/bookorbit/app` → `/data` |
| Books | `/data/apps/bookorbit/books` → `/books` |
| PostgreSQL | `/data/apps/bookorbit/postgres` → `/var/lib/postgresql`; `PGDATA=/var/lib/postgresql/data/pgdata` |
| Runtime identity | App uses `PUID=1000`, `PGID=1000`; PostgreSQL uses the image's `postgres` user (999) |
| Secrets | `/srv/compose/bookorbit/secrets.env` (`0600 root:root`); a copy of the application/admin secrets is in 1Password HomeLab → `BookOrbit` |
| Baseline backup | `/BACKUP/bookorbit-20261219T065040Z` (`bookorbit.dump`, app data, books, compose/secrets, Caddyfile, SHA256SUMS) |
| Pre-deploy Caddy backup | `/BACKUP/bookorbit-20261219/Caddyfile.predeploy` |
| Pre-public Caddy backup | `/BACKUP/bookorbit-20261219/Caddyfile.prepublic` |

### Storage notes

- **Local bind storage, not direct Cairn S3.** BookOrbit's storage guide requires application data, PostgreSQL, and writable book paths on local filesystem storage. It has no S3 object-store backend for the active library. Cairn `notes` remains the source/archive bucket; the PDFs were copied into `/data/apps/bookorbit/books` with matching SHA-256 bytes.
- PostgreSQL 18's image declares `/var/lib/postgresql` as its volume root. The bind is mounted there, rather than on `/var/lib/postgresql/data`, so Docker does not create a shadowing anonymous volume. `PGDATA` is under `/var/lib/postgresql/data/pgdata`.
- The app root filesystem is read-only. `/tmp` is a tmpfs; app writes are limited to `/data` and `/books`. The app has only the capabilities its entrypoint needs to hand ownership to UID 1000; PostgreSQL only joins the internal network.

## Content

The library **Notes** (`library id 1`) holds the 13 PDFs imported from Cairn's `notes` bucket on 2026-12-19:

- `00-Start-Here.pdf`
- `Liquid-Options-Market-Primer.pdf`
- the eleven numbered `Engineering-Reading-2027/01…11-*.pdf` packs (Netflix, Google SRE, Stripe, Cloudflare, Discord, Figma, Shopify, WhatsApp, Zerodha, 37signals, Jeff Dean latency numbers)

Scan mode is **File as Book** (`book_per_file`) over `/books`, so each PDF is its own book. The scan added/updated all 13 items with no missing files. The Liquid PDF title was set to “Liquid — How to Find an Edge in the Options Market” in BookOrbit. Library uploads are enabled so the owner can add future files from the UI; the watched-folder flag is off.

## Pocket ID / authentication

- BookOrbit provider slug: `pocketid`, display name **Pocket ID**, issuer `https://auth.l3b.cc.cd`, scopes `openid profile email`.
- Pocket ID client: book-orbit confidential client, PKCE enabled, skip consent, restricted to the **`infrastructure-admins`** group. Allowed redirect URIs:
  - `https://read.l3b.cc.cd/oauth2-callback` (web)
  - `bookorbit://oauth2-callback` (native iOS app)
- Local account `iam-anuragvishwakarma` is the administrator. First Pocket ID sign-in linked that local account (preferred username match); `autoProvision` is off and local account linking is on. Local password sign-in remains enabled as break-glass (`DISABLE_LOCAL_AUTH=false`); registration is disabled.
- BookOrbit uses Caddy's public handlers for `read.l3b.cc.cd` and reaches Pocket ID at the public `auth.l3b.cc.cd` origin, so OIDC works when the browser/phone is off the LAN/VPN; AdGuard's internal wildcard still sends local clients to `10.1.1.10`. `OIDC_ALLOW_LOCAL_ISSUERS=true` is set because the issuer resolves to the private address from inside the app network. Caddy's public wildcard certificate is trusted by the app container; no custom CA mount is needed. Pocket ID remains passkey-only.

## Operations

```bash
scripts/stack ps bookorbit
scripts/stack logs bookorbit app --since 15m
scripts/stack config bookorbit
curl -fsS https://read.l3b.cc.cd/api/v1/health
curl -fsS -o /dev/null -w '%{http_code}\n' https://read.l3b.cc.cd/api/v1/libraries   # expect 401 without a session
```

- **Health:** the image healthcheck probes `http://127.0.0.1:3000/api/v1/health` via `wget`; the Compose database healthcheck uses `pg_isready`.
- **Updates:** bookorbit is pinned by image digest and labelled Watchtower-disabled. Read release notes, take a fresh cold/consistent backup, pre-pull the new exact tag, update the tag+digest in the live Compose file, run `scripts/stack config bookorbit` and `scripts/stack up bookorbit app` (never use `down`/`-v`/prune). Check migrations, health, OIDC login and a PDF. Roll back by restoring the previous Compose file and backup; if a migration is one-way, restore the DB dump/data as well.
- **Caddyfile update warning:** `/data/apps/caddy/Caddyfile` is bind-mounted as a single file. Update it in place (for example `sudo tee /data/apps/caddy/Caddyfile < infrastructure/l3b/Caddyfile >/dev/null`), then validate/reload with `docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`. Replacing the host file with `install`/rename breaks the container's bind mount until Caddy is restarted.
- **Backup:** take a consistent PostgreSQL dump with `docker exec bookorbit-db pg_dump -U bookorbit -Fc bookorbit` plus copies of `/data/apps/bookorbit/app` and `/data/apps/bookorbit/books`; verify the dump with `pg_restore -l`. The baseline backup is root-only (`/BACKUP/bookorbit-20261219T065040Z`). Copy the Compose file and protected `secrets.env` alongside it.
- **Restore:** restore `postgres` data/dump, `app`, and `books` to the same paths, bring up `scripts/stack up bookorbit`, then verify health, OIDC login, library count (13 books), and one PDF page.

### Verification record — 2026-12-19

- Both containers healthy; app health JSON reports database `up`.
- Internal `read.l3b.cc.cd` resolves to Caddy `10.1.1.10` and public Cloudflare DNS returns `150.129.31.154`; `auth.l3b.cc.cd` has the same split-horizon mapping. Caddy serves the exact public handlers for both; no host port published. Public routed requests to `read` return 200 for `/` and `/api/v1/health`, and 401 for `/api/v1/libraries`; public `auth` returns 200 and its OIDC discovery document resolves to `https://auth.l3b.cc.cd`.
- Local admin login and initial setup succeeded through `/api/v1`; Pocket ID provider discovery/test returned `connected`; browser OIDC sign-in landed on the dashboard as Anurag and linked the local account. A second Chromium session with host resolution pinned to the WAN address completed the same Pocket ID login through the public `auth` and `read` origins.
- Library scan completed: 13 added, 13 updated, 0 missing; stats `totalBooks=13`, `totalSizeBytes=26068638`, format `pdf`.
- PDF reader opened *Cloudflare’s Postmortems* (30 pages); page navigation persisted to BookOrbit progress (page 3, 10%).
- `GET /api/v1/libraries` without a session returned `401`.
- Physical iPhone app install/sign-in has not been done from this host; the `bookorbit://oauth2-callback` URI is registered in the Pocket ID client and should be tested after installing the app.

### Rollback / retirement

1. Restore `/BACKUP/bookorbit-20261219/Caddyfile.prepublic` to `/data/apps/caddy/Caddyfile` in place and reload Caddy (or restart Caddy if the bind was replaced). This returns BookOrbit and Pocket ID to private handlers.
2. Revert DNS: delete the public `read.l3b.cc.cd` A record and set `auth.l3b.cc.cd` back to the private `10.1.1.10` A record (or restore the previously recorded DNS state).
3. Stop the `bookorbit` stack services; preserve `/data/apps/bookorbit` and the database dump for reconciliation. Do not prune volumes or delete data without an explicit request.
4. Remove the `bookorbit` client and provider configuration from Pocket ID only if retiring the service permanently.

References: [BookOrbit installation](https://bookorbit.app/installation) · [OIDC](https://bookorbit.app/oidc) · [mobile apps](https://bookorbit.app/mobile-apps) · [storage requirements](https://github.com/bookorbit/bookorbit/blob/main/docs/STORAGE.md)
