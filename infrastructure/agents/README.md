# Shared coding-agent tools on dev

> **12 December 2026: Hermes was removed.** Its gateway, data, configuration, commands,
> browser profile and old backup are deleted; OpenCode is the only coding agent and Codex is not
> installed. The Claude CLI login (`~/.claude`) stays because OpenCode's Claude Agent provider
> uses it. Home Assistant credentials used by host scripts now live in the 0600 file
> `~/.config/homelab/homeassistant.env`. Mentions of Hermes below are dated history, not current
> state. `check-integrations.py` now checks OpenCode only.
>
> **12 December 2026: one browser.** Browser Use (Docker container, launcher and skills) and the
> Browse relay/MCP were removed; Playwright CLI is the only browser tool. Dated sections about
> Browser Use or Browse below are history.
>
> **22 December 2026: Browse uninstalled again after a brief pairing trial.** The owner
> chose the existing local Playwright CLI browser. The Browse binary, MCP entry,
> relay and pairing state were removed from the host. After a live configuration
> reload, TCP 19988 had no listener, the integration check passed, and the public
> OpenCode HTTPS endpoint returned HTTP 200.

## OpenViking CLI — 26 December 2026

Dev has the official `ov` CLI on `~/.local/bin`, using the same private
account profile as OpenCode's plugin. Use the plugin-owned MCP for in-chat
memory and the CLI for shell work or diagnostics. See the
[memory runbook](../l3b/MEMORY.md#access-from-opencode-and-the-shell).

## Blood toolchain — 26 December 2026

The dev account has Anomaly's [Blood v0.0.23](https://github.com/anomalyco/blood/releases/tag/v0.0.23)
for experimental development. The official Linux x86-64 archive was verified
against its published SHA-256 and installed under `~/.blood/toolchains/v0.0.23`
with its precompiled standard library. `blood` and `blood-dev` are on the
existing `~/.local/bin` path; native builds use Debian Clang 19.

OpenCode discovers the bundled `blood` skill at `~/.agents/skills/blood`,
linked to the default toolchain's `share/skill` directory so its examples and
references match the compiler. Start with `blood guide` or `blood new`, use
`blood test` while iterating, and run `blood check`, `blood lint`, and
`blood build` before finishing. Verified project creation, checks, tests,
native build, and execution in a disposable Debian VM and on the dev host.
The standalone `blood lsp` answered initialization; OpenCode V2 does not run
language servers, so OpenCode uses the CLI checks.

**Agent preflight:** At the start of each Blood task, including before
scaffolding, run `blood update --check` outside the project. If there is a
new stable release, review its release and upgrade notes, run `blood update`
outside the project, and verify `blood --version` and the bundled skill.
Reload the skill if it was already loaded. Use the current default for new
projects; keep existing project toolchain pins unless upgrading that project
is in scope. Update affected setup docs and CI when the toolchain version
changes. This workflow is also in the dev account's global OpenCode
`AGENTS.md`.

## Home Assistant MCP — 25 December 2026

OpenCode registers the official Home Assistant MCP Server globally as
`homeassistant`, using native OAuth at `https://home.l3b.cc.cd/api/mcp`.
The main endpoint requires a Home Assistant administrator and serves all
registered tool sets: Device control, Home Assistant management, and Frigate.
Its tools can change devices, integrations, and automations. The existing
Assist entity exposure and host script credentials were left in place.

Completed OAuth sign-in in OpenCode's web Extensions settings. Direct discovery
listed 58 tools. Through OpenCode, verified live outdoor motion state and
listed the deployed camera and host alert automations without changing devices.

## Opus 5.6 and Sonnet 5.6 — 22 December 2026

Replaced Opus 5.5 and Sonnet 5.5 with Opus 5.6 and Sonnet 5.6 in the `claude-agent` and `anthropic` providers in `opencode.json`, the model-allowlist plugin, the model-catalog skill, and the orchestrator example and model check script. Haiku 5.5 and Fable 5.2 remain.

`opencode reload` applied the change without a service restart. `opencode models` and the live `/api/model` list show `claude-agent/claude-opus-5-6`, `claude-agent/claude-sonnet-5-6`, `anthropic/claude-opus-5-6`, and `anthropic/claude-sonnet-5-6`, with no Opus or Sonnet 5.5 entries. Live inference was not exercised. The pre-existing `check-models.sh` failure for `opencode-go/glm-5.3` (missing from `opencode models`) remains.

## Reader MCP — 22 December 2026

Reader now serves a stateless Streamable HTTP MCP endpoint at `https://read.l3b.cc.cd/mcp` with scoped bearer keys created from **Reader → Settings → Agent access**. OpenCode's global config has `mcp.servers.reader` with `oauth:false` and the authorization header; the raw key is stored only in the private 0600 OpenCode config and was not printed. The `reader-artifacts` authoring skill is installed at `~/.agents/skills/reader-artifacts/SKILL.md`.

Verification: after the Reader image update, `opencode mcp list` reported `reader connected`; a live OpenCode call to `list_artifacts` returned successfully, and the Reader MCP client verified `tools/list` plus `list_artifacts` with the owner key. `check-integrations.py` now expects `reader` in the enabled MCP set and passes. The OpenCode config reloaded without a service restart.

Later on 22 December, Reader `7e164f9` added knowledge-base MCP tools (`search_documents`, `list_documents`, `get_document`, `read_document`, `put_document`) and the `reader-knowledge-base` skill was installed alongside the updated `reader-artifacts` design guidance. Live OpenCode calls against production `search_documents`, `list_documents`, and `read_document` succeeded (exact totals, snippets, chunk offsets). The Katachi skill (`8ae6d2c`) was also updated to require hidden scrollbar chrome with preserved scrolling across app UI, artifacts, and websites.

Later on 22 December, Reader `68634fe` made mobile responsiveness a hard gate in MCP instructions and `reader-artifacts` (installed globally with `templates/responsive-diagram.html`; template verified at 320/390/768/1440 in Chromium and WebKit). Katachi (`7f720e5`) now requires responsive diagrams/data visuals and forbids hiding core diagrams on mobile.

## Tear testing skill — 11 December 2026

OpenCode discovers the upstream Tear skill at `~/.agents/skills/tear/SKILL.md`;
Hermes links to the same copy from `~/.hermes/skills/tear`. Both clients
discover it. The installed skill is from upstream revision
`0ec1fd441f5b0ab795ccaf195c20804da3d31a1a`.

Use ordinary tests for examples. Consider Tear for invariants across generated
inputs, retries, action ordering, or concurrent requests. Add the test
dependency and replay instructions to the project when adopting a test.

## Monid CLI — 11 December 2026

Monid is installed for `dev` via `@monid-ai/cli`. OpenCode discovers the
shared `~/.agents/skills/monid/SKILL.md`; Hermes links to the same skill.
Both use the CLI's protected credential store. The source key is in HomeLab
→ **Monid API Key** → `credential`. Authentication was verified with
`monid whoami`; no paid endpoint was invoked.

## OpenCode free models for quick subagent tasks — 10 December 2026

Owner chose two free OpenCode (Zen) models for quick, low-stakes subagent tasks:
`opencode/deepseek-v4.1-flash-free` ("DeepSeek V4.1 Flash (Free)", variants low/high/max) and
`opencode/muse-ember-1.1-free` ("Muse Ember 1.1 (Free)", variants minimal to max). Both default to
`low`. Added to the allowlist plugin; display names set in `opencode.json`
(`providers.opencode.models.*.name`) with a consistent "(Free)" suffix. Live requests currently fail
with "Model access is disabled": the Console setting for free endpoints that train on request data
is still off, and was not changed. Free endpoints may train on prompts, so use them only for
non-sensitive work. This supersedes the 2026-11-18 "no free models" rule for these two models only.

## Anthropic API provider in OpenCode — 10 December 2026

OpenCode now offers the Anthropic API (per-token billing) beside the Claude Agent subscription
provider. The `anthropic` deny policy was removed from `opencode.json`, and the allowlist plugin
lists `anthropic/claude-opus-5-6`, `-sonnet-5-6`, `-haiku-5-5` and `-fable-5-2` with the variants
OpenCode offers (medium by default; Haiku also offers `none`). Display names are overridden in
`opencode.json` (`providers.anthropic.models.*.name`) to match Claude Agent: Opus 5.6, Sonnet 5.6,
Haiku 5.5, Fable 5.2. Opus 5.6 and Sonnet 5.6 replaced 5.5 on 22 December 2026. Two saved accounts, both from the
HomeLab `Anthropic API Key` item: **Personal** (field `credential`, also used by Hermes and
OpenViking; active) and **Chandra** (field `chandra's credential`, a separate Anthropic
organisation; saved, inactive). Do not use Chandra's key unless the owner says so. Claude Agent keeps one
account only. A live Haiku request on Personal passed; Chandra's key was validated against the
Anthropic API but not exercised through OpenCode. Usage/credit figures need an Anthropic Admin key
(not held); the credit balance is visible only in the Console. Backup of the previous config and
plugin: `~/.config/opencode/backup-anthropic-20261210/` (0600).

## Custom OpenCode agents removed, 20 November 2026

The Atlas agent family (Atlas, Forge, Scout, Vouch, Shield, Juror, Oracle and a `build` override) was removed at the owner's request after its automatic delegation mishandled a project. OpenCode runs with its built-in agents; a subagent starts only when the user asks for one in chat, on the model the user names. The model-allowlist plugin, the `model-catalog` skill and the other skills stay. A default model (`opencode-go/deepseek-v4.1-flash#max`) is now set in `opencode.json`, because without an agent supplying one new sessions defaulted to `openai/gpt-6.2-astra`. Details, rollback (tag `pre-agent-removal-20261120`) and the config backup path: [opencode-orchestrator/README.md](opencode-orchestrator/README.md).

## Browse exception, 16 November 2026

The owner approved OpenCode Browse (extension 0.0.17, Anomaly) so agents on l3b can drive the owner's real signed-in Chrome on a Mac. This overrides the 8 Nov decision and the Playwright-CLI-only rule for that use; Playwright CLI and Browser Use stay for tests and server-side browsing. The relay (`browse-relay.service`, systemd user, port 19988) listens on `0.0.0.0` by owner choice, unencrypted and unrestricted, so Docker bridges can reach it. Use the hostname `l3b.cc.cd:19988` or `10.1.1.10`. Paired browser: `chromium-10-1-1-232`. Manage with `browse pair --list`, `browse pair --revoke <id>`, `browse uninstall`. Verified: Hacker News top story read through the paired Mac browser.

## Current browser policy — 2 November 2026

Browser automation is **Playwright CLI only**: `playwright-cli` plus the official
`playwright-cli` skill in `~/.agents/skills/playwright-cli`. Playwright MCP,
Chrome DevTools MCP, the `tools` browser stack, `agent-browser`, Puppeteer-based
agent tools and duplicate browser MCPs are retired. The historical all-four MCP
notes below are migration context, not current configuration.

Excalidraw CLI added 2026-10-25: official user-global CLI plus shared local
skill for all four agents. Local scene rendering is account-free; no cloud
uploads or MCP added. See [EXCALIDRAW.md](EXCALIDRAW.md). The Homelab's current
diagram direction is an internal connected tree/flow board with IP labels.

Living architecture standard, 2026-10-25: all four global instruction files
point to the root Homelab AGENTS.md. Material infrastructure changes update
the [architecture inventory and diagrams](../../docs/architecture/README.md),
rebuild/validate, refresh Notion/OpenViking and commit/push scoped work. Private
address annotations and internal diagram exports remain outside public Git.

Current agent state, 2 November 2026: OpenCode and Hermes both use the
OpenViking memory provider at `https://memory.l3b.cc.cd` with the same
account-scoped key. Claude Code has OpenViking and OLX MCPs configured and both
connect; Codex CLI/config is absent. OLX runs as one shared stdio container behind the native
`olx-mcp-gateway.service` (`mcp-proxy`, loopback HTTP); all clients use
`http://127.0.0.1:8811/mcp`. Browser MCPs remain removed; Playwright
CLI is the only browser interface. The historical all-four sections below are
retained as migration context.

Herdr management support added2026-10-25 for all four agents: native lifecycle
hooks/plugins installed/current, plus shared local `herdr-control` skill. Existing
settings/MCPs/memory and launch commands preserved. See [HERDR.md](HERDR.md) for
paths, installation, checks, context boundary and rollback. New CLI/TUI sessions
load these components; setup did not start/control any live Herdr session.

India trading skills added 2026-11-05: the 29-skill MIT pack
`Shubhamkumartrichy/claude-trading-skills-india` is cloned to
`~/.local/share/india-trading-skills` and symlinked into the shared
`~/.agents/skills` root, Hermes and Claude Code. The hosted Zerodha Kite MCP
(`https://mcp.kite.trade/mcp`, 22 tools) is configured in OpenCode, Hermes and
Claude Code; it needs a per-session `login` tool call before data access. See
[INDIA-TRADING-SKILLS.md](INDIA-TRADING-SKILLS.md).

microsandbox added 2026-11-03 as a global host CLI plus one shared skill.
`/usr/local/bin/msb` (0.7.13) runs disposable agent microVMs on KVM with
per-user state in `~/.microsandbox`. The official `microsandbox` skill is
canonical at `~/.agents/skills/microsandbox`, symlinked into
`~/.claude/skills` and `~/.hermes/skills`, and read directly by OpenCode
through its `skills` roots. No MCP server was added. See
[../microsandbox/README.md](../microsandbox/README.md).

## OpenTunnel, 8 November 2026

`opentunnel` 0.6.2 (npm global, `~/.local/bin/opentunnel`) publishes a loopback
dev server at `https://<route>.<id>.opentunnel.xyz`. TLS terminates locally so the
relay never sees plaintext; the URL is unguessable rather than private.

The skill is canonical at `~/.agents/skills/opentunnel` (OpenCode reads that root
directly), symlinked into Hermes and Claude Code, and installed in OpenViking. It
ships a stdlib helper for the lifecycle the CLI lacks: `preview` (create, verify,
register purpose and TTL), `list`, `doctor`, `cleanup` and `destroy`, backed by
`~/.local/state/opentunnel-skill/registry.json`. Every destroy ends with
`opentunnel down`, which removes the autostart unit.

Policy: loopback dev servers only, never a homelab service, test credentials only,
destroy at the end of the task. Full runbook:
[OPENTUNNEL.md](OPENTUNNEL.md).

## Language servers, 2 November 2026

OpenCode **v2.2.5 does not run language servers**: it accepts and preserves `lsp`
configuration but starts no servers, exposes no LSP tool and produces no
diagnostics, per the V2 migration guide. The `lsp` block was therefore removed
from `~/.config/opencode/opencode.json`; do not reintroduce it expecting
diagnostics. **Hermes** owns post-write semantic diagnostics for `write_file` and
`patch`, lazily, inside trusted git worktrees only. Hermes-managed servers live in
`~/.hermes/lsp/bin` (`gopls`, `pyright`, `typescript-language-server` pinned to
TypeScript 6.0.3, `yaml-language-server`); `rust-analyzer` (standalone) and
`bash-language-server` live in `~/.local/bin`, with apt `shellcheck` required for
non-empty Bash diagnostics. Check with `hermes lsp status`. See [LSP.md](LSP.md).

## Four-agent standard, 2026-10-22

The owner now requires shared tools, MCP integrations and skills to remain aligned
across **Codex, Claude Code, Hermes and OpenCode**. This supersedes the old
three-agent scope and the earlier observation that OpenCode was absent. Global
instructions in all four harnesses record this rule. Preserve harness-specific
formats, native memory providers/plugins, authentication and approval choices.
Check configuration parity before marking future changes complete:

```sh
python3 infrastructure/agents/check-integrations.py
```

This read-only check compares presence, enabled state, command structure, remote
URLs and protected headers without displaying values. Newly added standalone
servers must propagate to all four. Hermes Context7's protected environment
reference remains intentional. This is a completion gate, not an unattended
configuration-writing daemon or proof of live connectivity/automatic capture.

OpenCode **v2.1.2** is installed at `~/.opencode/bin/opencode`, with `opencode2`
also present. Interactive Bash PATH was set by the owner-installed package;
`~/.local/bin/opencode` forwards to that binary for noninteractive agent use.
No second binary was installed. Global mode-0600 configuration lives in
`~/.config/opencode/opencode.json`, using v2 **mcp.servers**, `disabled: false`,
catalog/execution timeouts and **plugins**. Do not overwrite with old v1 examples.

Nine common MCPs are configured in all four: Playwright, Chrome DevTools,
Context7, shadcn, Orva, Supabase, Nivra, REA6.7.0 and OLX. Existing authenticated
URLs/headers were reused. Hermes gained the browser MCPs; Codex/Claude gained OLX.
Codex Chrome DevTools was enabled for the new all-four requirement. Removed OLX's
fixed container name and Hermes-only label to permit concurrent agent sessions;
read-only root, tmpfs, shared-memory and log limits remain. OpenCode OLX explicitly
uses `protocol: "2026-07-28"`, fixing its default legacy-handshake failure.

OpenCode's official `@openviking/opencode-plugin@2026.10.21-1` registers its MCP
and automatic recall/capture hooks, using existing `~/.openviking/ovcli.conf`
and the same account-scoped identity. No new/root key or duplicate MCP entry.
The package includes its memory/skills/experience skills. Extra global skill
roots are `~/.agents/skills`, `~/.claude/skills` and Hermes's productivity skills
(Quick Share/Karakeep). No broad approval/model-policy changes were made.

Explicit home, Homelab and Orva location API checks reported all **10 MCPs
connected**, including OpenViking. Plugin logs confirmed registration and healthy
authenticated memory service. Hermes native tests discovered Playwright25,
ChromeDevTools32 and OLX4 tools. Configuration parity passed. Full automatic
agent-turn recall/capture was not separately exercised. Some native CLI list
calls returned empty before location initialization; use a narrow explicit check:

```sh
opencode api GET /api/mcp --param 'location={"directory":"/home/dev/Homelab"}'
```

Never dump `debug config`, `/api/config` or raw command arguments: expanded
configuration can expose credentials. Large `opencode api` responses can be
truncated; narrow the operation or filter direct authenticated HTTP locally.
Do not mistake truncated JSON for an underlying service failure.

## OpenCode remote UI/API

### Current l3b handover — 2 November 2026

The owner requested restoring the established private HTTPS origin on the
single Debian host, using the previous vault password and preserving history.
Current source/procedure/evidence: [`../l3b/REMOTE-ACCESS.md`](../l3b/REMOTE-ACCESS.md).
The old LAN49374/Tailscale placement below is historical, not current exposure.
The native service handover must run outside its active conversation; completion
requires `NATIVE-HANDOVER-2026-11-02.json` with `state: verified`.
The official OpenViking V2 plugin/MCP and three bundled memory skills are now
verified; see [`../l3b/MEMORY.md`](../l3b/MEMORY.md). Codex/Claude clients remain
excluded. The older remote setup notes below are retained as migration context.

Upgrade follow-up, 2026-10-25: owner updated the installed binary to **v2.1.4**.
The existing user service was still running its pre-upgrade process. Restarted
with `systemctl --user restart opencode.service`; the actual running executable
reported v2.1.4, HTTPS UI returned200 and unauthenticated API returned401.
Unit remains enabled. Future CLI upgrades may require this separate service
restart; refresh the browser afterward. No authentication, MCP or proxy changes.

- URL: **https://oc.l3b.cc.cd**, private LAN/Tailscale through Caddy.
- Backend: **0.0.0.0:49374** on dev10.1.1.5.
- Explicit DNS-only Cloudflare A record: oc→10.1.1.3, matching local resolution.
- Native username: **opencode**, hard-coded in upstream v2.1.2. An email username
  is not supported. No source patch or extra authentication layer was introduced.
- **HomeLab → OpenCode** Login item holds the generated48-character password,
  URL and owner email metadata (iam.anuragvishwakarma@gmail.com, homelab contact
  l3bctl@gmail.com). Vault and active service credential were compared successfully.
- Native protected configuration/password: `~/.config/opencode/service.json`,0600.

Unauthenticated web UI shell returns200; protected API returns401. Authenticated
API access through HTTPS succeeded. Native API clients use HTTP Basic username
opencode plus the concealed vault password, not an invented Bearer token.
Pairing signs the browser/app into a30-day session; the link is single-use and
expires in5minutes. Password rotation invalidates prior sessions. Generate a
fresh link locally and never save it in Git, memory, Notion or Homepage:

Browser-mode pairing (Accept:text/html) was tested through HTTPS and issued a
session cookie; the subsequent API read succeeded without a Basic header.
Non-browser requests receive JSON credentials instead, so a plain urllib/curl
request is not a browser-cookie test. The upstream HTTP backend omits Secure on
its cookie behind TLS termination; Caddy adds Secure only to OpenCode session
cookies while preserving native HttpOnly/SameSite attributes. Verify this after
proxy or OpenCode upgrades. Homepage deployment is Synced/Healthy at f24dfd3;
all33 native Homepage HTTP checks passed and the live OpenCode card was verified.

```sh
opencode pair --url https://oc.l3b.cc.cd
```

The same server serves browser sessions. Caddy forwards WebSockets/streams and
uses its existing private network policy; no public tunnel/port-forward was
enabled. Homepage has an Applications card and native HTTP monitor, not an
unsupported metrics widget. Network restriction plus native authentication are
both retained; authenticated users inherit the powerful dev account's access.

The enabled systemd user service runs native `opencode serve --service`, reuses
the protected settings, integrates with CLI discovery and restarts on failure.
User lingering is enabled for boot startup without an SSH session. It does not
print passwords or put them in process arguments. Reproduce from the tracked unit:

```sh
install -m 644 infrastructure/agents/opencode.service ~/.config/systemd/user/opencode.service
systemctl --user daemon-reload
systemctl --user enable --now opencode.service
```

Use `systemctl --user restart opencode` for managed restarts. Native settings
commands can stop its daemon; start/restart the systemd unit afterward. Do not
run a second server on the port. Boot/failure-injection tests were not performed.
Original Caddy config retained at `/etc/caddy/Caddyfile.before-opencode`; staged
validation and graceful reload passed, with unrelated routes preserved.

Sources: [v2 web guide](https://github.com/anomalyco/opencode/blob/v2.1.2/services/www/src/docs/content/cli/web.mdx),
[v2 migration](https://github.com/anomalyco/opencode/blob/v2.1.2/services/www/src/docs/content/migrate-v1.mdx),
[OpenViking integration](https://docs.openviking.ai/en/agent-integrations/10-opencode).

## REA, installed 2026-10-22

REA (`rea-agents` from `morluto/rea`) is installed for the existing `dev` user.
The owner reviewed and approved the global Codex, Claude Code and Hermes plan
before configuration changes. Global means all projects for this user on this
machine, not every operating-system user or remote machine.

- Version: `6.7.0`.
- CLI: `/home/dev/.local/bin/rea` and `rea-agents`.
- Package: `/home/dev/.local/lib/node_modules/rea-agents`.
- MCP: local stdio, `npx -y rea-agents@6.7.0 mcp` in all three clients.
- No API key, public endpoint, Docker deployment or reverse proxy is required.
- No optional native analysis engines were installed.

| Agent | User configuration | Bundled workflow skill |
| --- | --- | --- |
| Codex | `~/.codex/config.toml`, `mcp_servers.rea` | `~/.agents/skills/reverse-engineer-anything` |
| Claude Code | `~/.claude.json`, `mcpServers.rea` | `~/.claude/skills/reverse-engineer-anything` |
| Hermes | `~/.hermes/config.yaml`, `mcp_servers.rea` | `~/.hermes/skills/reverse-engineer-anything` |

Codex has `startup_timeout_sec = 30` and `tool_timeout_sec = 450`.
Hermes has `enabled: true`, and its main YAML remains comment-free. REA supports
Hermes profiles; the verified paths above are the active default profile.
Existing MCP entries, authentication and unrelated settings were preserved.

### Reproduce

Node 26.9.0, npm 12.0.2 and `/usr/bin/ps` were available during installation.
Use a reviewed explicit version to reproduce; `@latest` may change later.

```sh
npm install --global --prefix /home/dev/.local rea-agents@6.7.0
npx --yes rea-agents@6.7.0 setup \
  --client codex --client claude_code --client hermes --dry-run --json
```

Review the plan and obtain approval before applying on another installation:

```sh
npx --yes rea-agents@6.7.0 setup \
  --client codex --client claude_code --client hermes --yes --json
```

The actual approved setup used `npx --yes rea-agents@latest setup` with those
three explicit client flags and resolved to 6.7.0. Its version-pinned MCP
registrations avoid silently switching tool contracts at the next session.
Do not use `--all-detected`: an old OpenCode configuration directory exists,
but OpenCode was not requested for installation and no working binary was found.

### Verification

```sh
rea --version
rea doctor --client codex --client claude_code --client hermes --skill --json
codex mcp get rea
claude mcp get rea
hermes mcp test rea
```

Verified on 2026-10-22:

- Setup reported `ready`; scoped doctor reported `healthy: true`.
- All three registrations and the bundled workflow skill were aligned. Skill
  version 42 advertises 207 tools.
- Each configured launcher passed actual MCP initialization, discovery of 207
  tools, and `binary_session` with expected package version 6.7.0.
- Claude's native status reported connected. Hermes's native probe connected
  and discovered 207 tools.
- `analyze_javascript_application` successfully inspected the local Quick Share
  `handler.js` through MCP, with a 256 MiB analyzer heap and 20-second per-source
  timeout. Static inspection did not execute or modify the function.
- Parsed before/after configurations were identical after removing only the
  added REA entry. All three live configs and their backups are mode 0600.
- `hermes gateway restart` completed gracefully, with replacement PID 115700
  starting at 09:27:11 UTC. Gateway and dashboard were active afterward, and
  Telegram polling reconnected. This is not an end-to-end iMessage test.

Restart existing Codex and Claude sessions to discover newly configured tools.
Standalone connection tests do not inject tools into an already-running chat.
The REA server is started on demand by each client, not as a permanent service.

`environment_healthy: false` is expected for the unconfigured optional native
providers (Ghidra, IDA, JADX and Kuna); it does not invalidate the scoped MCP
installation. Static JavaScript inspection works without them. npm also blocked
Frida's native install script under its existing install-script policy. Dynamic
Frida instrumentation was not enabled or tested. Do not claim every advertised
tool can work without its additional prerequisites, or loosen npm policy just
to remove a warning.

### Update and rollback

Review the new package and setup plan before updates. Update the global package
and rerun setup for the same three clients to keep launchers and skills aligned;
then reconnect clients and repeat diagnostics. Never add a floating `@latest`
MCP launcher solely to avoid this controlled refresh.

The installer retained protected first snapshots at:

- `~/.codex/config.toml.rea.backup`
- `~/.claude.json.rea.backup`
- `~/.hermes/config.yaml.rea.backup`

These contain existing credentials and must never enter Git, memory or logs.
For removal, review `rea uninstall --help` and use REA's ownership-aware
uninstaller, which removes REA-owned registrations and skills. Then remove the
global package with `npm uninstall --global --prefix /home/dev/.local rea-agents`.
Do not blindly restore an old full-config backup over newer agent changes.
Do not purge analysis data without an explicit request.

Sources: [official project](https://github.com/morluto/rea),
[installation](https://github.com/morluto/rea/blob/main/docs/installation.md),
[client configuration](https://github.com/morluto/rea/blob/main/docs/client-configuration.md).

## OpenCode check, 2026-10-22

No `opencode` command was available on PATH. No executable was found in the
usual user, Bun, npm-global, system or `/opt` locations, or in the bounded home
directory search. Global npm packages did not include OpenCode.
`~/.config/opencode/AGENTS.md` exists from an earlier setup, but that file alone
does not establish an installed or usable CLI. OpenCode was not installed or
modified as part of the approved three-agent REA setup.

## Hermes inference, 2026-10-25

Hermes now uses OpenCode Go / DeepSeek V4.1 Flash, with the existing Codex
`gpt-6-luna` OAuth route as fallback and medium reasoning. The Go key comes from
HomeLab → OpenCode Go → API KEY and is kept only in protected Hermes state.
OpenCode Console OAuth and the other agents' model defaults remain unchanged.
See [Hermes setup and rollback](../hermes/README.md#opencode-go-primary-inference-2026-10-25).

## Beautiful Rust, 2026-10-26

Three complete upstream skills are globally installed and discoverable in Codex,
Claude Code, Hermes and OpenCode: rust-best-practices, rust-review and rust-port.
They share canonical local files and are also in the OpenViking shared catalog.
Pinned source, Clippy references, reproduction, validation and updates are in
[BEAUTIFUL-RUST.md](BEAUTIFUL-RUST.md). Existing Rust projects were not modified.

## Claude subscription bridge in OpenCode, 2026-10-27

Historical setup, superseded by the31 October retirement below. OpenCode used @openchamber/opencode-claude1.6.0 through the official Claude
Agent SDK and existing CLI-owned Max login. New sessions default to Opus5.5
(1M context), with xhigh for Build/Plan. A real tool call and session resume
passed, and all10 existing MCPs stayed connected. The proxy is loopback-only;
no Claude API key, new login or permission bypass was required. See
[OPENCODE-CLAUDE.md](OPENCODE-CLAUDE.md) for defaults, environment, reproduction,
verification, update limits and rollback. Other agents' inference stays separate.

## Legacy Claude bridge retirement, 2026-10-31

Removed the unused external Claude plugin from startup configuration and its
exact global/Build/Plan model overrides and SDK environment drop-in. Preserved
other providers, MCPs, skills, credentials and active sessions. No manual service
restart, location reload or binary upgrade. Native Claude Agent requires2.2.3+;
current server2.1.4 cannot activate it. Loaded plugin/package files remain until
a safe restart/upgrade window. See [research and migration gates](OPENCODE-CLAUDE.md).

## OpenCode 2.4.1 upgrade, 23 November 2026

Installed the SHA-256-verified upstream Linux V2 binary and activated it via
an independent user systemd timer after active sessions cleared. Fresh checks
confirmed CLI and server 2.4.1, session history, HTTPS 200, 13 models, and eight
connected MCPs. Kite still requires authorization (HTTP 401). No service
restarts beyond the planned handover or journal errors were observed; the
cross-agent integration checker still did not pass.

No schedules were created or browser data imported. After verification, the
owner requested removal of the upgrade rollback set. The saved 2.3.2 binary,
config copy, and pre-upgrade database snapshot were removed; the live
configuration and session database were not touched.

## OpenCode 2.3.2 upgrade, 18 November 2026

CLI upgraded 2.3.0 -> 2.3.2 with `opencode upgrade --method curl 2.3.2` (V2 line; GitHub's
"latest" tag points at V1, so read the release list). 2.3.1 adds background compaction (on
by default), timed-out shell commands moving to the background, and GPT-6.2 in the ChatGPT
picker; 2.3.2 fixes GPT-6.2 prompt caching (the system prompt was re-billed as uncached input
on every step). **The service was restarted at 17:34 IST the same day** by a transient systemd-run timer outside the service. Verified directly afterwards: live server 2.3.2, unit active with 0 restarts and 0 journal errors, `oc.l3b.cc.cd` 200, 13 models, Browse/OpenViking/Orva/Nivra/OLX/REA/shadcn/context7 connected. (The helper script's own report was incomplete and printed a wrong 'before' version, so it was not used as evidence; Kite shows 'no bearer token' and needs its daily owner login.) Rollback:
`opencode upgrade --method curl 2.3.0`, then restart. (The saved 2.3.0 binary was deleted on 2026-11-18 after the 2.3.2 upgrade was verified.)

## Native Claude Agent migration completed, 2026-10-31

Owner authorized the upgrade/restart. CLI and live OpenCode server now run2.2.5;
native Claude Agent uses the existing Max CLI login. A real shell-tool turn and
resume passed, all10 MCPs connected, shared four-agent checks passed and HTTPS
returned200. No global model default was forced. Removed343MiB of legacy plugin
cache after verifying no process references it. See the current section of
[OPENCODE-CLAUDE.md](OPENCODE-CLAUDE.md); older pending-migration notes are history.

## OpenCode 2.2.6 upgrade, 8 November 2026

Upgraded with `opencode upgrade 2.2.6` (2.2.5 -> 2.2.6; minor release, no
plugin or remote-service changes). The running service needed a separate
restart; it was done by a transient `systemd-run --user` timer outside the
service's process group, because the active conversation is served by
`opencode.service`. Verified after restart: new PID, v2.2.6, HTTPS 200,
0 restarts, 0 journal errors, OpenViking plugin healthy, memory about 2.5 GB
(was 15 GB before, with many duplicate MCP processes). The Hermes gateway was
restarted gracefully the same night (v0.23.0, service definition refreshed).
First recall after restart injected 0 entries, matching the 0.62 cutoff.
Rollback: `opencode upgrade 2.2.5` then `systemctl --user restart opencode`.

## Agent memory plugin updates, 8 November 2026

- **OpenCode plugin** `@openviking/opencode-plugin` 2026.11.1 -> 2026.11.5-1,
  pinned exactly in `~/.local/share/openviking-plugin/package.json` (a caret
  range would not select a pre-release). Diff before install: additive only
  (`magpie` harness, `captureWithoutSession`/`nativeAgents`, URI-guard example
  hint, new `openviking-rule-search` skill). Settings still resolve: cutoff
  0.62, 5 items, full-text hits, skill catalog off, 3 excluded paths.
- **Hermes plugin** `openviking` 2.1.1 -> 2.1.2 via
  `hermes plugins install openviking --force --enable --yes-deps`
  (`plugins update` refuses catalog installs without a git dir). Gateway
  restarted gracefully; memory settings unchanged.
- Restarts verified: OpenCode v2.2.6 on the new plugin, HTTPS 200, 0 restarts,
  0 journal errors, about 1 GB RSS (from 15 GB), plugin healthy 165 registrations.
- Known upstream noise, unchanged by the updates: `Failed to save session state`
  ENOENT renames (273 in the log, clustered in busy restart windows). The
  in-process save chain cannot serialize across OpenCode's per-project plugin
  instances sharing one state file. Session state is rebuilt, memory commits are
  unaffected. Do not patch `node_modules`; re-check after the next plugin release.

## Context Mode (13 December 2026)

Installed the vendor-recommended way for OpenCode V2: `opencode plugin add
context-mode` (the hooks plugin) plus `context-mode setup --agents opencode`,
which also writes the `ctx-doctor`, `ctx-stats` and `ctx-upgrade` skills under
`~/.config/opencode/skills`. `context-mode doctor --agents opencode` must
report PASS for parse, list, mcp, hook-registered, hook-runs, hook-seen and
skills. The package is the checksum-verified 2.2.17 copy at
`~/.local/share/context-mode-2.2.17`; the local server command is
`/usr/local/bin/node <that>/server.mjs --agent opencode`.

The config holds the server twice on purpose: `mcp.servers.context-mode`
(V2 layout, checked by `check-integrations.py`) and the V1-style
`mcp.context-mode` that the vendor setup writes. V2 normalises both to one
server name, so there is one connection per directory, not two. Do not delete
the V1 key by hand: the vendor doctor reports "not set up" without it.

Effect: a large shell or read result (about 20 KB or more) is denied with a
pointer to `ctx_execute`; compaction keeps a session snapshot. Live check: a
183 KB `cat` was blocked and answered through `ctx_execute`. Each active
directory runs one server of about 100 MB. OpenViking stays the long-term
memory; Parallel MCP stays enabled for research.

Indexes persist under `~/.context-mode`; never index credentials, backups or
private configurations, and use `ctx_purge` with a source to discard
temporary material. A subprocess does not replace microsandbox for untrusted
work.

Upgrade: test the pinned npm package in a disposable VM with install scripts
disabled, check `SHA256SUMS`, copy it to a new versioned directory, update both
config entries, run `opencode plugin update`, then `context-mode doctor`,
`opencode mcp list` in two projects and
`python3 infrastructure/agents/check-integrations.py --memory`. Roll back with
`context-mode setup --remove --agents opencode` followed by
`opencode plugin remove context-mode`, or restore the pre-change copy of
`opencode.json`.

## OpenLine retired and OpenCode 2.5.1 upgrade, 13 December 2026

**OpenLine retired at the owner's request.** The iMessage/Photon bridge is gone
from this host: user service and unit, `~/.config/openline` (all its secrets),
`~/.local/state/openline`, and the local clone. The code lives in the private
repository `Harsh-2002/openline` (`main`, commit `79e6274`); a fresh clone
passed type-check and all 104 tests in a clean VM before the local copy was
deleted. Nothing in OpenCode's configuration referenced it and its Assistant
session was already gone. User lingering stays on for `opencode.service`. The
Photon project and shared line live in the owner's Photon dashboard and were not
touched; the project secret was once pasted into a chat transcript, so delete or
rotate that project there.

**OpenCode 2.4.6 -> 2.5.1** with `opencode upgrade --method curl 2.5.1`. The
release notes' only upgrade note (stricter `plugin.use` for Git/URL plugins)
does not apply: no `plugin.use` rules exist and the configured plugins are local
paths or npm packages. A blob-hash data migration is included, so a rollback set
was saved first in `~/.local/state/opencode-upgrade-2.4.6` (mode 0700): both
config files, the 2.4.6 binary and a consistent copy of the session database
(SQLite integrity check ok, 724 sessions, 1.3 GB). Delete it once 2.5.1 is
trusted.

The running server stays on 2.4.6 until restarted. The restart is done by a
transient `systemd-run --user` timer (`opencode-handover-restart`) outside the
service, because the active conversation is served by `opencode.service`, and
`opencode-handover-verify` later writes `/tmp/opencode/handover-2.5.1.txt`.
Only one session was working (this one) when it was scheduled. **Restart verified 13:55 IST:**
the server reports 2.5.1 (new PID, 0 restarts, 0 journal errors, HTTPS 200,
9 MCP servers connected, sessions readable, about 4 GB memory). One finding: a
stale root-owned copy of 2.2.5 remains at `/usr/local/bin/opencode` (1 November
install) and is what any process with a bare PATH runs, for example transient
timers. The service and the user shell use `~/.opencode/bin/opencode` (2.5.1)
and are unaffected. Replace or remove it with sudo when convenient; not done.
Rollback: `opencode upgrade --method curl 2.4.6`, restart, and restore the saved
database only if the migration misbehaves.
