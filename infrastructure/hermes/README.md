# Hermes Agent on dev

## OpenCode handoff from Hermes

Hermes has the local `opencode-bridge` skill, backed by
[`hermes-opencode`](skills/opencode-bridge/hermes-opencode). The wrapper calls
the installed OpenCode V2 CLI against the existing managed server. It offers
`list`, `status`, and `result` for read-only checks; `start`, `followup`, and
`stop` for explicitly requested session operations; and `one-shot` for
explicit short tasks using `opencode run`. It does not retry a submission
through the other mode. OpenCode continues to own the workspace, models,
accounts, and permissions; Hermes stays on Anthropic.

On `dev`, the skill directory is linked from `~/.hermes/skills/opencode-bridge`
and the executable from `~/.local/bin/hermes-opencode`. Both point into this
repository. To roll back, unlink those two entries only. The official `opencode`
skill is retained. No new server, MCP, third-party plugin, or custom agent is
needed. The community plugin is oriented toward oh-my-openagent and uses
`serve` and older `--attach`/`--variant` options not suitable for this setup.

Verified against OpenCode v2.3.2: Hermes loaded the skill and queried existing
sessions; an isolated no-edit session accepted a chosen model, returned a
result, and answered a follow-up; interrupting an idle session was a no-op.
The CLI one-shot path also returned the requested marker. Temporary OpenCode
sessions were removed. Live Telegram and interruption of an actively running
task were not tested.

## Current inference — 9 December 2026

Hermes uses the direct Anthropic API with `claude-sonnet-5-5`,
`agent.reasoning_effort: medium`, and no model fallback. This is separate
from OpenCode's Claude Agent provider and model policy.

Upgraded from stable **v0.23.6** (`a6d60eda2aa6`) to stable **v1.0.0**
(`2e0157dd9307`) on 9 December 2026. The updater created a full pre-update
backup at `~/.hermes/backups/pre-update-2026-12-09-082346.zip` (28.2 MB),
migrated config `v56` → `v57`, rebuilt the Python/Node/TUI/web dependencies,
and restarted `hermes-gateway.service`. Verification after the restart:
`hermes -z` returned `OK` on Sonnet 5.5; the Hermes transcriber returned a
255-character transcript from the private ASR service; `hermes memory status`
reported OpenViking available; MCP servers remained enabled except the
pre-existing Kite authentication gap. Telegram was already disabled before
the upgrade and remains disabled.

v1.0 enabled its default `google`, `qqbot` and `weixin` plugins and removed
the obsolete `delegation.max_iterations` key. Webhooks are not configured, so
the v1.0 webhook-signature change does not affect this host. The OpenViking
plugin (v2.1.2) remains compatible despite the v1.0 `SessionDB` removal.

The former Origon qwen provider and its `ORIGON_API_KEY` were removed from
Hermes, its protected `.env` and its config backups on 9 December 2026. The
gateway was restarted to apply the removal.

Previously upgraded from v0.23.3 to stable **v0.23.6** (`a6d60eda2aa6`).
The updater restarted the gateway and verified its running commit.
The Anthropic API accepted adaptive thinking at medium effort, and a live
Hermes chat recorded Sonnet 5.5 as the model. The upgrade skipped pre-update
backups; the retired local upgrade archive and snapshot were removed.

## Anthropic migration — 21 November 2026

Native Hermes was upgraded from v0.23.0 to stable **v0.23.3** (`caafe5389ae5`).
Its sole configured chat provider is the direct Anthropic API, with
`claude-haiku-5-5` and `agent.reasoning_effort: high`, no model fallback.
The Anthropic Models API confirmed Haiku 5.5 supports adaptive thinking and
high effort; a direct API call and a Hermes chat smoke test passed.

