# Orva serverless VM

The current lab service is the native Compose stack `orva` at
`/srv/compose/orva/docker-compose.yaml`, mirrored at
[`infrastructure/l3b/orva.compose.yaml`](../l3b/orva.compose.yaml). The VM
configuration below is historical.

## 2026-12-18 upgrade to v2026.12.18

Native Compose upgraded the digest-pinned `v2026.12.16` (`b9a100b4`) service
to `v2026.12.18` (`548352b2`, image
`ghcr.io/harsh-2002/orva@sha256:a49842b79205043f4c3a6f1e8d09e055a4e8902273507edf2771e7aaa27ae74d`).
The service command and mount layout are unchanged, and no retired `ORVA_*`
environment entries were reintroduced.

GitHub release `v2026.12.18` published 18 verified assets after green
`Orva Verification` on `548352b2`; the dispatched released-artifact CI suite
passed before the previous `v2026.12.16` release and tag were pruned. Only
`v2026.12.18` remains.

Verified after restart: container healthy; health reports `v2026.12.18` /
`548352b2`; private HTTPS dashboard/API via Caddy return 200; SQLite
`PRAGMA integrity_check` is `ok`. Preserved counts match the baseline exactly:
users 1, sessions 3, API keys 2, functions 3 (`form-backend`, `image-resizer`,
`quick-share`), succeeded deployments 42, executions 6,655, cron schedules 2
and KV rows 329. Additive OIDC tables were created (`oidc_provider_config` 1
default row, `oidc_identities` 0, `oidc_auth_requests` 0). All three functions
return HTTP 200 on invocation and source reads still return authored source
(28,674 / 7,274 / 21,888 bytes).

MCP verification: `tools/list` returns 83 tools in 83,163 bytes with private
60-second caching and 5 output schemas (cron controls); `server/discover`
advertises `2026-07-28` and `system_health` tool call returns HTTP 200. OIDC
readiness was verified read-only: `/api/v1/auth/status` reports
`oidc_enabled: false`; admin settings report default revision 0 with callback
`https://orva.l3b.cc.cd/api/v1/auth/oidc/callback`; discovery test against
`https://auth.l3b.cc.cd` returned the Pocket ID endpoints. The provider remains
disabled/unconfigured pending real client setup. No WARN/ERROR logs appeared
after restart.

The verified cold rollback backup is
`/BACKUP/orva-pre-v2026.12.18-20261218T121804Z` (root-only, `0700`). It
contains the prior Compose file, `old-image.txt`, complete `data.tar` and
`witness.tar` archives (859 MB / 10 KB) and `SHA256SUMS`; all checksums passed
and the stopped database passed `PRAGMA integrity_check`. For rollback, stop
Orva, verify checksums, preserve upgraded data and witness separately, restore
the cold archive to `/data/apps/orva` and `/data/apps/orva-witness`, restore the
saved Compose definition, and bring up the previous image digest with
`scripts/stack up orva orva`. A cold rollback discards writes made after the
backup; never point the old image at upgraded data.

## 2026-12-16 upgrade to v2026.12.16

Native Compose upgraded the digest-pinned `v2026.12.01` (`0b4db338`) service
to `v2026.12.16` (`b9a100b4`, image
`ghcr.io/harsh-2002/orva@sha256:5650a4da4befdf5e62b2bc7012d8646c607d39efc620b897a53ec834184d74fb`).
The service command now carries `serve --trusted-proxy --write-timeout=90s`.
The retired `ORVA_WRITE_TIMEOUT_SEC`, `ORVA_SESSION_DAYS`, `ORVA_TRUSTED_PROXY`
and `ORVA_IMAGE` environment entries were removed; mounts, network `l3b`,
labels and the health check are unchanged.

The `v2026.12.16` GitHub release published 18 verified assets; its
released-artifact CI suite passed before the previous `v2026.12.01`
release and tag were pruned, leaving one current release and tag.

