# Personal Browser

Open <https://browser.l3b.cc.cd/> from the home LAN and authenticate through
Tinyauth/Pocket ID. The viewer opens one Brave session with Openbox; it is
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

### OpenCode's Personal Browser skill

The `personal-browser` skill is installed globally in OpenCode from
`infrastructure/agents/skills/personal-browser/SKILL.md`. To install it on
this host, link that directory under `~/.config/opencode/skills/personal-browser`.
It uses `/home/dev/Homelab/scripts/shared-browser`; `check` verifies Selkies,
the loopback DevTools listener, and the Playwright CLI version without
inspecting tabs or changing the handoff.

Brave Work and Personal containers are tabs with separate site storage within
the same browser profile. Work only in the owner-confirmed container tab.
After reattaching, select that tab explicitly; the CLI may default to the
first tab. The skill covers native Brave bookmarks and [Karakeep](https://pin.l3b.cc.cd/)
through the signed-in UI. An isolated test saved a native bookmark and
verified that pause blocked CLI actions, with owner-entered input intact
after the agent reattached and selected the same tab.

The `browser` Compose stack uses the pinned custom image and maps only the
Intel render node. Caddy proxies the viewer after source and authentication
checks. Brave debugging stays on container loopback; the stack has no host
port mappings. The Brave profile under `/data/apps/browser/brave` contains
private browsing data. Keep it out of Git, memory imports and shared backups.
The old Chrome profile and the host-side Playwright handoff markers remain
under `/data/apps/browser/profile`. Brave did not import Chrome site sessions.

## Pause the service or upgrade it

Use `docker stop browser` when finished and `docker start browser` to resume
the same container. This releases the browser's RAM and disconnects the viewer
while stopped. The full Brave user-data directory is bind-mounted on `/data`,
so stop/start and container replacement reuse the profile, including cookies,
site storage, bookmarks and preferences. Sites can still expire sessions or
require a fresh sign-in. To reopen tabs, select **Continue where you left off**
under **On startup**. In isolated testing, a persistent sign-in cookie and
site local storage survived both stop/start and recreation using the same
profile bind and hostname.

Before recreating or upgrading, verify `/data` is on the expected filesystem
and keep the profile path, hostname (`browser`) and container UID (`1000`).
Compose refuses to create a missing profile directory automatically. Follow
the cold-backup procedure in [Native Compose operations](../compose/README.md)
before changing versions; a profile may migrate on a browser upgrade.

## Startup, optional features and downloads

Change the startup page at `brave://settings/getStarted`
under **On startup**. The launcher supplies no URL, so Brave uses your
choice. Home button and new-tab appearance are separate settings.

`policies/personal.json` disables Brave VPN, Wallet, Leo and on-device AI,
Rewards, News, Talk, and Brave's usage reporting and Web Discovery. Standard
Brave Shields remain available. The managed download destination is
`/downloads`, backed by Samba's `MEDIA/downloads` (`/data/apps/smb/downloads`).
Only that subdirectory of the share is mounted.

Before deploying the stack, install `services/brave/run` as
`/srv/compose/browser/brave-run` (root-owned, mode `0755`) and
`policies/personal.json` as `/srv/compose/browser/personal.json` (root-owned,
mode `0644`). Compose mounts them read-only. Confirm the applied settings in
`brave://policy` and download a harmless test file to verify the Samba path.

The 27 December 2026 rollout verified all 12 original policies in the running
browser and a real download into `MEDIA/downloads`. To roll back only those
settings, restore `/BACKUP/browser-before-personal-20261227T002216/docker-compose.yaml`
to `/srv/compose/browser/docker-compose.yaml` and use `scripts/stack up browser browser`.
The previous configuration uses the same Brave profile; a cold backup of
that profile is available in the same protected directory.

### Keep the browser window available

The `personal-browser-recovery` service watches Openbox window changes. If
all normal Brave windows are minimized, it restores and maximizes the most
recent one. It never opens another window. If the last window is closed,
Brave's background mode is disabled so the browser can exit. The launcher
then starts Brave and restores the previous tabs. Cold container starts
still respect the startup preference. A blank desktop click (or tap) and
**Ctrl+Alt+B** also bring an existing window back.

Install `desktop/show-brave` (mode `0644`), `desktop/watch-brave` (mode
`0755`), and `services/openbox/run` as `openbox-run` (mode `0755`) under
`/srv/compose/browser/desktop`. Generate `rc.xml` in the same directory
(mode `0644`) by passing `/etc/xdg/openbox/rc.xml` from the pinned browser
image into `python3 infrastructure/l3b/host/configure-browser-openbox.py`.
This adds the recovery bindings while retaining the image's Openbox defaults.
Mount only the resulting directory at `/opt/personal-browser`; mounting a
subdirectory of a missing user config directory can make the parent
unwritable to Brave on a fresh container.

The isolated acceptance test verified automatic minimize recovery, one
window reopening with both tabs after **Close all**, and no extra windows on
a normal **Relaunch**. The watcher was enabled on the live container without
restarting the current Brave process.
The earlier service definition and launch files are backed up under
`/BACKUP/browser-before-window-watch-20261227T012717`.

## Brave Origin and viewer flicker

Brave Origin is enabled through the Linux free tier in the existing profile.
During the first relaunch, the container reached its old 2 GiB memory limit.
The kernel repeatedly killed Brave's GPU process, Brave exited, and its
supervisor reopened it. Container health alone can miss this loop because
the viewer and supervisor remain running.

The browser now has a 4 GiB RAM cap and up to 2 GiB of swap (6 GiB total).
The limit was raised on the running container without replacing it; the
Compose definition preserves it on future recreations. The same Brave
instance ran for a two-minute verification window with no new OOM kills.
If flicker returns,
check `memory.events` inside the container for new `oom_kill` counts and
`s6-svstat /etc/service/brave` for browser uptime before changing Origin or
the graphics settings.

### Extra windows after clicking Relaunch

Brave launches its own replacement process when you click **Relaunch**. The
old service launcher mistook the original process exiting for a crash and
repeatedly invoked Brave. Each invocation handed a new window to the running
browser instead of starting a separate browser process. The new launcher
waits briefly after a handoff, checks the live process recorded in the
profile's `SingletonLock`, and supervises that process without opening a window.

The old launcher opened eight extra tabs after one controlled relaunch. The
new launcher kept the same tab count through three consecutive relaunches in
an isolated profile, and the supervisor could still stop and start Brave
after the handoff. The live launcher was updated without restarting Brave.
The previous launcher is backed up at
`/BACKUP/browser-before-relaunch-fix-20261227T004218/brave-run`.

Before deploying, download the
[pinned upstream Playwright seccomp profile](https://raw.githubusercontent.com/microsoft/playwright/ae935a43d9e376e4759548f6b3c6905c7b282333/utils/docker/seccomp_profile.json)
for Chromium's namespace sandbox. Verify SHA-256
`cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849` and
install it as `/srv/compose/browser/seccomp.json`.

Validate with `scripts/stack ps browser` and `scripts/shared-browser attach`.
Check Brave rendering and Selkies' active encoder separately. Use the
ordinary Compose runbook to upgrade the image. Build from the repository
root with `docker build --network host -t <image> infrastructure/browser`;
this host has no default Docker bridge for build steps. Publish and pin
the registry digest before replacing the running service.

## Brave cutover and rollback

On 26 December 2026, promoted Brave Stable 1.101.68 from the side-by-side
comparison with Chrome. In staging, Brave blocked all eight synthetic
third-party ad/tracker probes, loaded normal assets, and preserved a site
exception after restart. Same-tab Playwright handoff and Intel UHD 630
hardware compositing passed. Live after the cutover, the viewer and
WebSocket still redirected unauthenticated requests to login, and a viewer
connection activated H.264 VA-API at 30 fps. Keep the base image's full
Intel media driver and constant-quality (`crf`) mode. Site sign-ins and DRM
were not exercised after the switch.

To roll back, restore the root-only Compose file from
`/BACKUP/browser-chrome-before-brave-20261226T235616/docker-compose.yaml`
to `/srv/compose/browser/docker-compose.yaml`, then run
`scripts/stack config browser` and `scripts/stack up browser browser`.
That definition pins the previous Chrome image and mounts the original
Chrome profile. A verified cold copy of that profile is in the same
protected backup. The separate Brave profile can remain in place.