The key source is HomeLab → **Anthropic API Key** → `credential`, installed in
the protected Hermes `.env`. OpenViking's VLM uses the same key from its own
protected `/data/apps/openviking/runtime.env`; neither copy is in Git. The
Hermes-only OpenCode Go key and cached login,
Codex login and fallback, and inactive Copilot inference pool entry were removed.
OpenCode Go and Codex are explicitly disabled in Hermes runtime configuration,
and the bundled Codex image-generation plugin is disabled. Upstream bundled
provider code remains intact for update compatibility; it is not a live login.
The GitHub tool credential was retained. Web search now uses Tavily instead of
Codex-backed OpenAI Native; incoming voice transcription now uses the private
ASR service, and OpenViking memory is unchanged. The gateway restarted on the
new release, and OpenViking memory reported available. OpenCode's accounts and
model policy were not changed.

The external migration backup remains protected credential material and was
left unchanged. The local November pre-update archive and snapshot are retired.

## Current state — native restore, 2 November 2026

Hermes **0.22.5** is installed natively for the `dev` host user under
`/home/dev/.hermes` (git install, Python 3.14.9). The previous profile's
`config.yaml`, protected `.env`, `auth.json`, `SOUL.md`, memories, skills,
sessions and platform state were imported. Config parity was checked by key
path: the only keys intentionally absent are `mcp_servers.playwright` and
`mcp_servers.chrome-devtools`, removed under the Playwright-CLI-only policy.
All 18 previous `.env` keys are present and non-empty; no value is recorded here.

`hermes-gateway.service` is installed as an enabled **user** service with
`loginctl` linger, so it survives logout and reboot. It reports four connected
platforms: **API server, Telegram, Photon/iMessage and Home Assistant**. Telegram `getMe`
returns `@heyhermesai_bot`; the allowlist contains only the owner's numeric ID
and `gateway.allow_all_users` is false. Photon reports stored device/project
credentials and its sidecar listens only on `127.0.0.1:8789`. The OpenViking
memory provider is installed, enabled and available; its API returned 200.
`HASS_URL` now points at `https://home.l3b.cc.cd` and the token-authenticated
Home Assistant API returns 200. Browser and computer-use toolsets are disabled;
the official `playwright-cli` skill remains available. The **OLX MCP** is enabled with four tools through the shared
`olx-mcp-gateway.service` at `http://127.0.0.1:8811/mcp`.
There are no cron jobs. Claude Code also has OpenViking and OLX MCPs configured.

The historical sections below describe the earlier cluster/container-era setup;
where they conflict with this banner, this banner is current.

REA 6.7.0 is globally configured for Hermes, Codex and Claude Code on `dev`.
Hermes uses the local stdio entry `mcp_servers.rea` and the bundled skill at
`~/.hermes/skills/reverse-engineer-anything`. Native connection and 207-tool
discovery passed; the gateway was gracefully restarted on 2026-10-22. Existing
settings and credentials were preserved and the main YAML remains comment-free.
See [shared agent tools](../agents/README.md) for exact installation, limits,
verification evidence, updates and rollback.

Supabase native HTTP MCP is configured in the protected live config as `mcp_servers.supabase`, URL `https://supabase.l3b.cc.cd/mcp`, with a direct Bearer header from HomeLab→Supabase→mcp-api-key. No OAuth/browser/export required. Native `hermes mcp test supabase` connected and discovered11tools; existing MCPs/settings were preserved. Gateway completed its graceful systemd user ExecReload/SIGUSR1 restart and is active. Supabase's key has administrative SQL/migration powers and requires LAN/Tailscale access. Reproduction/rotation helper and client backup locations are documented in `../supabase/README.md`; no credential is in Git.

The local `quick-share` skill was installed on 2026-10-09 at `/home/dev/.hermes/skills/productivity/quick-share/SKILL.md`; its reproducible source is [skills/quick-share/SKILL.md](skills/quick-share/SKILL.md). It instructs Hermes to use `/usr/local/bin/qs` to download supplied Quick Share images/files and upload requested deliverables, with default one-hour expiry, a maximum seven-day lifetime, and the installed CLI's 4 MiB upload limit. It covers stdin/MIME options, no-overwrite downloads, sanitization, and uncertain-upload failure handling. No extra keys, MCP server, or gateway configuration is needed. Skill discovery/validation does not prove a live transfer succeeded. If an existing session does not see the new skill, start a new Hermes conversation and list skills; no service restart is required for file-based discovery.