Verified after restart: container healthy; system health reports
`v2026.12.16` / `b9a100b4`; private HTTPS dashboard and API through Caddy;
SQLite `PRAGMA integrity_check` is `ok` (three functions, 42 succeeded
deployments); all three functions invoke over HTTP with status 200. The
previously failing legacy source endpoint now returns HTTP 200 with authored
source for `quick-share` (28,674 bytes), `form-backend` (7,274 bytes) and
`image-resizer` (21,888 bytes), instead of HTTP 503.

MCP `server/discover` advertises `2026-07-28`, `tools/list` returns 83 tools
with `cacheScope: "private"` and `ttlMs: 60000`, and `tools/call` on
`system_health` succeeds. The admin `tools/list` body fell from 111,493 bytes
to 83,163 bytes through shorter instructions/descriptions and omission of
inferred operator output schemas (cron controls retain theirs).

The verified cold rollback backup is
`/BACKUP/orva-pre-v2026.12.16-20261216T181739Z` (root-only, `0700`). It
contains the prior Compose file, `old-image.txt`, complete `data.tar` and
`witness.tar` archives, and `SHA256SUMS`; every checksum passed. For rollback,
stop Orva, verify the checksums, preserve the upgraded data and witness
separately, restore the cold data to `/data/apps/orva` and
`/data/apps/orva-witness`, restore the saved Compose file, and bring up the
previous digest with `scripts/stack up orva orva`. A cold rollback discards
writes made after the backup; never point the old image at upgraded data.

## 2026-12-01 managed IAM cutover

Stack 175 runs managed-only `v2026.12.01` (`0b4db338`). Offline enrollment
rebuilt and installed all three functions. The original operator key
authenticated on the new server, the managed SQLite database passed
`PRAGMA integrity_check`, and all three functions returned their initial
read responses.

Live validation passed authenticated metrics and MCP discovery (83 tools),
Image Resizer's outbound PNG fetch, and a synthetic form submission and
duplicate rejection. The synthetic record and both duplicate indexes were
removed, and the counter was decremented atomically to preserve other
submissions.

Quick Share retains egress and has scoped execution KV permissions for
`share:` and `cleanup:`. Its old cleanup schedule is quarantined for
history; the same five-minute payload was reissued under operator authority.
The live check uploaded a synthetic file to Cairn, downloaded identical
bytes through Quick Share, and verified that the scheduled cleanup
succeeded and removed the expired test manifest.
The form retains `network_mode: none` and its private KV permissions.

The cold archive and saved stack definitions are in
`/var/backups/orva-pre-managed-20261201T022507Z`; all three files passed
checksum verification, and the archive compared cleanly to the stopped
legacy tree. The original directory is preserved separately at
`/data/apps/orva-legacy-20261201T022507Z`.

The lab's `/data/apps` parent inherits setgid. For offline enrollment, use
a private `0700` witness directory without setgid and normalize the copied
SQLite files, keys and top-level `functions` directory to the new
root-owned container. Leave the original and the cold archive untouched.
Persist `/data/apps/orva-witness` separately from the managed data
directory; routine container replacement needs both.

Rollback after a settled cutover requires reconciling writes since the
cold backup. Keep the managed data and its witness together and separate;
never point the legacy image at managed data. After stopping Orva, restore
the verified legacy directory to `/data/apps/orva` and redeploy the saved
digest and stack definition through Portainer. Verify authentication,
each function, and the original cleanup schedule on the restored instance.

## 2026-11-30 upgrade to v2026.11.30

Portainer redeployed the existing stack from `v2026.11.07` to the
digest-pinned `v2026.11.30` image (commit `c22b6f27`). Both runtime
packages report content revision 2. Managed IAM remains opt-in and
was not enabled; all three existing egress functions retained SDK access.

Verified after restart: private HTTPS and dashboard, authenticated metrics,
SQLite integrity, cgroup v2, the existing cron schedule, a successful
`form-backend` counter read through the private SDK channel, and
`image-resizer` health. Quick Share remained active; upload was not part
of the smoke test.

The verified cold rollback backup is
`/var/backups/orva-pre-v2026.11.30-20261130T174443Z` (root-only).
It contains the prior stack definition, stack environment, complete
data directory archive and `SHA256SUMS`. For rollback, stop Orva, verify
the checksums, preserve the upgraded data directory separately, restore
the cold data to the existing `/data/apps/orva` mount, and redeploy the
saved image and stack through Portainer. A cold rollback discards writes
made after the backup; do not point the old image at upgraded data.

