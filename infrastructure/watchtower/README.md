# Watchtower (enabled)

On 11 December 2026 the owner re-enabled automatic updates. The native
`/srv/compose/watchtower/docker-compose.yaml` runs `nickfedor/watchtower:latest`
(1.25.0) daily at **04:00 IST** with cleanup. Containers labelled
`com.centurylinklabs.watchtower.enable: "false"` (databases, Meilisearch) and
digest-pinned images are skipped; self-hosted projects are updated by their
own deploy workflow.

Digest-pinned images are not moved by Watchtower; upgrade them by hand through the
[native Compose runbook](../compose/README.md).