Home Assistant integration is active through `HASS_URL=https://home.l3b.cc.cd` and `HASS_TOKEN` in the mode-0600 live `.env`; the token-authenticated API returns 200. The owner-provided long-lived token is also stored as a concealed field in the existing `Home Assistant` HomeLab 1Password item. The same token powers Homepage's native Home Assistant widget through a separate Kubernetes Secret. The gateway was restarted and a token-authenticated Home Assistant API state read succeeded. The `homeassistant` toolset is enabled in Hermes; an agent session may need `/reload-mcp` or a new session to see newly available tools. No token is kept in Git.

Hermes Agent runs under the existing `dev` Linux account on `dev`, not a separate OS user. This deliberately reuses that account's Git, SSH, `gh`, and Codex CLI authentication. It also means Hermes has the same filesystem and command privileges as `dev`; do not grant Telegram access to anyone other than the owner's numeric Telegram user ID. The official installer creates the isolated Python/runtime tree under `/home/dev/.hermes/hermes-agent` and keeps Hermes configuration and sessions under `/home/dev/.hermes`. No browser/computer-use extras are installed. The working installation is v0.21.5 plus upstream main commit `09581caca` (2026-09-29); pinning the v0.21.5 tag failed because that tag lacks `pm/lock.json` and `pm.cli` required by the current installer, so the installer was rerun on main and validated.

Cloudflare CLI access was verified on 2026-10-08: the owner's separately installed `cf` (`1.0.0-beta.13`) is OAuth-authenticated under `dev`. The active Hermes gateway has `HOME=/home/dev` and `/usr/local/bin` on PATH, so it can reuse `cf` and its mode-0600 `/home/dev/.config/cloudflare/config/default.json` without another secret in `.hermes/.env`. Never display or copy that credential file into memory, prompts, or Git. Check `cf auth whoami` before operations, since authentication can expire. `cfdns` remains the independent minimal DNS helper; do not confuse the two. Other hosts/users need their own authentication. See [Cloudflare CLI access for agents](../proxy/README.md#cloudflare-cli-access-for-agents).

The primary model provider is now `opencode-go` with `deepseek-v4.1-flash`; `openai-codex` / `gpt-6-luna` is the automatic fallback. `agent.reasoning_effort: medium` is preserved. See the 2026-10-25 update below. Previously the primary was Codex. The existing Codex CLI login was imported into Hermes' own protected auth store via `hermes model`; a one-shot CLI model call succeeded.

Incoming voice transcription uses the private [ASR service](../asr/README.md), not Groq. The live `stt` config selects `provider: openai`, `stt.openai.base_url: https://asr.l3b.cc.cd/v1`, `model: whisper-1` (the ASR endpoint ignores the model name and accepts both `whisper-1` and its native name), and a 120-second timeout. Its Bearer key is the ASR key from `/data/apps/asr/runtime.env`, stored only in the mode-0600 Hermes config; the ASR endpoint remains private to LAN/WireGuard. Hermes' `config set/get` schema warns that `stt.openai.base_url` is unrecognized, but the STT runtime reads it; verify after upgrades. A real Hermes transcriber call against a Jellyfin audio file returned `success: true` with 1,010 transcript characters. The live `/home/dev/.hermes/.env` is mode 0600 and contains additional Photon and Home Assistant settings beyond this directory's bootstrap `.env.template`; never re-inject the template over the live file or those settings and `GITHUB_TOKEN` will be lost. Never put resolved keys in Git, chat, or command output. The `Groq API Key` vault item remains but is no longer used for STT.

Hermes' built-in OpenViking memory provider connects to `https://memory.l3b.cc.cd` with the same account-scoped agent key as Codex, injected from the `OpenViking` HomeLab vault item. The root API key is not used by Hermes. `hermes memory status` reports the plugin installed, active, and available. The provider's OpenViking search/read/remember tools are available to Hermes; ordinary built-in memory additions are mirrored by the provider, while replace/remove are not automatically mirrored.