### Pre-cutover Managed IAM migration audit — 2026-12-01

This audit describes `v2026.11.30`; the managed cutover above supersedes
the migration status in this table.

| Function | Required access | Migration status |
| --- | --- | --- |
| `form-backend` | Private SDK KV for counters, duplicate checks and submissions | Enrollment dry run accepted it with `network_mode: none`. Applied that setting live, kept SDK enabled, and verified the counter read. Managed enrollment and write-path validation are still pending. |
| `image-resizer` | Outbound HTTP for `/api/fetch`; `/api/compress` handles uploaded bytes locally | Keep egress for URL-based resizing. Managed enrollment currently rejects it. |
| `quick-share` | Cairn S3 for uploads, downloads and expiry cleanup; private SDK KV for metadata | Keep egress. Managed enrollment currently rejects it, and its enabled cleanup cron would need explicit review. |

Managed enrollment switches the whole instance. Keep the lab in legacy mode
until the two outbound workloads and the cleanup schedule have a verified
migration path.

## Historical VM configuration

Orva is the dedicated VM for running serverless functions. VM 106 runs on `px20` and uses `10.1.1.11/24`, gateway `10.1.1.1`, AdGuard `10.1.1.2`, fallback resolver `1.1.1.1`, and search domain `l3b.cc.cd`. The Debian login is `orva`; SSH key authentication is enabled and no login password is required. The administrative SSH alias is `ssh orva`.

Temporary artifact sharing is implemented by [Quick Share](quick-share/README.md), using the existing Orva URL, private Cairn storage, a one-hour default expiry, and scheduled deletion. Its current safe file limit is 4 MiB under the 6 MiB platform request cap.

| Property | Value |
| --- | --- |
| VM ID and name | `106`, `orva` |
| Preferred node | `px20` |
| Replication target | `px10` |
| Address | `10.1.1.11/24` |
| Public endpoint | `https://orva.l3b.cc.cd` -> `http://10.1.1.11:8443` through Caddy |
| Resources | 2 vCPU, 4 GB maximum RAM, 2 GB balloon minimum, 10 GB local-ZFS disk |
| Guest agent | `qemu-guest-agent`, active through its static systemd unit |
| Boot | `onboot=1`, managed by Proxmox HA |

## MCP clients

The authenticated streamable-HTTP endpoint is `https://orva.l3b.cc.cd/mcp`. On `dev`, Codex uses the `orva` entry in `~/.codex/config.toml`, and Hermes uses `mcp_servers.orva` in `~/.hermes/config.yaml`. Both files are mode `0600` and contain the bearer credential directly; do not copy that credential into this repository, Homepage, Notion, or logs. A fresh Codex session loads the new MCP entry. After changing Hermes MCP configuration, restart `hermes-gateway.service` or reload MCP from an active Hermes conversation. Verify with `codex mcp get orva` (redact headers before sharing) and `hermes mcp test orva`.

## HA and replication

Replication job `106-0` copies local-ZFS storage from `px20` to `px10` every five minutes. HA resource `vm:106` is kept in `started` state with two local restart attempts and one relocation attempt. Strict node-affinity rule `vm106-replica-nodes` permits only `px20` at priority 2 and replica node `px10` at priority 1; HA must never select `px30`, where no replica exists.

```sh
ssh px20 'pvesr status | grep 106-0'
ssh px20 'ha-manager status | grep vm:106'
ssh px20 'ha-manager rules config | grep vm106-replica-nodes'
ssh px20 'qm agent 106 ping'
```

## Proxmox-enforced network isolation

VM 106 remains on `vmbr0` with its normal `/24` address. Security is enforced outside the guest by the Proxmox VM firewall, whose tracked baseline is [`106.fw`](106.fw). The VM cannot remove this policy even if a function compromises the guest.

Inbound policy is `ACCEPT` as requested: SSH and application listeners are reachable from any source that already has a route to the private address. Internet clients still cannot reach an RFC1918 address without an explicit router or tunnel route. Orva is published by an explicit DNS-only Cloudflare A record and Caddy reverse proxy; the router forwards HTTPS only to Caddy, not directly to VM 106.

