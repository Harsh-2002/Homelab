# Shared Chrome browser

Open <https://browser.l3b.cc.cd/> from the home LAN and authenticate through
Tinyauth/Pocket ID. The viewer opens one Chrome session with Openbox; it is
the same session that OpenCode can drive with Playwright CLI.

Tinyauth denies apps by default. In the native `identity` stack, register
`TINYAUTH_APPS_BROWSER_CONFIG_DOMAIN` for `browser.l3b.cc.cd` and set
`TINYAUTH_APPS_BROWSER_OAUTH_WHITELIST` and `TINYAUTH_APPS_BROWSER_OAUTH_GROUPS`
from the protected owner-only desktop policy. The retired `os` app is no
longer registered. A successful Pocket ID sign-in alone does not grant
access to the viewer.

For sign-in or consent, OpenCode runs `scripts/shared-browser pause` and
stops viewing the browser. Complete the prompt in the viewer, then say
“continue” in OpenCode. The operator runs `resume` and `attach` to reconnect
to the existing tabs. The pause flag blocks commands through the helper;
it does not isolate the profile from a host administrator.

The `browser` Compose stack uses the pinned custom image and maps only the
Intel render node. Caddy proxies the viewer after source and authentication
checks. Chrome debugging stays on container loopback; the stack has no host
port mappings. The fresh profile under `/data/apps/browser/profile` contains
private browsing data. Keep it out of Git, memory imports and shared backups.

Before deploying, download the
[pinned upstream Playwright seccomp profile](https://raw.githubusercontent.com/microsoft/playwright/ae935a43d9e376e4759548f6b3c6905c7b282333/utils/docker/seccomp_profile.json)
for Chromium's namespace sandbox. Verify SHA-256
`cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849` and
install it as `/srv/compose/browser/seccomp.json`.

Validate with `scripts/stack ps browser` and `scripts/shared-browser attach`.
Check Chrome rendering and Selkies' active encoder separately. Use the
ordinary Compose runbook to upgrade the image. Build from the repository
root with `docker build --network host -t <image> infrastructure/browser`;
this host has no default Docker bridge for build steps. Publish and pin
the registry digest before replacing the running service.

Verified at launch on 26 December 2026: the unauthenticated viewer and
WebSocket redirect to the login service; a local viewer received 1280×720
video at the configured 30 fps and sent dummy sign-in input while Playwright
was detached. Playwright reattached to the same tab and read the dummy
value. Chrome reported Intel UHD 630 hardware compositing and Selkies
reported H.264 VA-API encoding. Keep the base image's full Intel media
driver and constant-quality (`crf`) mode: the alternate driver with
constant bitrate fell back to x264. The owner's passkey sign-in and
off-LAN access have not been exercised.
