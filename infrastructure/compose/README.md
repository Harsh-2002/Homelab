# Native Compose operations

Portainer was retired on 11 December 2026. The live source of truth is
`/srv/compose/<stack>/docker-compose.yaml`. Stack directories are root-owned
and mode `0700`; each file's top-level `name:` matches its stack directory.
Use `sudo` to access the files and `scripts/stack` from the repository root to
operate them. Where present, `secrets.env` is root-owned, mode `0600`, and the
helper passes it as `--env-file` for interpolation. Keep it out of Git and
shared output. Use `scripts/stack config <stack>` for quiet validation. Treat
application logs as private: services may log sensitive data.

Keep persistent bind data under `/data/apps/<service>`. Preserve existing bind
mount sources and targets, Compose project and service names, and explicit
container names when upgrading. Compose may replace a container, but its
identity and data paths must stay consistent.

Use single-word network names. `l3b` is the shared ingress network; Caddy
(`proxy`) is the only HTTP ingress, and AdGuard Home and Unbound run in `dns`.
Put private backends on stack-specific networks (`immich`, `paperless`,
`karakeep`, `n8n`, `memory`). Create these with `docker network create --internal
<name>` and reference them as external in Compose.

## Upgrade one service

1. Review the release and migration notes. Record the current image reference
   and ensure the old image will be available for rollback. Pre-pull the exact
   target image with `sudo docker pull <target-image>` while the service is
   still running. `scripts/stack pull <stack> <service>` pulls the image
   referenced by the current live file.
2. Verify `/BACKUP` is mounted on the expected filesystem. Save the current
   Compose file and any protected configuration in a root-only directory under
   `/BACKUP/<name>`. Stop the affected service and any other writers to the
   data; take and verify a cold copy of the relevant state, including the
   database if it can migrate. Preserve permissions and ownership.
3. Edit the live Compose file. Run `scripts/stack config <stack>`, then
   `scripts/stack up <stack> <service>`. Named upgrades use `--no-deps --pull
   never` to use the pre-pulled image and leave dependencies alone. In n8n this
   prevents rerunning the one-shot `sandbox-certs` initializer, which must not
   be rerun during an upgrade.
4. Check `scripts/stack ps <stack>` for running and healthy status where a
   health check exists. Confirm the running image with `scripts/stack images`
   and exercise a representative request through the normal access path.
5. If verification fails, stop affected writers, restore the previous Compose
   file and backed-up data and configuration, then bring up the previous
   service with the same targeted command. Repeat the health and request checks.

## 11 December 2026 upgrade notes

- **Pocket ID v3:** The database migration is one-way. Restore the pre-upgrade
  database backup before starting the previous version.
- **Meilisearch:** Set `MEILI_UPGRADE_DB=true` for one start during the version
  bump. Verify the migration, then remove the flag from the live Compose file
  so a future image bump cannot trigger an unattended migration.
- **Registry v3:** Use `forcepathstyle: true` for the RustFS S3 endpoint and
  mount the Registry config at `/etc/distribution/config.yml`.
- **OpenCloud:** Use the production `9.1.x` line; `9.3.x` is the rolling line.
- **Ollama:** The container is on the internal `memory` network. To pull a new
  model, temporarily run `sudo docker network connect l3b ollama`. Disconnect
  with `sudo docker network disconnect l3b ollama` immediately after the pull,
  including on failure.
- **Watchtower:** Runs daily at 04:00 IST. It skips containers labeled
  `com.centurylinklabs.watchtower.enable: "false"`. Digest-pinned images never
  move automatically.

OpenCloud 9.1.2, AdGuard Home 1.0.2, Unbound and the Caddy base image were
upgraded last; see the retirement record in `infrastructure/portainer/README.md`.

Cold copies under `/BACKUP/upgrade-20261211` contain credentials. Never commit
or import them. Delete them after the owner's review period.

## Agent handoff prompt

Give any agent that must deploy or update a service this text:

> Docker stacks are native Compose files at `/srv/compose/<stack>/docker-compose.yaml` (root-only; use `sudo` or
> `scripts/stack`). Portainer is retired. Read `infrastructure/compose/README.md` first. To change a service:
> (1) inspect with `scripts/stack ps <stack>`; (2) pull the new image and pin tag plus digest in the live file;
> for stateful services take a cold backup under `/BACKUP/<name>` first; (3) apply with
> `scripts/stack up <stack> <service>` (never `down`, never `-v`, never prune volumes); (4) verify container health
> and one real request; roll back by restoring the file and data; (5) mirror the change into
> `infrastructure/l3b/<stack>.compose.yaml` and the runbook, commit and push. Credentials live only in
> `/srv/compose/<stack>/secrets.env` (0600) and never in Git or chat. New private networks are single-word and
> `--internal`. Do not deploy Music or Radio unless told: for those, change the `MUSIC_IMAGE`/`RADIO_IMAGE` digest in
> that stack's `secrets.env`, then `scripts/stack up <stack>`. Every container has a fixed `container_name`; do not
> leave unnamed or orphaned containers, dangling images or unused volumes behind.