The existing Telegram bot is `@heyhermesai_bot`. Its token is stored in the single HomeLab vault item `Hermes Telegram Bot` field `credential`; the owner's **numeric** ID is in `allowed-user-id`. The gateway environment sets `TELEGRAM_ALLOWED_USERS` to that ID, never a username or `*`. The bot token was verified with Telegram `getMe`, and the gateway connected in polling mode. Because the original token was pasted into chat, rotate it with BotFather, update the vault item, re-inject `.env`, and restart the gateway. Do not confuse the existing `Hermes Agent` vault item (mobile app login) with the Telegram bot token.

The only gateway is the `dev` user service `hermes-gateway.service`; `loginctl` linger is enabled so it starts after host reboot and survives logout. No public inbound port or Caddy route is needed. Check `hermes gateway status` and `journalctl --user -u hermes-gateway --no-pager -n 80`. At the owner's request, `GITHUB_TOKEN` in the protected live `.env` is a copy of the current `gh auth token` for the `Harsh-2002` login. It was compared byte-for-byte without printing either value; `hermes doctor` confirmed the env token was accepted by `api.github.com`. Refresh this copy if the `gh` login token rotates. Web search uses `web.search_backend: openai-native` through Codex OAuth; URL extraction retains the default keyless Firecrawl backend.

Photon/iMessage is also configured in the same live `.env`; `hermes photon status` reports stored device/project credentials and installed sidecar dependencies, and the Node sidecar listens on loopback port 8789. The gateway currently logs `target_not_allowed` for its startup notification to the owner's number: Photon's shared/free line cannot initiate a conversation with a new target. Text the assigned Photon iMessage line once from the allowed phone number before expecting outbound notices or replies. Do not remove the `PHOTON_*` keys while changing Telegram or GitHub settings.

`TELEGRAM_HOME_CHANNEL` is set to the owner's numeric Telegram ID and `TELEGRAM_HOME_CHANNEL_NAME` to `Hermes` in the protected `.env`. This is the proactive/cron delivery destination, not the only conversational channel. Photon is connected, but its shared line needs the owner to send the first iMessage before proactive replies can work. Restart `hermes-gateway.service` after editing either home-channel setting.

The private dashboard runs as `hermes-dashboard.service` under the same `dev` user at `10.1.1.5:9119`, behind the existing Caddy route `https://hermes.l3b.cc.cd`. Pocket ID OIDC uses the public PKCE client `hermes-dashboard` restricted to the `infrastructure-admins` group, with callback `https://hermes.l3b.cc.cd/auth/callback`. The live clean YAML is `/home/dev/.hermes/config.yaml`; its pre-cleanup reference is `/home/dev/.hermes/config.yaml.before-cleanup-2026-09-29`. The cleanup removed only comments and blank lines and preserved the parsed active configuration byte-for-byte. No client secret is used. Caddy keeps this route private; do not publish it casually because the dashboard can operate Hermes. Verify with `systemctl --user status hermes-dashboard` and `curl https://hermes.l3b.cc.cd/api/status`: `auth_required` must be true and `auth_providers` must contain `self-hosted`. Browser sign-in still requires a human test.

The active YAML now has no comments, including inline comments. `agent.disabled_toolsets` explicitly excludes `x_search`, `video_gen`, `spotify`, `video`, `discord`, `discord_admin`, and `yuanbao`; their stale entries and unused Discord/Yuanbao platform mappings were removed. These names remain in the denylist so an installed plugin or composite toolset cannot silently re-enable them. `updates.check: true` shows passive update notices; it does not install updates automatically. Do not add an unattended `hermes update` timer without testing the upgrade and plugin restart path; the gateway and dashboard are separately managed user services.

