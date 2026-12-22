# Reader — private reading library

Reader is the single-owner reading library for PDF, EPUB, Markdown, TXT, HTML, DOCX and CBZ documents, plus sandboxed self-contained HTML artifacts published from the UI or over MCP. It runs on the single Debian Docker host as the native Compose stack `reader`; the app data lives under `/data/apps/reader` and the document originals live in the private Cairn bucket `reader`. The private endpoint is [https://read.l3b.cc.cd](https://read.l3b.cc.cd), behind Caddy's LAN/WireGuard source gate and Reader's own login; the MCP endpoint is `https://read.l3b.cc.cd/mcp`.

## Topology

| Item | Value |
| --- | --- |
| Stack | `/srv/compose/reader/docker-compose.yaml` (native Compose) |
| Repo mirror | [infrastructure/l3b/reader.compose.yaml](../l3b/reader.compose.yaml) |
| Image | `registry.l3b.cc.cd/reader:0.1.0-68634fe@sha256:696a90cd37ac0ded8033dc0eb85af627174fc4d3e6281fc93f0a3018ce1a0575` |
| URL | `https://read.l3b.cc.cd` — private via Caddy; public Cloudflare returns NXDOMAIN |
| Ingress | Caddy `reader:3000` on `l3b`; no host port is published |
| App data | `/data/apps/reader` → `/data` (owner `1000:1000`, mode `0700`) |
| Secrets | `/srv/compose/reader/secrets.env` (`0600`, `root:root`); never print or commit it |
| Document storage | Cairn bucket `reader` via internal `http://cairn:7373` (path-style); dedicated Cairn user `reader` with a bucket policy scoped to `reader` |
| Backups | `S3_BACKUP_ENABLED=true`; metadata snapshots under `_backups/reader/<timestamp>/` in bucket `reader` |
| Pre-change Caddy backup | `/BACKUP/reader-20261219T174137Z/Caddyfile.prechange` (deployment compose/secrets copies also retained root-only) |
| Runtime identity | Container user `1000:1000`; read-only rootfs, `/tmp` tmpfs, all capabilities dropped, `no-new-privileges` |
| Health | Docker healthcheck calls `http://127.0.0.1:3000/api/health`; returns `database`/`storage` state |

### Storage modes

Reader supports `local`, `sqlite`, and `s3` document backends, switched explicitly in Settings or via `POST /api/storage/switch`. The active backend and generation are persisted in `storage_state` and survive env changes. A switch copies and SHA-256/size-verifies every document before an atomic cutover and cleanup. Production uses `STORAGE_BACKEND=s3` with Cairn bucket `reader`; `local` and `sqlite` are still available for verified mode changes. Backups use the same S3 configuration and `S3_BACKUP_ENABLED=true`.

The production container sets `BODY_SIZE_LIMIT=270000000` (matching the Reader Docker image) so uploads up to `MAX_UPLOAD_BYTES=262144000` plus multipart overhead are accepted by adapter-node. It also sets `ADDRESS_HEADER=X-Forwarded-For` and `XFF_DEPTH=1` for Caddy.

## Content

The 13 PDFs from Cairn bucket `notes` were copied into bucket `reader` under `library/<original filename>.pdf` (26,068,638 bytes total; verified size and SHA-256 against `notes`):

- `00-Start-Here.pdf`
- `Engineering-Reading-2027/01-Netflix-Chaos-Engineering.pdf`
- `Engineering-Reading-2027/02-Google-Site-Reliability-Engineering.pdf`
- `Engineering-Reading-2027/03-Stripe-API-Design.pdf`
- `Engineering-Reading-2027/04-Cloudflare-Postmortems.pdf`
- `Engineering-Reading-2027/05-Discord-Database-Migrations.pdf`
- `Engineering-Reading-2027/06-Figma-Postgres-Scaling.pdf`
- `Engineering-Reading-2027/07-Shopify-Modular-Monolith.pdf`
- `Engineering-Reading-2027/08-WhatsApp-Tiny-Team-at-Scale.pdf`
- `Engineering-Reading-2027/09-Zerodha-Boring-Tech-Stack.pdf`
- `Engineering-Reading-2027/10-37signals-Leaving-the-Cloud.pdf`
- `Engineering-Reading-2027/11-Jeff-Dean-Latency-Numbers.pdf`
- `Liquid-Options-Market-Primer.pdf`

The pre-existing `notes` bucket and its `README.md` are unchanged. All 13 PDFs are synced into the Reader catalog in S3 mode, extracted and `ready`, with their original basenames preserved as titles.

## Owner account and authentication (completed 2026-12-20)

The single owner account `iam.anuragvishwakarma@gmail.com` was created through `/setup`, and Pocket ID was linked explicitly to that owner account. The local break-glass login credentials are stored in the HomeLab 1Password item `Reader` (`username` = owner email, `password` = generated local password). Normal sign-in is **Sign in with Pocket ID**; no account is auto-provisioned and unlinked Pocket ID identities are still rejected.

`SETUP_TOKEN` was removed from `/srv/compose/reader/secrets.env` and the root-only deployment copy after the owner existed, and the container was recreated. `/api/setup/status` returns `needsSetup:false`, `/api/setup/owner` cannot create another owner, and the login page shows the Pocket ID option.

Pocket ID client: `reader` (confidential, PKCE enabled, skip consent, restricted to group `infrastructure-admins`), issuer `https://auth.l3b.cc.cd`, callback `https://read.l3b.cc.cd/api/auth/callback/pocketid`, logout callback `https://read.l3b.cc.cd`. The client secret is in `/srv/compose/reader/secrets.env` and the HomeLab 1Password item `Pocket ID OIDC - reader`; the app auth secret and bucket-scoped S3 credentials are also in the `Reader` 1Password item.

## Operations

```bash
cd /home/dev/Homelab
scripts/stack ps reader
scripts/stack config reader
scripts/stack logs reader reader --since 15m
curl -fsS https://read.l3b.cc.cd/api/health
curl -fsS https://read.l3b.cc.cd/api/setup/status
curl -sS -o /dev/null -w '%{http_code}\n' https://read.l3b.cc.cd/api/documents   # 401 without session
```

### Caddyfile updates

`/data/apps/caddy/Caddyfile` is bind-mounted as a single file. Update it in place (do not replace with `install`/rename):

```bash
sudo tee /data/apps/caddy/Caddyfile < infrastructure/l3b/Caddyfile >/dev/null
sudo docker exec caddy /usr/bin/caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo docker exec caddy /usr/bin/caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

The Reader handler is inside the private route, after the `@outside` source gate, so Caddy returns its custom 403 page to LAN/VPN-unapproved sources. There is no public Reader handler and no public DNS record. `read.l3b.cc.cd` has an exact DNS-only Cloudflare `A` record to `10.1.1.10` (TTL 300); validate with:

```bash
dig @1.1.1.1 read.l3b.cc.cd A +short          # 10.1.1.10
dig @10.1.1.10 read.l3b.cc.cd A +short         # 10.1.1.10 (AdGuard internal wildcard)
sudo python3 infrastructure/l3b/verify-public-dns.py
```

`public-dns.py` and `verify-dns-policy.py` include `read.l3b.cc.cd` in the private origins list. Note: the repository's `verify-dns-policy.py` also contains a pre-existing public-host probe for the retired `dev.l3b.cc.cd` endpoint, which currently receives the private 403 page; this is unrelated to Reader and was not changed here. The Reader private route was tested directly with a synthetic untrusted source and returned the custom 403/no-store response, while LAN/VPN requests reach the app.

### Updates

Read the release/migration notes; Reader runs Drizzle migrations automatically on start. Before changing the image, take a backup from Settings (or `POST /api/backup`), and if compatibility is uncertain take a cold copy of `/data/apps/reader` and export the bucket `reader` objects. Build and push a new image to the private registry, pin its tag plus digest in both `/srv/compose/reader/docker-compose.yaml` and the repo mirror, then:

```bash
scripts/stack config reader
scripts/stack up reader reader
scripts/stack ps reader
```

Roll back by restoring the previous Compose file and image; restore data/cold copies if a migration is not backward-compatible. Never run `docker compose down -v`, prune volumes, or replace `/data/apps/reader` without an explicit backup.

### Backup and restore

Backups are created by the app job (`POST /api/backup` or Settings → Backup) and write `reader.db` (`VACUUM INTO` snapshot) plus `manifest.json` under `_backups/reader/<timestamp>/`. In S3 mode they contain the catalog/metadata snapshot; the bucket originals are themselves the storage source of truth (keep bucket data backed up independently). Local-mode backups include originals; SQLite-mode snapshots include chunked blobs. The server keeps the newest 7 backup folders and verifies size/SHA-256 as it writes. Restore is a CLI operation with `npm run backup:restore -- --into <empty-dir> [--from <timestamp>]` from a development checkout using the same S3 environment; never restore over a live data directory.

### Cairn bucket policy

Bucket `reader` is owned by the Cairn root administrator. Cairn user `reader` (display name `reader`, a member) has S3 credentials stored in `/srv/compose/reader/secrets.env`; the bucket policy grants only that user:
- `s3:ListBucket`, `s3:GetBucketLocation` on `arn:aws:s3:::reader`
- `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` on `arn:aws:s3:::reader/*`

Access to `notes`, `artifact`, and other buckets is denied (verified with the `reader` S3 credentials). The app's `S3_ENDPOINT` is the internal service address `http://cairn:7373`; the root credentials are not present in Reader's stack environment.

### Verification record — 2026-12-19

- Built and pushed `registry.l3b.cc.cd/reader:0.1.0-4eeebd9` from commit `4eeebd9`; deployed through native Compose with digest pin; container healthy, `/api/health` returned 200 with `status=ok`, `database=up`, `storage=up`.
- Temporary owner verification (subsequently removed and data reset): setup API 201, login/local session, OIDC account link endpoint, Pocket ID authorize redirect with `redirect_uri=https://read.l3b.cc.cd/api/auth/callback/pocketid` and PKCE; S3 sync added 13 PDFs (0 errors) and all 13 reached `ready`; PDF original magic/size and text export (29,278 chars) passed.
- Upload/read: 1,620,000-byte text upload (above adapter-node's 512 KiB default) returned 201; original read matched byte-for-byte; Range `0-99` returned 206; reading content and progress persistence passed; text→HTML export (1,680,200 chars) passed.
- Backup job completed; bucket contained `_backups/reader/<timestamp>/manifest.json` and `reader.db`; manifest counts matched (users=1, documents=14, progress=1) and downloaded snapshot passed `PRAGMA integrity_check`.
- Storage switch S3 → local → S3 completed on real Cairn (generations 2 and 3, 14 objects / 27,688,638 bytes copied and verified); post-switch original read matched; local originals cleaned after cutover.
- Verification data, temporary owner/session files, test objects and test backups were removed. Final production state has a fresh empty Reader database (setup pending, no owner), active S3 storage configuration, and the final bucket contains exactly the 13 imported PDFs.
- DNS: Cloudflare exact DNS-only A record `read.l3b.cc.cd -> 10.1.1.10`, TTL 300; no wildcard; authoritative/recursive checks and `verify-public-dns.py` passed. Caddy serves Reader only through the private source gate.

### Verification record — 2026-12-20

- Owner account `iam.anuragvishwakarma@gmail.com` created through `/api/setup/owner` (HTTP 201); HomeLab 1Password `Reader` updated with the owner email/local break-glass password and verified.
- Pocket ID account linking completed through the real OIDC authorization flow; a fresh browser session signed in via Pocket ID only, `/api/documents` returned 200, `/api/account/oidc` reported linked, and the test session signed out.
- Library sync scanned 13 objects, added 13, reported 0 errors; all 13 PDFs reached `ready` with original filenames preserved. `04-Cloudflare-Postmortems.pdf` original read returned 3,428,733 bytes with `%PDF-` magic; content kind `pdf`.
- Baseline backup written to `_backups/reader/2026-12-19T19-04-50-824Z/` (`manifest.json` + `reader.db`): manifest counts `users=1`, `documents=13`, `progress=0`; downloaded snapshot passed `PRAGMA integrity_check` and contains 13 documents.
- `SETUP_TOKEN` removed from active and backup `secrets.env`; container recreated; health `status=ok`, `database=up`, `storage=up`; setup status `needsSetup:false`, `oidcConfigured:true`; login page shows **Sign in with Pocket ID**. Local login using the 1Password-stored break-glass credential returned 200 with 13 ready documents and `linked:true`, then signed out.

### Verification record — 2026-12-22

- Built and pushed `registry.l3b.cc.cd/reader:0.1.0-dacc890@sha256:1b78112ac307ef02ce67c0e0e82e2123debcb773b0f7d8638b44826ef5f033ee` from Reader commit `dacc890` (sandboxed HTML artifacts, MCP agent publishing with artifact tags, owner profile display name, Buzz-style multi-column settings cards, and aligned Continue reading cards).
- Cold backup `/BACKUP/reader-dacc890-20261222T134736Z/` (root-only `700`, data + compose/secrets + image references); copied database passed `PRAGMA integrity_check` with 14 documents and 1 owner before upgrade.
- Stopped `reader`, copied state, updated the live `/srv/compose/reader/docker-compose.yaml` and repository mirror to the new digest, and started with `scripts/stack up reader reader`. Container is healthy; `GET /api/health` returns `status=ok`, `database=up`, `storage=up`; `GET /api/setup/status` returns `needsSetup:false`, `oidcConfigured:true`.
- Migrations applied on start (6 tracked migrations); `settings.display_name` and `mcp_tokens` exist; all 14 documents are still `ready`. No test artifacts were left in the production library (0 artifacts).
- MCP unauthenticated `POST /mcp` returned 401. An owner-created `OpenCode` read/write key was verified with the MCP client: `tools/list` returned `get_artifact`, `list_artifacts`, `publish_artifact`, `update_artifact`; `list_artifacts` returned an empty list with no error. The key is stored only in the protected OpenCode configuration; no credential was printed.
- OpenCode global config now includes `mcp.servers.reader` at `https://read.l3b.cc.cd/mcp` with header auth and `oauth:false`; `opencode mcp list` shows `reader connected`, a live OpenCode `list_artifacts` call succeeded, the `reader-artifacts` skill was installed under `~/.agents/skills/`, and `python3 infrastructure/agents/check-integrations.py` passes.

### Verification record — 2026-12-22 (knowledge-base MCP and UI)

- Built and pushed `registry.l3b.cc.cd/reader:0.1.0-7e164f9@sha256:b0cba8bdec9271023757f1aae6e5ddd7a7660d1f209cc63b77dd7725af5d666b` from Reader commit `7e164f9`: library knowledge-base MCP tools (`search_documents`, `list_documents`, `get_document`, `read_document`, `put_document`), updated artifact design instructions, refined Agent access MCP endpoint field, redesigned book/artifact detail info layout, and hidden scrollbar chrome with preserved scrolling.
- Cold backup `/BACKUP/reader-7e164f9-20261222T141355Z/` (root-only `700`, data + compose/secrets + image references); copied database passed `PRAGMA integrity_check` with 15 documents and 1 owner. Stopped `reader`, updated live and mirror Compose files with the new digest, and started with `scripts/stack up reader reader`.
- Container healthy; `GET /api/health` returns `status=ok`, `database=up`, `storage=up`; `GET /api/setup/status` returns `needsSetup:false`, `oidcConfigured:true`; 6 migrations; all 15 documents ready; unauthenticated `POST /mcp` returns 401.
- Live OpenCode MCP calls succeeded against production: `search_documents({query:"Latency"})` returned 9 exact matches with snippets and Reader URLs; `list_documents({limit:1})` returned exact total 15; `read_document` on the Jeff Dean latency document returned `totalChars=7794` with a 200-character first chunk and `nextOffset=200`.
- Updated `reader-artifacts` skill and installed new `reader-knowledge-base` skill under `~/.agents/skills/`; `opencode mcp list` reports `reader connected`. Katachi skill (`/home/dev/Katachi`, commit `8ae6d2c` pushed) now requires hidden scrollbar chrome with preserved scrolling across app UI, artifacts, and websites.

### Verification record — 2026-12-22 (full-bleed mobile read mode)

- Built and pushed `registry.l3b.cc.cd/reader:0.1.0-87078de@sha256:cb4f8c785196b899928b8cd619c7e16e7c4c22d8db66be951d70443a8194174f` from Reader commit `87078de`: on compact widths and coarse pointers, read mode opens full-bleed with Reader chrome hidden; tapping reveals chrome for PDF/EPUB/HTML/CBZ, while artifacts use a subtle top-center reveal grip and Hide header button. Also avoids pointer-focus double toggles on touch and preserves keyboard focus reveal.
- Cold backup `/BACKUP/reader-87078de-20261222T144615Z/` verified (`PRAGMA integrity_check`, 15 docs, 1 owner); live and mirror Compose files updated; container healthy, health `status=ok`, database/storage up, 15 documents ready, unauthenticated `/mcp` 401.
- Reader tests: 97/97 unit/integration, 12/12 Chromium and 12/12 WebKit E2E, check/lint/build and AEL clean; full-bleed mobile artifact and reader screenshots inspected. Katachi Reader profile updated to commit `87078de` with the immersive read-mode rule (`04d530b` pushed).

### Verification record — 2026-12-22 (reader theme status-bar blend, no bottom progress line)

- Built and pushed `registry.l3b.cc.cd/reader:0.1.0-1a7ddfc@sha256:ed2aac152f1762b03078b2f1b242c1931ccd1f65a40d41b98ea5554199d34ea2` from Reader commit `1a7ddfc`: removed the persistent bottom reading-progress line; unified to one non-media `theme-color` meta and made read mode update it plus root `color-scheme` to the active Paper/Sepia/Night surface (canvas for PDF/CBZ, page for reflowable/EPUB/artifacts) so iOS/Android status bars and browser chrome blend with the reading background and restore app appearance colour on exit.
- Cold backup `/BACKUP/reader-1a7ddfc-20261222T151457Z/` verified (`PRAGMA integrity_check`, 15 docs, 1 owner); live and mirror Compose updated; container healthy, `/api/health` ok, 15 docs ready, unauthenticated `/mcp` 401. Tests: 97/97 unit/integration, 12/12 Chromium + 12/12 WebKit E2E, check/lint/build/AEL clean; meta theme-color asserts cover Paper/Sepia/Night text, Sepia canvas note, and restore on leaving reader. Physical iPhone/Android system bars remain device-level checks; Katachi platform/PWA guidance updated in commit `d60630d`.

### Verification record — 2026-12-22 (artifact mobile responsiveness gate)

- Built and pushed `registry.l3b.cc.cd/reader:0.1.0-68634fe@sha256:696a90cd37ac0ded8033dc0eb85af627174fc4d3e6281fc93f0a3018ce1a0575` from Reader commit `68634fe`: MCP instructions and `publish_artifact`/`update_artifact` descriptions now require mobile-responsive artifacts; `reader-artifacts` skill adds a mandatory 320px-first responsiveness gate with diagram/table patterns, Playwright width checks, and `templates/responsive-diagram.html` (validated at 320/390/768/1440 in Chromium and WebKit with zero page overflow and visible pannable diagram); `reader-knowledge-base` links the gate; Katachi skill updated with responsive diagram/data-visual rules (commit `7f720e5`).
- Cold backup `/BACKUP/reader-68634fe-20261222T171926Z/` verified (`PRAGMA integrity_check`, 15 docs, 1 owner); live and mirror Compose updated; container healthy, `/api/health` ok, 15 docs ready, unauthenticated `/mcp` 401. Reader check/lint/97 unit+integration tests/AEL clean; global skills updated under `~/.agents/skills/`. Note: the existing Homelab Architecture artifact currently hides its route map SVG below 600px (`display:none`), which the new skill forbids; republish/update it to use the responsive diagram pattern.

## Rollback / retirement

Preserve `/data/apps/reader`, `/srv/compose/reader`, and Cairn bucket `reader` (and its owned objects/policy) unless the owner explicitly retires the service. Restore the pre-change Caddyfile from `/BACKUP/reader-20261219T174137Z/Caddyfile.prechange` in place and reload Caddy if removing the route. Remove the `reader` Pocket ID client and DNS record only as part of an explicit retirement.
