# Rex pilot

On 2026-12-04, installed Superlogical Rex 1.0.1 stable for `dev` using
the official installer with `--user`, after a Debian 13 microsandbox smoke
test. The installer verifies the release archive against the vendor's SHA-256.
It installs `~/.local/bin/rex` and `rex-open`, and enables the personal
`rex.socket` user unit. The service activates on demand and user lingering
is enabled. Rex uses a Unix socket; remote clients use existing SSH. Tailscale
is disabled and no new TCP port is published.

```sh
rex version
rex server status
rex ls --json
systemctl --user status rex.socket rex.service
```

On the Mac, use **Add Remote Host** with `ssh://dev@<existing-SSH-host>`.
From a client with the Rex CLI, verify with `rex -S ssh://dev@<existing-SSH-host> ls`.
Local create/input/capture and SSH transport over the trusted loopback host
were verified. A Mac or iPhone client was not tested.

Rex is a pilot alongside [Herdr](HERDR.md). Its server preserves running
sessions over client disconnects; restarting the server restores layout and
relaunches supported programs, rather than preserving live processes.
Rex 1.0.1 has no terminal attach command or tmux CLI compatibility. Its skill
status identifies OpenCode but reports the hook unsupported and does not list
Hermes. No agent hooks or skills were installed.

Upstream: [Linux installation](https://www.superlogical.com/rex/docs/linux/installation),
[CLI reference](https://www.superlogical.com/rex/docs/reference/cli),
[session restore](https://www.superlogical.com/rex/docs/features/session-restore).
