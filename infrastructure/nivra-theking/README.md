# Nivra: The King

Separate friend-owned instance deployed 2026-10-19. This is not a second account
inside the owner's Nivra and does not share its data, settings or credentials.

## Current operations

The King runs as the native Compose `theking` stack at
`/srv/compose/theking/docker-compose.yaml`, with
[`theking.compose.yaml`](../l3b/theking.compose.yaml) as the repository
reference. Its container is `theking` and the data bind is
`/data/apps/nivra-theking:/data`. It follows `ghcr.io/harsh-2002/nivra:latest`;
Watchtower checks daily at 04:00 IST. For an attended update, use
[`scripts/stack`](../../scripts/stack) and the
[native Compose runbook](../compose/README.md). Verify the published digest and
save this instance's own cold data and rollback image before recreating it.

The King runs the [reminder enrollment reissue of Nivra v2026.12.26](https://github.com/Harsh-2002/Nivra/releases/tag/v2026.12.26)
at revision `c231705`, with the published digest
`sha256:a88828254b3a33775638215b18eaac0948f58eebba5a990892751af950b263b0`.
HTTPS health and unauthenticated denial on Books, Pages, MCP and notification
subscriptions passed. The immediate pre-deploy archive and matching Compose
file were verified in `/BACKUP/theking-release-BpTpDn1l/predeploy-0Lsb9jGC`;
restore them with the previous `a14c723` image if needed. Compose remains on
`latest`. Authenticated owner sign-in and physical-device delivery were not tested.

The previous reissue ran revision `a14c723`, with the then-published digest
`sha256:8f40f7725377749cbbb9d41fb047f2348d1b7e54f41e003020fe0026ad2f67a9`.
HTTPS health and unauthenticated denial on Notes, Books, Pages and MCP passed.
Independent stopped-writer archives were verified under
`/BACKUP/theking-release-DZkJeszc`. Restore the archive and Compose file in
`predeploy-H7BscbW5` with the prior
`sha256:682e5ec463d2aa2c94e24f0e29ce9bf820ddfa60df05a22697df19749117723e`
image if rollback is needed. The live Compose image reference remains `latest`.
Authenticated owner sign-in was not exercised.

The first 26 December rollout upgraded The King from `v2026.10.16` to
`v2026.12.26` revision `a1b2096`, then published with digest
`sha256:682e5ec463d2aa2c94e24f0e29ce9bf820ddfa60df05a22697df19749117723e`.
The stopped-writer data archive, previous Compose file and previous image
archive are retained under `/BACKUP/theking-release-T86Gkz1j`; the archive and
image checksums were verified.

## October 2026 deployment record

| Item | Value |
| --- | --- |
| Public URL | https://theking.l3b.cc.cd |
| Host | CTR 10.1.1.4 |
| Portainer stack | nivra-theking, ID159, endpoint2 |
| Container | nivra-theking |
| Origin listener | 10.1.1.4:3021 to container3000 |
| Persistent data | /data/apps/nivra-theking mounted at /data |
| Image | ghcr.io/harsh-2002/nivra:latest |
| Observed release | v2026.10.16, commit8a761e2 |

The l3b Caddy public handler forwards the hostname to `theking:3000` without
Tinyauth or a private-source gate. Native Nivra authentication protects private
content and MCP. Cloudflare DNS-only A record is the household WAN address
`150.129.31.154`; internal DNS resolves through the wildcard to Caddy `10.1.1.10`.
The raw application port remains internal; no new router forwarding was added.

The separate data directory is populated. Current account/onboarding state has
not been verified; earlier claims that the instance was unclaimed were not
substantiated. Preserve all existing data; its user handles onboarding.

## Friend performs onboarding

The owner explicitly requested **no account creation**. No owner email, username,
password, recovery code, API key, agent configuration or Homepage entry was made.
The friend completes the standard wizard at the public URL and chooses their
identifier, authentication and encryption. Encryption is deliberately not forced
off by the deployment; it defaults on unless the friend chooses otherwise.

**An unclaimed public installation can be claimed by its first visitor.** The
friend should complete onboarding promptly and retain their recovery code.
Do not initialize an owner or read private content on their behalf. Public signup
is disabled after the one-owner setup. Preserve the generated installation data
and keys after onboarding; never copy the primary Nivra's directory over this one.

## Deployment and verification

Source: docker-compose.yaml. Creation is through the existing Portainer API:

```bash
python3 infrastructure/nivra-theking/deploy.py
```

The helper resolves the existing Portainer operator credential through HomeLab
1Password without printing it, refuses existing stack/data targets, creates an
independent UID/GID1000 data directory and deploys only the new stack. It waits
for healthy status, tolerating Docker's brief container-not-yet-created404 after
Portainer's asynchronous stack response. It does not pull/recreate the original
Nivra, onboard a user or change DNS/proxy automatically.

Checks performed: Portainer stack159 healthy; correct independent RW bind mount
and unprivileged UID1000; private raw port3021; existing notes container healthy
and untouched; Caddy config validation and graceful reload; recursive public DNS
returns WAN IP; valid HTTPS and health200 through that IP; browser displays setup
step1 with name/identifier fields; status reports setup required and no owner;
notes/system APIs and MCP initialize401 without authentication. No signup or
login was submitted. The database is intentionally not opened/created before
onboarding chooses encryption, so an empty directory at this stage is normal.

WAN-address testing was from inside home, not an independent off-network probe.
Authenticated operations, persisted notes and recovery remain untested until the
friend creates their account. No false claim of full post-onboarding acceptance.

This Portainer helper is historical and create-only. Use the native Compose
procedure above for upgrades. Do not use the primary instance's upgrade helper
for this separate stack.

Official release instructions:
https://github.com/Harsh-2002/Nivra/tree/v2026.10.16