Search stays `web.search_backend: openai-native` via Codex OAuth and extraction is pinned to `web.extract_backend: firecrawl`. `TAVILY_API_KEY` is a protected copy of the single `Tavily API Key` HomeLab vault item, tested with a real one-result Tavily search. It is standby, not an automatic secondary search: Hermes does not support a keyed Tavily failover behind OpenAI Native, whose search runs on the Codex server. If OpenAI Native must be replaced, set `web.search_backend: tavily` and restart the gateway and dashboard; restore `openai-native` afterward. Do not claim that merely storing the Tavily key activates failover. The key was pasted into chat, so rotate it in Tavily and update the same vault item and protected `.env` later.

Hermes personal context is split deliberately: `/home/dev/.hermes/SOUL.md` holds behavior, `memories/USER.md` holds compact durable user context, and `memories/MEMORY.md` holds memory hygiene. The richer shared profile and career/project context are `viking://user/iam-anuragvishwakarma/memories/anurag-profile.md` and `viking://user/iam-anuragvishwakarma/memories/anurag-context.md` in OpenViking; search and read were verified after the 2026-09-29 update. They contain no keys, exact home address, salary or transient infrastructure state. Latest user instructions and current project runbooks override profile memory. Do not overwrite these files with an old template during a Hermes upgrade.

At the owner's explicit request, `approvals.mode: off` is set persistently in `/home/dev/.hermes/config.yaml` for full command-approval bypass in CLI and Telegram sessions. Hermes' non-bypassable hardline blocklist still applies. This is high-trust access to the entire `dev` account, including SSH, GitHub, and the service-account vault helper; keep the Telegram allowlist to the single numeric owner ID, rotate the exposed bot token, and do not add other bot users casually. Check with `hermes config get approvals.mode`; to restore guarded behavior, set `smart` and restart `hermes-gateway.service`.

After rotating the bot token, update only the `credential` field of the existing `Hermes Telegram Bot` item and the `TELEGRAM_BOT_TOKEN` line in the protected live `.env`, preserving all other lines. Then run:

```sh
systemctl --user restart hermes-gateway
hermes gateway status
```

Update the pinned Hermes release deliberately after reviewing its release notes, then recheck Codex auth, OpenViking memory, Groq STT, and Telegram access. Never place secrets in tracked configuration or automatic memory transcripts.

## shadcn MCP integration (2026-10-04)

Codex and Hermes on dev both have an MCP server named `shadcn`, using the official stdio command `npx -y shadcn@latest mcp`. Codex stores it in `~/.codex/config.toml`; Hermes stores it in `~/.hermes/config.yaml` under `mcp_servers`. Existing servers and credentials are preserved. No API key, public port, Docker service or reverse proxy is required for the public registry.

Restart Codex to load the new server. Hermes can reload MCP connections or restart its user gateway/dashboard services. Registries are selected from the active project's `components.json`; do not pin the server working directory to the homelab repository or initialize UI components here. The public `@shadcn` registry works without custom credentials. Private registries need their own project-specific authentication.