Outbound policy allows public Internet destinations but blocks new VM-originated connections to LAN and all RFC1918 address space, Tailscale/CGNAT `100.64.0.0/10`, IPv4 link-local, and IPv6 ULA/link-local. Internal outbound exceptions are TCP and UDP DNS to AdGuard `10.1.1.2:53` and TCP HTTPS to Caddy `10.1.1.3:443`. Stateful replies to inbound SSH or application connections remain allowed.

On 2026-10-06, the owner approved the narrow Caddy exception for `quick-share`, which uses `https://cairn-s3.l3b.cc.cd`, bucket `artifact`, and path-style S3 URLs. Internal DNS resolves this endpoint to Caddy; no public resolver or NAT-loopback dependency was added. Before the exception, both HTTPS and direct Cairn connections timed out. Afterward, a guest-agent HTTPS health request returned 200 from `10.1.1.3`, while direct `10.1.1.8:7373` remained blocked. This is a network-path test, not an upload/retrieval test. The exception permits other virtual hosts on the same Caddy listener too; it is not hostname-level isolation. S3 credentials/policies still enforce object access. The latest five quick-share executions reported 200, but that alone does not prove S3 upload success.

Direct `ssh orva` currently rejects a changed host key. Do not disable host-key verification; guest-agent diagnostics were used instead. The dev CLI stored login returned 401; existing MCP credentials were reused only in a subprocess environment for read-only inspection, without printing or persisting them.

`ipfilter` is deliberately disabled because QEMU guests require an explicitly populated `ipfilter-net0` set; enabling it without that set blocked all egress during validation. MAC filtering remains enabled. The datacenter firewall is enabled with `ACCEPT` host policies so the cluster hosts and unrelated guests retain their previous reachability. VM 106 supplies the restrictive guest-specific rules.

```sh
ssh orva 'getent hosts debian.org'
ssh orva 'curl -fsS https://www.debian.org/ >/dev/null'
ssh orva 'timeout 3 bash -c "</dev/tcp/10.1.1.8/9000"'   # must fail
ssh px20 'pve-firewall status; cat /etc/pve/firewall/106.fw'
```

Do not add a blanket outbound exception for a future function. Allow only the exact internal destination and port it requires, above the matching deny rule, and document why it is necessary.

## 2026-11-03 upgrade to v2026.11.03 (Docker, l3b)

The lab instance now runs as Portainer stack **175** `orva` on the `l3b` Docker
network, not the retired `px20` VM described above. Data stays in
`/data/apps/orva`, mounted at `/var/lib/orva`.

| | Before | After |
| --- | --- | --- |
| Version | `v2026.10.25` | **`v2026.11.03`** |
| Commit | `86d5b95` | **`159aa62`** |
| Image digest | `sha256:9000820d…` | **`sha256:e23501ae…`** |
| Node runtime | 24.22.1 | **26.13.0** |
| Python runtime | 3.14.9 | **3.15.2** |

Docker upgrade, as documented: pin the new digest in both `image:` and
`ORVA_IMAGE`, recreate the container, and the entrypoint replaces the runtime
rootfs under `/var/lib/orva/rootfs`. No `install.sh` or `orva upgrade` was run.

Preserved and verified after the restart: 3 functions (`quick-share`,
`form-backend`, `image-resizer`), 1 user, 1 session, 2 function secrets,
1 cron schedule, 283 KV entries, 92 OAuth tokens, 42 deployments and 10,225
execution records.

Function compatibility: none of the three functions has a compiled dependency —
zero `*.node` files, and all three `package-lock.json` files report
`hasInstallScript=0` / `node-gyp=0`. `quick-share` uses only
`@aws-sdk/client-s3`, which is pure JavaScript. No redeploy was required; all
three still respond `200`, and `form-backend` returns its preserved counter
(`{"ok":true,"count":94}`).

Dashboard: `https://orva.l3b.cc.cd/` returns `302` to `/web/`, which returns
`200`; `/api/v1/system/health` returns `200` with `status=healthy` and
`runtime=ok`.
