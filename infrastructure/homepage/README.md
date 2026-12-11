# Homepage dashboard (l3b)

The native Compose deployment was verified on v2.10.0 on 11 December 2026.

Quick-glance dashboard for the whole host: **https://l3b.cc.cd** (private,
behind Tinyauth at `login.l3b.cc.cd`).

Live config: `/data/apps/homepage/config/` (bind-mounted into the container at
`/app/config`). The copies in `config/` here are the tracked source of truth;
Homepage picks up YAML edits on reload. Restart Homepage after adding icon
files so the frontend registers the new static paths.

## Layout

| Group | What it shows |
| --- | --- |
| **Overview** | Full-width host card with live CPU, RAM, data disk usage and unhealthy-container count; links to Beszel |
| **Control** | AdGuard Home, Pocket ID, Portainer, Beszel |
| **Storage** | OpenCloud, Immich, Paperless-ngx, RustFS (S3 console), Cairn backup target |
| **Media** | Jellyfin, Frigate, qBittorrent, Motrix |
| **Applications** | Karakeep, OpenViking, Nivra, Orva, OpenCode, Home Assistant, n8n, Desktop |
| **Network** | NETGEAR GS110TPv3 switch and LAN router |

The header shows date and time only. Service groups share a four-column
desktop layout and stack on phones, with host metrics and Control first.

All 24 tile icons are served from `/icons/` through the existing
`/app/public/icons` mount, so client devices do not need CDN access.
Brand icons are from [Dashboard Icons](https://github.com/homarr-labs/dashboard-icons).
Frigate uses the upstream SVG with a midtone fill so its mark is visible on
both light and dark cards.
The six `mdi-*.svg` files are from [Pictogrammers Material Design Icons](https://pictogrammers.com/library/mdi/),
version 7.4.47, with a slate fill for light and dark themes. Licenses are
included next to the assets. Nivra and Orva retain their application icons.

## Widgets and health checks

The host card reads `http://10.1.3.1:8099/stats`, the native
`homelab-stats.service` JSON (the same source Home Assistant uses).

`siteMonitor` entries use **internal** container names (`http://immich:2283/...`,
`http://jellyfin:8096/health`, etc.) so the status dot does not depend on
Tinyauth. The switch is monitored through the host forwarder
(`http://10.1.3.1:8088/`). Services that only expose authenticated or S3
endpoints (RustFS, Cairn, registry) have no monitor to avoid false red dots.
The Router tile has no monitor because the ASUS UI returns a non-standard
HTTP/1.0 response that Homepage's monitor cannot parse.

## Editing

1. Change `/data/apps/homepage/config/{services,settings,widgets}.yaml`.
2. Mirror the change into `infrastructure/homepage/config/` and commit. Copy
   new icons to the live `config/icons/` directory and restart Homepage.
3. Reload and check `/api/services`, the rendered cards, and all `/icons/` paths.

Backups of the previous layout: `*.bak-20261109` beside each file.

## Notes

- Service tiles must match the Caddy routes; adding a new service means adding
  the URL in `/data/apps/caddy/Caddyfile`, a Tinyauth app entry if it is a new
  host (default ACL is deny), and a tile here.
- The `Router` tile points at `http://10.1.1.1` (LAN only) and is intentionally
  HTTP.

## Service widgets

- **AdGuard Home** - queries, blocked, latency (credentials in stack env).
- **Beszel** - NAME / STATUS / CPU / MEM for system `l3b` (version 2 API).
  Credentials are the PocketBase superuser from the 1Password item
  **Beszel Monitoring**, injected as `HOMEPAGE_VAR_BESZEL_USERNAME` and
  `HOMEPAGE_VAR_BESZEL_PASSWORD` in the `dashboard` stack (172).
- **Portainer** - RUNNING / STOPPED / TOTAL for endpoint 2, using a Portainer
  API key (`ptr_...`) generated for Homepage and stored as
  `HOMEPAGE_VAR_PORTAINER_KEY` in the same stack.

- **Pocket ID** - USERS / PASSKEYS / APPS from a small custom endpoint,
  `http://10.1.3.1:8099/pocketid`, added to `homelab-stats.service`. It reads
  Pocket ID's SQLite database read-only (no API key or cloud call), so the
  numbers stay correct without touching the identity service.

Tinyauth was removed from Control at the owner's request.
