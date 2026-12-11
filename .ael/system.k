import ael
import ael.impl
import ael.ref

# Boundaries follow operational responsibility, not the retired cluster layout.
ael.Component("routing") {
    title = "DNS and ingress"
    statement = "Maintain exact public DNS records and enforce access at Caddy."
    description = "Public DNS has no wildcard. A private service's DNS answer does not authorize access; the Caddy LAN/VPN source gate does. Review DNS and Caddy together when changing exposure."
}

impl.Bind(ref.component("routing")) {
    owns = [
        impl.glob("infrastructure/l3b/*dns*"),
        impl.glob("infrastructure/l3b/*network*"),
        impl.glob("infrastructure/l3b/wireguard/**"),
        impl.glob("infrastructure/pocket-id/**"),
    ]
    code = [
        impl.file("infrastructure/proxy/Caddyfile"),
        impl.file("infrastructure/l3b/verify-dns-policy.py", "Audit of public and private DNS policy"),
    ]
}

ael.Component("deployment") {
    title = "Host and stack operations"
    statement = "Operate the native host and deploy reviewed service definitions through native Docker Compose."
    description = "Preserve bind-mounted service state and verify container identity, mounts, and health during a handover. Portainer tooling is retained for recovery reference."
    forbids = [ael.Forbid(ref.component("historical")) {
        reason = "The native Debian deployment supersedes the retired cluster and must not depend on its recovery tooling."
    }]
}

impl.Bind(ref.component("deployment")) {
    code = [impl.file("infrastructure/l3b/portainer-api.py")]
    owns = [
        impl.glob("infrastructure/l3b/host/**"),
        impl.glob("infrastructure/l3b/homepage/**"),
        impl.glob("infrastructure/l3b/portainer-api.py"),
        impl.glob("infrastructure/l3b/prepare-core.py"),
        impl.glob("infrastructure/l3b/verify-core.py"),
        impl.glob("infrastructure/l3b/verify-homepage.py"),
        impl.glob("scripts/migrate-minio-to-rustfs.py"),
        impl.glob("infrastructure/portainer/**"),
    ]
}

ael.Component("agent_tooling") {
    title = "Agent runtime and integrations"
    statement = "Maintain shared tooling and preserve native agent sessions and memory integrations."
    description = "The native OpenCode handover runs outside the active serving process. Verify the replacement process and preserve the existing session and authentication state."
}

impl.Bind(ref.component("agent_tooling")) {
    code = [
        impl.file("infrastructure/l3b/complete-handover.py"),
        impl.file("infrastructure/agents/check-integrations.py", "Read-only integration checks"),
    ]
    owns = [
        impl.glob("infrastructure/agents/**"),
        impl.glob("infrastructure/browser/**"),
        impl.glob("infrastructure/openviking/**"),
        impl.glob("infrastructure/l3b/*opencode*"),
        impl.glob("infrastructure/l3b/*agent*"),
        impl.glob("infrastructure/l3b/*hermes*"),
        impl.glob("infrastructure/l3b/*handover*"),
        impl.glob("infrastructure/l3b/*memory*"),
    ]
}

ael.Component("media") {
    title = "Media ingestion and playback"
    statement = "Keep reviewed media publication separate from staging and operate the library and playback services."
    description = "Publication requires verified release metadata and artwork. Duplicate removal requires file hash or fingerprint evidence."
}

impl.Bind(ref.component("media")) {
    owns = [
        impl.glob("infrastructure/jellyfin/**"),
        impl.glob("infrastructure/arr/**"),
    ]
}

ael.Component("applications") {
    title = "Application integrations"
    statement = "Maintain service-specific tooling for the active applications."
}

impl.Bind(ref.component("applications")) {
    owns = [
        impl.glob("infrastructure/asr/**"),
        impl.glob("infrastructure/homeassistant/**"),
        impl.glob("infrastructure/slate/**"),
        impl.glob("infrastructure/nivra/**"),
        impl.glob("infrastructure/nivra-theking/**"),
        impl.glob("infrastructure/orva/**"),
        impl.glob("infrastructure/mdx/**"),
        impl.glob("infrastructure/anchor/**"),
        impl.glob("infrastructure/desktop/**"),
    ]
}

ael.Component("historical") {
    title = "Retired platform and recovery"
    statement = "Preserve historical recovery tooling without treating it as the current deployment source."
}

impl.Bind(ref.component("historical")) {
    owns = [
        impl.glob("infrastructure/supabase/**"),
        impl.glob("infrastructure/retirement/**"),
        impl.glob("infrastructure/proxmox/**"),
        impl.glob("infrastructure/omni/**"),
        impl.glob("gitops/**"),
    ]
}

ael.Component("architecture") {
    title = "Architecture publication"
    statement = "Build and verify share-safe architecture artifacts from the tracked inventory."
}

impl.Bind(ref.component("architecture")) {
    code = [
        impl.file("docs/architecture/build.mjs"),
        impl.file("docs/architecture/excalidraw-build.mjs"),
        impl.file(".github/workflows/architecture.yml"),
    ]
}