The upstream-recommended `@latest` is intentional and may resolve newer CLI releases later. On setup, npm resolved shadcn 4.21.1. Check registry search and tool discovery after future changes. Source: [official shadcn MCP documentation](https://ui.shadcn.com/docs/mcp).

Validated stdio initialization, seven tools, and a real public-registry `button` search returning results. The 4.21.1 search result has an upstream formatting defect (`[object Promise]` in inline add-command hints); component search itself succeeds. Do not copy those hints as shell commands. No project components were installed during verification.

## Karakeep CLI integration (2026-10-03)

Hermes uses the official `@karakeep/cli@0.33.2`, not an additional MCP server, to manage the owner's bookmarks at https://pin.l3b.cc.cd. The package lives in `/home/dev/.local/share/karakeep-cli`; `/home/dev/.local/bin/karakeep` is on the gateway's existing PATH.

The dedicated key is saved in HomeLab → Karakeep → `Hermes API Key`, with its ID and scopes in adjacent fields. It was created through native Karakeep authentication using the existing vault login. Its scopes are `users:read`, `bookmarks:readwrite`, `lists:readwrite`, `tags:readwrite`, `highlights:readwrite`, and `assets:readwrite`, without administrative access. Do not generate another key during routine setup or put it in Git, prompts, or memory.

The CLI reads `/home/dev/.config/karakeep/config.json` (0600, parent directory 0700). No additional `.hermes/.env` secret or shell export is necessary. Preserve this file across upgrades; restore its secret from the same vault field if needed.

The official skill from `karakeep-app/karakeep`, tag `v0.33.2`, is installed at `/home/dev/.hermes/skills/productivity/karakeep/SKILL.md`. A small local section tells Hermes to reuse the protected CLI configuration, avoid printing credentials, resolve IDs before modifications, and use positional `lists get <id>` syntax. Preserve that section when updating the upstream skill.

Validation passed: native account authentication, temporary text bookmark creation/update/read, tagging, private list creation/membership, full-text search and tag-filtered search. Only the temporary test bookmark, tag and list were deleted afterward. These tests validate the CLI integration, not a live Telegram/iMessage conversation.

Search initially failed because the Karakeep app service did not receive `MEILI_MASTER_KEY`, although Portainer already supplied the secret to Meilisearch. Added the missing environment mapping in the tracked Compose and updated stack 80 through the Portainer API, preserving existing environment values without an image pull. Retesting confirmed actual indexing and retrieval. Keep this mapping on future redeployments; no database/index reset was needed.

Useful checks, without exposing credentials:

```sh
karakeep --version
karakeep --json whoami
karakeep --json bookmarks search 'your search terms' --limit 5
stat -c '%a %n' /home/dev/.config/karakeep /home/dev/.config/karakeep/config.json
```

Sources: [official CLI](https://docs.karakeep.app/integrations/command-line/), [official agent skill](https://github.com/karakeep-app/karakeep/tree/v0.33.2/skills).

## OpenCode Go primary inference, 2026-10-25

Hermes uses native `opencode-go` / `deepseek-v4.1-flash` at
`https://opencode.ai/zen/go/v1`, with top-level `fallback_providers` containing
`provider: openai-codex` and `model: gpt-6-luna`. Reasoning stays `medium`.
The native provider supplies the required `x-opencode-session` affinity header.
A raw request without that header returns `MissingSessionID`; this is not an
authentication failure. No Go account privacy/region setting was changed.

The source credential is HomeLab → OpenCode Go → concealed **API KEY**. Retrieve
it through `scripts/op-sa` in a process that captures output; never print it.
Only the existing live `~/.hermes/.env` receives `OPENCODE_GO_API_KEY` (0600).
Preserve every other variable. OpenCode Console OAuth is separate and was not
copied or replaced. Codex OAuth remains in Hermes's protected auth store.
This is a Hermes inference choice, not a change to the other agents' defaults
or to shared MCPs, skills or memory identities.

Validation: authenticated Go model discovery and a minimal completion passed.
A native Hermes CLI turn using the configured default returned the expected
response without a fallback notice. Session evidence recorded the Go provider,
two API calls and one successful harmless terminal tool call. A separate native
Codex probe confirmed the fallback route still returns a response. Gateway
reload and dashboard restart apply
the protected settings; Telegram, Photon iMessage and Home Assistant adapters
reported connected, and the dashboard returned HTTP 200. Existing conversations
may retain a per-session model
override, so use a new chat or the native model selector for such sessions.
The fallback chain is configured and the existing OAuth is preserved; a forced
provider-outage drill was not performed.

Rollback: private pre-change copies of `config.yaml` and `.env` are under
`~/.hermes/backups/opencode-go-20261025T175019Z/` (0600 files, 0700 directory).
Restore them only after checking for subsequent edits, then reload the gateway
and restart the dashboard. Do not copy backups into Git or memory.

## Beautiful Rust skills, 2026-10-26

Hermes discovers rust-best-practices, rust-review and rust-port as enabled local
skills through symlinks to the shared canonical files in ~/.agents/skills.
The bundled references are present, and all three are also in OpenViking's
shared skill catalog. No gateway restart, model or MCP change was needed. See
[shared setup](../agents/BEAUTIFUL-RUST.md) for source revision and verification.
