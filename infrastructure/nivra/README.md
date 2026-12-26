# Nivra

## Current operations

Nivra uses native Compose at `/srv/compose/nivra/docker-compose.yaml`. Use the
[native Compose runbook](../compose/README.md) and `scripts/stack`; the
Portainer commands in the October record are historical.

The owner selected `ghcr.io/harsh-2002/nivra:latest` for the live service.
Watchtower can update that tag. Before publishing a replacement that must go
through a controlled rollout, temporarily pin the running digest in the
Nivra stack and verify that the same revision is still serving. After the
release succeeds, pull and verify the published digest, take a fresh
stopped-writer snapshot, switch the image, and confirm that the running
revision matches the release. Keep the owner-selected `latest` reference
after acceptance. On failure, restore the previous Compose file and its
matching cold data together before starting the previous image.

OpenCode is the only active agent. Its `nivra` MCP connection targets
`https://notes.l3b.cc.cd/mcp`; the older agent clients in the October record
are retired. Keep the existing scoped connection until the owner authorizes
any credential or OAuth change.

## Reminder enrollment reissue, 2026-12-26 UTC

[Nivra v2026.12.26](https://github.com/Harsh-2002/Nivra/releases/tag/v2026.12.26)
was updated in place. The native stack runs `c231705` from `latest`, verified as
`sha256:a88828254b3a33775638215b18eaac0948f58eebba5a990892751af950b263b0`.
[Exact-main CI](https://github.com/Harsh-2002/Nivra/actions/runs/51987480152)
and [native AMD64/ARM64 release checks](https://github.com/Harsh-2002/Nivra/actions/runs/51989140716)
passed. The extension ZIP matched its published checksum.

The immediate pre-deploy archive and matching Compose file are in
`/BACKUP/nivra-release-7sEdZjn5/predeploy-jO14opqP`. They were verified before the
switch and pair with the prior `a14c723` image digest recorded below. HTTPS
health and anonymous denial on Books, Pages, MCP and notification subscriptions
passed. Push enrollment was regression-tested; device delivery and owner web
sign-in were not exercised after the rollout.

## Earlier production reissue, 2026-12-26

The previous `v2026.12.26` reissue ran `a14c723` from `latest`, then verified as
`sha256:8f40f7725377749cbbb9d41fb047f2348d1b7e54f41e003020fe0026ad2f67a9`.
[Exact-main CI](https://github.com/Harsh-2002/Nivra/actions/runs/51969695446)
and the [native release checks](https://github.com/Harsh-2002/Nivra/actions/runs/51971315323)
passed. The downloaded extension ZIP matches the published checksum.

The stopped-writer archives and Compose files are retained under
`/BACKUP/nivra-release-sF2SYgXy`. The immediate pre-deploy archive is in
`predeploy-CUQnfbsT`; restore it with the matching Compose file and previous
`sha256:682e5ec463d2aa2c94e24f0e29ce9bf820ddfa60df05a22697df19749117723e`
image for a rollback. Both snapshots passed verification. HTTPS health and
anonymous denial on Notes, Books, Pages and MCP passed. The existing OpenCode
connection listed Books and Pages after the rollout. Owner web sign-in was
not exercised during this reissue.

## Earlier production build, 2026-12-26

The first build published as `v2026.12.26` ran on the native `nivra` stack at
revision `a1b2096`. At that rollout, `latest` was verified as
`sha256:682e5ec463d2aa2c94e24f0e29ce9bf820ddfa60df05a22697df19749117723e`.
[Exact-commit CI](https://github.com/Harsh-2002/Nivra/actions/runs/51945297215)
and [release verification](https://github.com/Harsh-2002/Nivra/actions/runs/51945943522)
passed, including native AMD64 and ARM64 containers. The public extension ZIP
matches its published checksum.

An encrypted application backup and a fresh stopped-writer archive were
verified before the swap. The archives and previous
`sha256:ce7ab96d557c158f421c020d7b8d32366b674a91035d3e1dd9ffe8a9e39b781e`
image were retained for rollback. HTTPS health, anonymous denial on Books,
Pages, and MCP, and authenticated Books and Pages listing through OpenCode
passed. The saved owner credential returned HTTP 401 through the same sign-in
endpoint used by the web app; native owner login remains unverified.

## Reader migration rehearsal, 2026-12-26

A consistent Reader catalog snapshot and its S3 originals passed checksum
verification. An isolated Nivra and RustFS VM imported the Books and private
Pages, preserved the saved reading positions and imported tags, and rendered
a migrated PDF page. The rehearsal verified separate S3 prefixes
in one bucket, anonymous denial, backup verification, and an idempotent import
against the locally restored installation. The staged data and VM were removed.

Reader remains the live source. Its production bucket, originals, and URLs
were left in place. Cutover requires an owner-approved destination, a final
copy, a decision on links and pending offline changes, and rollback coverage.
Reader serves books and artifacts at `/read/<Reader ID>`. Match the saved
`readerMetadata.sourceId` to the destination's authenticated `/books?book=<ID>`
or `/pages?page=<ID>` URL before changing any old link. Keep the mapping
private and leave Reader links working until that verification is complete.

## Public access, 2026-10-19

Owner explicitly authorized public exposure of `https://notes.l3b.cc.cd`.
Only this hostname's Caddy `private` source gate was removed. Native Nivra
authentication remains required for notes, system data and MCP initialization.
One existing owner account was confirmed; no account/password/reset or
application/data changes were made. The historical native-password validation
limitation below remains; public exposure does not establish successful owner login.

Cloudflare has an explicit DNS-only A record `notes -> 150.129.31.154`.
Internal DNS still resolves notes to Caddy `10.1.1.3`; raw application port3020
remains bound only to CTR `10.1.1.4`. Existing wildcard TLS is reused. No router
forwarding or Docker/Portainer changes were needed; Caddy was gracefully reloaded.

Verified public-recursive DNS answer, valid TLS and HTTP200 through the WAN IP,
health200, unauthenticated notes/system401 and MCP initialization401. Container
remains healthy. WAN-IP testing originated inside the home network, not an
independent outside probe. Slate SSH required Tailscale reauthentication, and
direct public SSH timed out; no access policy was bypassed. An independent
off-network/mobile-data check remains desirable.

## Agent MCP, verified 2026-10-18

The owner-provided access key now authenticates successfully at
`https://notes.l3b.cc.cd/mcp`. Global Codex, Claude Code and Hermes configurations
on dev contain the server named `nivra`; all three passed initialization and
discovery of97tools. Codex/Claude native config commands recognize the entry;
Hermes native MCP test connected and its gateway was gracefully reloaded.
New Codex/Claude sessions load the added server. Credentials are held only in
mode0600 local config files, with protected backups under
`~/.local/state/nivra-mcp-backups`. They are not stored in this repository or
memory. `configure-agent-mcp.py` takes a fresh owner key on stdin, preserves other
settings, refuses an existing entry and tests initialization/discovery. The
older failed-MCP-credential statements below are superseded; native UI password
login remains separately unverified.

Nivra **v2026.10.16**, commit `8a761e26728f6a5ccb6bd97cce29acd96beb05e2`, was deployed through the former Portainer stack **157**. At the owner's explicit request, the Compose image was **`ghcr.io/harsh-2002/nivra:latest`**, without a digest pin. The image observed during this upgrade matched the published release. CI run38905049889 succeeded for that exact release commit.

## October18 IST upgrade acceptance

- Pre-pulled the replacement while the old container served requests, then upgraded through the Portainer API, not an unmanaged Docker replacement.
- Stopped the application writer for a consistent full-directory backup at **`/data/nivra-upgrade-backups/20261017T230737Z/data.tar.gz`**. Root-only directory0700/archive0600; saved previous Portainer stack/environment alongside it. SQLite integrity and every archive member were checked before deployment.
- New image uses the same `/data/apps/nivra` bind mount, port3020, encryption setting and proxy. No VM restart, data reset or unrelated service changes.
- Container healthy; HTTPS `/health`200; unauthenticated notes and MCP denied. Browser login surface loads. Both extension migrations0054/0055 are present.
- All11 checked existing tables, including owner, note, attachments, tasks, bookmarks, artifacts, forms and API-key/OAuth-client data, have identical row counts and content hashes after migration. Encryption key/mode, auth secret and installation metadata are byte-identical to the backup. No private contents or credential values were printed.
- **Native owner login could not be verified:** the existing HomeLab→Nivra login returned401 before the upgrade. No password reset, MFA bypass or account change was attempted. `validate.py` reproduces the read-only owner-login check using the protected vault credential. Authenticated UI/MCP operations need the correct existing credential; do not claim these were tested.
- Prior image retained for rollback. If migrations make a downgrade incompatible, stop Nivra and restore the consistent pre-upgrade data plus previous stack together; do not blindly run an older binary against migrated data. Backup restore itself was not drilled.
- `latest` is mutable. Record runtime version/commit on each update; a tag in Compose does not automatically pull new releases by itself. Run the controlled Portainer update after backup. No automatic updater was added.

## Runtime and persistence

This is one container with Nivra's supported SQLite storage; it has no external database or cache. Native Compose binds the origin on the private network. Caddy serves the HTTPS hostname. The Docker health check calls `/health`.

All durable application state is bind-mounted from `/data/apps/nivra` to `/data`. The host directory must be owned by UID/GID 1000, matching the unprivileged image user. Keep this directory for upgrades and container recreation. Nivra config, SQLite, uploads, local keys, and recovery metadata live there.

## Encryption and authentication

The owner requested no encryption at rest. The stack sets `NIVRA_ENCRYPTION_ENABLED=false` before the first startup; Nivra persists that choice for the installation. Notes, SQLite and uploaded files are therefore plaintext on CTR's disk. Authentication secrets and exported application backups remain encrypted by Nivra. No external encryption key is mounted. Do not change this setting after the installation has initialized.

Nivra has one owner and native password/passkey authentication; public sign-up is disabled. It does not use the Anchor Pocket ID client or Tinyauth. The owner authorized public access on 2026-10-19 after the existing owner account and unauthenticated API denial were confirmed. Keep the application origin on the LAN and preserve internal DNS answer `10.1.1.3`. Public exposure does not disable Nivra login or expose note contents anonymously.

Anchor was retired on 2026-10-18 at the owner's request. Nivra is the remaining notes service; do not recreate Anchor from historical configuration.

## Operations

Inspect the deployed stack on the Docker host:

```sh
scripts/stack ps nivra
curl -fsS https://notes.l3b.cc.cd/health
```

Before an upgrade or recovery, use Nivra's application backup and retain a consistent copy of `/data/apps/nivra`. Because at-rest encryption is disabled, filesystem-level copies contain plaintext notes and uploads; protect backups accordingly. Do not copy the live SQLite directory while the application is writing to it.

Keep the data directory and verify the running release/commit, health, private route authorization, owner login, content persistence and MCP connectivity after each upgrade. The old `infrastructure/nivra/upgrade.py` Portainer workflow is historical.

Sources: [v2026.10.16 release](https://github.com/Harsh-2002/Nivra/releases/tag/v2026.10.16), [verified CI](https://github.com/Harsh-2002/Nivra/actions/runs/38905049889), [tagged README](https://github.com/Harsh-2002/Nivra/blob/v2026.10.16/README.md), [tagged architecture and recovery](https://github.com/Harsh-2002/Nivra/blob/v2026.10.16/docs/architecture.md).
