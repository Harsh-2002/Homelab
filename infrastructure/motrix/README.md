# Motrix Server

Motrix runs as Portainer stack `motrix` (ID 152, endpoint `ctr`) on `ctr` (`10.1.1.4`), with its Compose source in this repository. The official `motrixapp/motrix-server:2.0.0-beta.40` image has a private HTTPS UI at `https://downloads.l3b.cc.cd`; Caddy routes its Web UI/API to `10.1.1.4:8080` and `/mdxp` to `10.1.1.4:16801`. Both origin ports remain bound to the VM's LAN address, not every interface. Motrix advertises the HTTPS URL for pairing and no longer enables the direct-HTTP operator exception. There is no public Cloudflare DNS record for this hostname; outside the LAN, use Tailscale. The official Docker Hub repository has no `latest` or stable tag as of 2026-09-23, so this deliberately pins its current published beta instead of using a nonexistent tag.

`/data/apps/motrix/motrix-data` holds Motrix state and the generated operator token. It is on `ctr`'s local ext4 `/data` disk and owned by UID/GID 1000 (`ctr`). The external encrypted SMB share's `/mnt/AV/downloads` and `/mnt/AV/media` are bind-mounted as `/downloads` and `/media`. Both have 1000:1000 ownership. There is no separate `/mnt/media/downloads` on this VM. Do not recursively change permissions on the whole SMB share to deploy this stack.

Motrix defaults to `/downloads`, which Jellyfin does **not** index. In the Add Task folder picker, select `/media/movies` or `/media/shows` to save directly into a Jellyfin library, or enter the absolute path via Go to folder. The `/media` root is allowed and also contains `source`. Direct library downloads may appear in Jellyfin before transfer completion; use `/downloads` first and move completed files if you want to avoid that. The official server folder picker shows allowed roots in its Location sidebar; it does not browse the device running the browser.

The compose project is non-root, has a read-only root filesystem, a 64 MiB `/tmp` tmpfs, `no-new-privileges`, no privileged mode, and no Docker socket. The raw aria2 RPC listener remains on container loopback; only the Web and MDXP ports are published. The image supplies its own health check. Docker starts after `/data` and the `/mnt/AV` automount on this VM. Caddy applies its private-source policy but no Tinyauth gate because Motrix already requires an operator token and MDXP clients do not use browser login.

To recover from Git, restore this directory's Compose as a Portainer standalone stack named `motrix` on endpoint `ctr`; set stack variables `PUID=1000` and `PGID=1000` after verifying the UID/GID against `/mnt/AV/downloads`. Restore the persistent `/data/apps/motrix/motrix-data` directory, confirm `findmnt -t cifs /mnt/AV` and `stat /mnt/AV/downloads`, then deploy through Portainer. The state bind mount is absolute so Portainer stack revisions do not create a fresh empty data directory. The generated operator token is at `/data/apps/motrix/motrix-data/operator-token`; do not put it in Git or chat. Open the Web UI and paste the token into the unlock screen. The existing `Motrix` API Credential item in the HomeLab 1Password vault stores the current token; update that item if the server generates a replacement, rather than creating a duplicate.

Verify with `docker compose ps`, `docker logs motrix-server --tail 100`, `curl --resolve downloads.l3b.cc.cd:443:10.1.1.3 https://downloads.l3b.cc.cd/healthz`, and a small authorized test download. Deployment validation confirmed Docker health, an HTTPS 200 Web UI, actual create/delete operations inside `/media/movies` and `/media/shows`, and matching 401 responses to an unauthenticated MDXP POST through Caddy and directly. Startup logged both allowed roots (`/downloads`, `/media`); no transfer job was submitted. A healthy container alone does not prove a completed transfer.

## UI authentication and 401 JSON

`motrix.l3b.cc.cd` is protected by Tinyauth. The Caddy route must redirect a 401 from `forward_auth` to the Tinyauth login page. Without the redirect, a logged-out browser receives:

```json
{"message":"Unauthorized","status":401}
```

instead of the login page, even though Motrix itself is healthy. The live route in `/data/apps/caddy/Caddyfile` must use this shape:

