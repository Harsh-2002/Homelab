# Desktop retirement and replacement

The old shared desktop container was retired on 26 December 2026. Its Compose
deployment, active Caddy route, exact Cloudflare DNS record, Homepage tile and
local agent helper were removed. The unmounted former home directory remains
at `/data/apps/desktop/home`. Dated verification records describe the previous
deployment and should not be used to restore it.

The owner chose the existing microsandbox runtime for the replacement pilot
to avoid installing QEMU and its dependencies on the host. A named sandbox
can retain its disk across stop/start. That persistence is separate from
backup and does not make the pilot a production workstation.

Prototype a private browser viewer and a single shared graphical session
using a synthetic sign-in. The owner takes over for authentication and
explicitly returns control. OpenCode stays on the host and uses Playwright CLI
inside the guest for browser tasks. The guest should have no host credential
mounts or Docker socket. Test the pause control and capture behavior before
using a real account. No replacement VM or ingress route is deployed.
