# Watchtower (enabled)

On 11 December 2026 the owner re-enabled automatic updates. The native
`/srv/compose/watchtower/docker-compose.yaml` runs `nickfedor/watchtower:latest`
(1.25.0) daily at **04:00 IST** with cleanup. Containers labelled
`com.centurylinklabs.watchtower.enable: "false"` (databases, Meilisearch) and
digest-pinned images are skipped; self-hosted projects are updated by their
own deploy workflow.

The 04:30 IST OpenCode report (see the [host runbook](../l3b/host/README.md#nightly-maintenance))
still lists what remains outdated, including pinned images, for manual upgrade
through the [native Compose runbook](../compose/README.md).