```caddyfile
@motrix host motrix.l3b.cc.cd
handle @motrix {
    route {
        forward_auth tinyauth:3000 {
            uri /api/auth/caddy
            copy_headers Remote-User Remote-Email Remote-Groups
            @login status 401
            handle_response @login {
                redir {rp.header.X-Tinyauth-Location} 302
            }
        }
        reverse_proxy motrix:8080
    }
}
```

The immediate login URL is:

```text
https://login.l3b.cc.cd/login?login_for=app&redirect_uri=https%3A%2F%2Fmotrix.l3b.cc.cd%2F
```

Validate and reload after a change:

```sh
docker exec caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
docker exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

Verified 2026-11-13: `https://motrix.l3b.cc.cd/` returns `302` to the login URL; following it returns the login page `200`; Caddy and Motrix are healthy.

## Operations

## Live-update "access address mismatch", 17-18 November 2026

Opening Motrix at `https://motrix.l3b.cc.cd` showed "The server access address does
not match. Real-time updates are unavailable." Motrix's log reported
`origin-mismatch`: it accepts its event WebSocket only from `MOTRIX_PUBLIC_URL`
(`https://downloads.l3b.cc.cd`), but the browser presented `https://motrix.l3b.cc.cd`.

**First fix (17 Nov) was too broad and broke the Downloads page.** It rewrote the
`Origin` header on every request. Motrix also rejects any non-GET request whose
`Origin` host differs from `Host` (`403 cross-origin forbidden`), so every POST from the
Downloads page failed ("server unreachable", "could not run engine diagnostics")
while the read-only Dashboard still worked.

**Current fix (18 Nov):** rewrite the Origin for WebSocket upgrades only; everything
else keeps its real Origin:

```
@motrixws header Upgrade websocket
reverse_proxy @motrixws motrix:8080 {
    header_up Origin "^https://motrix\.l3b\.cc\.cd$" https://downloads.l3b.cc.cd
}
reverse_proxy motrix:8080
```

Applied with a graceful reload; the container was not restarted. Backups:
(The Caddyfile backups were deleted on 2026-11-18; the fix is small, so revert by hand if needed.)
Verified: config validates and reloads; with the operator token the server returns 200
for `/rpc/auth/status` and `/api/diagnostics` (engine ready, aria2 1.37.0). **Not
verified in a browser**: the Tinyauth sign-in uses a Pocket ID passkey, which cannot be
automated, and the paired Browse extension was disconnected. Alternative if the
WebSocket still fails: set `MOTRIX_PUBLIC_URL` to `https://motrix.l3b.cc.cd` and
redeploy the stack, which restarts aria2 and interrupts active downloads. The tracked
`infrastructure/l3b/Caddyfile` copy lags the live file and lacks this block.
# Native Compose migration pilot

The `motrix` project is the first native Compose handover pilot. Its reviewed
definition is `infrastructure/l3b/motrix.compose.yaml`; the deployed copy at
`/srv/compose/motrix/docker-compose.yaml` adds `name: motrix` to preserve the
existing project identity. The saved Portainer definition matched the tracked
definition, and the definition does not require Compose variable interpolation.
`docker compose config --quiet` passed, and native Compose recognized the
existing container. `up -d --no-recreate --no-build --pull never motrix`
preserved its container ID and start time; Motrix remained healthy. Do not
redeploy this pilot from Portainer while operating it through native Compose.

The running image is `2.5.2`, pinned to the verified stable digest. The native
Compose cutover stopped Motrix, verified a cold state archive, and recreated
only Motrix. The expected image is running and healthy. HTTPS returned 401
without credentials; an authenticated download was not tested. The rollback
definition and state archive are in `/BACKUP/motrix-before-252/`.

The next no-restart batch validated native Compose files under `/srv/compose`
for `browser`, `desktop`, `homeassistant`, `jellyfin`, `nivra`, `orva`,
`qbittorrent`, and `theking`. Their normalized definitions matched the saved
Portainer definitions, with existing bind sources and image references checked.
All eight retained their container IDs and start times and remained healthy.
Operate these projects from the native files; the Portainer records are retained
for rollback. This batch did not upgrade images or change networking.

New private backend networks use an explicit single-word Docker network name,
such as `immich` or `paperless`. Keep `l3b` for ingress and verified cross-stack
dependencies. Caddy and the AdGuard/Unbound stack are the final handovers.
