# Homelab

This repository is the reproducible configuration brain for the homelab. The Notion runbook is the operational brain: topology, decisions, access procedures, validation results, and recovery instructions.

Start a new agent or chat with [`HANDOFF.md`](HANDOFF.md). It lists the authoritative Notion pages, access conventions, deployed architecture, pending work, safety rules, and the ready-to-paste continuation prompt.

## Current single-node core

The [l3b core runbook](infrastructure/l3b/README.md) records restored Portainer,
AdGuard Home/Unbound, Caddy and Pocket ID/Tinyauth, their Portainer stack sources,
persistent paths and [acceptance checks](infrastructure/l3b/CORE-VERIFICATION-2026-11-02.json).
Docker publishes only **53/UDP and443/TCP+UDP**. OpenCode and WireGuard remain
native on the host. Other application restorations are deferred; older cluster
endpoint/deployment tables below are historical, not current live inventory.
The private [Homepage dashboard](https://l3b.cc.cd) is deployed through Portainer
with current core cards. WireGuard is the chosen VPN; Tailscale is retired.
The follow-up restores [OpenViking memory](infrastructure/l3b/MEMORY.md) for native
OpenCode with the official plugin/skills and owner-selected automatic capture.
Generic single-word stacks contain actual single-word service names. The
[native OpenCode HTTPS handover](infrastructure/l3b/REMOTE-ACCESS.md) reuses the
previous vault login; its completion is tracked separately because restarting
the server hosting the active conversation must happen after that turn ends.

## Host WireGuard

**Current completion handoff:** [2 November 2026](infrastructure/l3b/HANDOFF-2026-11-02.md).
The owner reports WireGuard working; iPhone handshake/traffic were observed.
[Non-secret configuration reference](infrastructure/l3b/config/README.md)
includes source permissions/hashes and explains excluded private state.

The [host-native WireGuard runbook](infrastructure/l3b/wireguard/README.md)
records deployment, profile management, router prerequisites and test limits.
[Current VPN flow](docs/architecture/wireguard.svg) distinguishes the new node
from the historical cluster diagrams.

## New Debian node handoff — 1 November 2026

The [complete l3b setup handoff](infrastructure/l3b/HANDOFF-2026-11-01.md)
records the fresh bare-metal Debian installation, storage, security, Docker,
development/agent tools and authenticated headless Notion CLI. It distinguishes
live checks from earlier tests and future work. Older cluster documentation
remains historical context and is not evidence of restoration onto this node.

## Architecture diagrams

Primary artifact: the internal, editable **Excalidraw topology tree and flow
board**, with IP/port labels, stored locally under docs/architecture/internal.
It is intentionally not published. The owner rejected the earlier presentation
sheets below; use the [current workflow](docs/architecture/README.md).

The [living architecture](docs/architecture/README.md) contains a share-safe
[physical/service overview](docs/architecture/homelab.svg),
[traffic/data flows](docs/architecture/flows.svg) and
[printable PDF](docs/architecture/homelab-architecture.pdf).
Inventory and diagrams are versioned as code. Update and rebuild them with
material infrastructure changes; internal-IP exports stay outside public Git.

Storage incident, 2026-10-17, restored October 18 IST: ISO is available again on the same SSD with an adapter-specific USB transport workaround, tested from all three nodes. Full raw/repaired recovery images are retained. ZimaOS VM 108 was deleted by the owner; an orphaned disk file remains, not an active VM. See the [recovery record](infrastructure/store/INCIDENT-2026-10-17.md) for validation limits and reboot/failover requirements.

## Administrator identity

Homelab email identity: **Anurag Vishwakarma (l3b)**, `l3bctl@gmail.com`. Use this dedicated Google account for homelab SMTP and related service email. SMTP requires a Google app password held in 1Password, never Git. This sender identity does not replace existing Pocket ID administrator login identities.

Public development endpoint: `https://dev.l3b.cc.cd` → existing Caddy → dev VM `10.1.1.5:3000`. Owner-approved public exposure on 2026-10-05; backend application authentication/configuration is owner-managed. See `infrastructure/dev/README.md` and `infrastructure/proxy/README.md`.

Use `iam.anuragvishwakarma@gmail.com` for personal logins when a service accepts an email address or OIDC identity. Use `iam-anuragvishwakarma` when a conventional username is required. Do not create new personal accounts with dotted or underscored username variants. Keep operating-system accounts, Kubernetes service accounts, and application service users distinct because they are machine identities.

## Repository layout

- `talos-k8s/` — safe Talos patches and Cilium networking configuration.
- `gitops/` — Argo CD bootstrap, cluster applications, and workload manifests.
- `infrastructure/` — reproducible proxy configuration and sanitized service runbooks.
  - `infrastructure/agents/` — shared coding-agent integrations, REA installation, verification and recovery.
  - `infrastructure/proxmox/` — Proxmox host resolver baseline.
  - `infrastructure/tailscale/` — three-node Tailscale subnet routing, direct `dev` client, and recovery runbook.
  - `infrastructure/pocket-id/` — Pocket ID systemd service, pinned upgrade helper, and runbook.
  - `infrastructure/onepassword/` — scoped 1Password service-account and secret-handling runbook.
  - `infrastructure/pulse/` — archived Pulse evaluation and rebuild guide.
  - `infrastructure/beszel/` — Beszel hub and agent services, public key, HA, and operations runbook.
  - `infrastructure/metrics/` — Grafana, VictoriaMetrics, exporters, storage inventory, and Kubernetes collection.
  - `infrastructure/uptime-kuma/` — native Uptime Kuma service, private proxy authentication, and recovery runbook.
  - `infrastructure/slate/` — external ntfy, Uptime Kuma, Caddy, and recovery runbook.
  - `infrastructure/zima/` — historical ZimaOS deployment, removed by the owner.
  - `infrastructure/immich/` — Immich Compose deployment and safe restore procedure.
  - `infrastructure/portainer/` — Portainer EE Compose deployment and safe restore procedure.
  - `infrastructure/registry/` — public Docker Registry and its RustFS-backed restore procedure.
  - `infrastructure/frigate/` — private Frigate NVR, OIDC proxy integration, and retention policy.
  - `infrastructure/motrix/` — Motrix Server Compose deployment, SMB download path, and recovery runbook.
  - `infrastructure/qbittorrent/` — standalone retained download client and private access rules.
  - `infrastructure/arr/` — retired media automation; historical redeployment docs only.
  - `infrastructure/n8n/` — unified n8n, PostgreSQL, SearXNG, and isolated Assistant/Agent sandbox Stack.
  - `infrastructure/supabase/` — single Kubernetes Supabase suite, CloudNativePG hot standbys, Longhorn block storage, SMTP and API/MCP access. VM108 and PocketBase are removed.
  - `infrastructure/openviking/` — shared agent memory, local embeddings, Groq/Cerebras fallback, and Portainer operations.
  - `infrastructure/minio/` — historical MinIO-to-RustFS migration record.
  - `infrastructure/rustfs/` — native RustFS S3 service, OIDC, HA, and upgrade runbook.
  - `infrastructure/cairn/` — fresh native Cairn S3 service on the `s3` LXC and its operations runbook.
  - `infrastructure/bookorbit/` — BookOrbit reading library (public/private split-horizon at read.l3b.cc.cd), Pocket ID sign-in, Cairn notes import, and backup/rollback runbook.
  - `infrastructure/orva/` — Orva serverless VM, Proxmox firewall, HA, and replication runbook.
  - `infrastructure/restored-services/` — recovered Portainer workloads, storage paths, and validation state.
- `scripts/` — administrative helper scripts.
  - `scripts/cfdns` — minimal POSIX Cloudflare DNS CLI; token and zone remain in the environment or the non-Git Cloudflare environment file.

## Safety rules

- Never commit kubeconfigs, Talos machine configurations, Talos secrets, private keys, tokens, or environment files.
- Put declarative, non-secret cluster state in Git before applying it.
- Encrypt future Kubernetes secrets with SOPS and age before committing them.
- Pin Helm chart versions and review upgrades through Git.
- Validate recovery instructions in the Notion runbook after material infrastructure changes.

## Cluster endpoints

| Component | Address |
| --- | --- |
| Kubernetes API VIP | `10.1.1.200` |
| Tailscale subnet routers | `px10`, `px20`, `px30` |
| Cilium LoadBalancer pool | `10.1.1.170-10.1.1.190` |
| Argo CD service | `10.1.1.171` |
| Argo CD UI | `https://argocd.l3b.cc.cd` |
| Longhorn service | `10.1.1.172` |
| Longhorn UI | `https://longhorn.l3b.cc.cd` |
| Headlamp service | `10.1.1.173` |
| Headlamp UI | `https://headlamp.l3b.cc.cd` |
| Homepage portal | `https://l3b.cc.cd` |
| Pocket ID service | `10.1.1.6:1411` |
| Pocket ID counts (private) | `10.1.1.6:1412` |
| Pocket ID UI | `https://auth.l3b.cc.cd` |
| Tinyauth service | `10.1.1.6:3000` |
| Tinyauth UI | `https://login.l3b.cc.cd` |
| Beszel service | `10.1.1.7:8090` |
| Beszel UI | `https://beszel.l3b.cc.cd` |
| Grafana UI | `https://grafana.l3b.cc.cd` |
| Uptime Kuma UI | `https://status.l3b.cc.cd` |
| External Uptime Kuma UI | `https://watch.l3b.cc.cd` |
| ntfy alerts | `https://ntfy.l3b.cc.cd` |
| Immich UI | `https://photos.l3b.cc.cd` |
| Portainer UI | `https://portainer.l3b.cc.cd` |
| Docker Registry | `https://registry.l3b.cc.cd` |
| Frigate UI | `https://frigate.l3b.cc.cd` |
| Motrix Server (private) | `https://downloads.l3b.cc.cd` |
| qBittorrent (private, standalone) | `https://torrent.l3b.cc.cd` |
| RustFS S3 API | `https://s3.l3b.cc.cd` |
| RustFS Console | `https://rustfs.l3b.cc.cd` |
| Cairn S3 API (public, S3-authenticated) | `https://cairn-s3.l3b.cc.cd` |
| Cairn Console (private) | `https://cairn.l3b.cc.cd` |
| n8n UI | `https://n8n.l3b.cc.cd` |
| Nivra notes (native owner login) | `https://notes.l3b.cc.cd` |
| Separate friend Nivra (public, own onboarding) | `https://theking.l3b.cc.cd` |
| OpenViking API/MCP (private) | `https://memory.l3b.cc.cd` (`/mcp`) |
| OpenCloud files | `https://drive.l3b.cc.cd` |
| BookOrbit reading library (public, Pocket ID login) | `https://read.l3b.cc.cd` |
| Orva serverless | `https://orva.l3b.cc.cd` (`10.1.1.11:8443`) |
| Supabase Studio (private) | `https://supabase.l3b.cc.cd`, Kubernetes |
| Supabase API/MCP/PostgreSQL (private) | `https://sb.l3b.cc.cd`, `/mcp`, PostgreSQL port5432 |
| Proxmox cluster | `https://px.l3b.cc.cd` |
| Proxmox px10 | `https://px10.l3b.cc.cd` |
| Proxmox px20 | `https://px20.l3b.cc.cd` |
| Proxmox px30 | `https://px30.l3b.cc.cd` |

## Public DNS policy

Cloudflare DNS is private by default: the apex record resolves to proxy `10.1.1.3` and the wildcard CNAME follows it. Explicit public DNS-only records are exceptions, not the default. Current public application records include `photos`, `pin`, `registry`, `orva`, `ntfy`, and `watch`; `argocd` is public solely for GitHub's signed Argo CD webhook. Caddy still limits public Argo CD access to `POST /api/webhook`.

See [`talos-k8s/README.md`](talos-k8s/README.md) and [`gitops/README.md`](gitops/README.md) for operating procedures.

The identity layer is deployed. Pocket ID provides passkey authentication with the primary passkey synchronized through 1Password. Headlamp, Argo CD, Proxmox, Portainer, and OpenCloud use native OIDC. Tinyauth provides Caddy `forward_auth` for services without native OIDC; AdGuard Home, Longhorn, Homepage, Frigate, and the internal Uptime Kuma are protected this way. Most identity endpoints and applications remain restricted to the LAN and Tailscale networks; the independent `watch` dashboard uses its own password and TOTP.
