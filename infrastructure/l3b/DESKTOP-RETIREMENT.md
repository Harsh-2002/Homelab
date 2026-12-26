# Desktop retirement and replacement

The old shared desktop container was retired on 26 December 2026. Its Compose
deployment, active Caddy route, exact Cloudflare DNS record, Homepage tile and
local agent helper were removed. The unmounted former home directory remains
at `/data/apps/desktop/home`. Dated verification records describe the previous
deployment and should not be used to restore it.

The microsandbox pilot booted the former Selkies OCI image, but its guest
had no DRM render node and used software rendering. The owner chose a
browser-only container as the replacement. See
[the shared browser runbook](../browser/README.md); the former desktop URL
and profile were not reused.
