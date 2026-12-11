# Watchtower (disabled)

On 11 December 2026 the owner switched Docker to **update reports only**.
The native `/srv/compose/watchtower/docker-compose.yaml` sets
`deploy.replicas: 0`, and the previous Watchtower container was stopped and
removed. Normal Compose reconciliation keeps it disabled. Do not scale it back
up without the owner's approval.

OpenCode now sends a read-only registry update report at 04:30 IST; see the
[host runbook](../l3b/host/README.md#nightly-maintenance). Approved Docker
upgrades follow the [native Compose runbook](../compose/README.md).
