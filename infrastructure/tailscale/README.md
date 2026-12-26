# Tailscale on l3b

## Single-node enrollment — 23 December 2026

The owner authorized a fresh enrollment on the single Debian host. Tailscale
1.106.6 was installed from the official signed stable APT repository.
`tailscaled` is active and enabled. After owner sign-in, its backend reported
`Running` and the node was online with the LAN subnet in its primary routes.

The server hostname is `l3b`. It is configured to advertise the LAN
`10.1.1.0/24` with default subnet masquerading. It does not accept tailnet DNS
or other nodes' subnet routes; Debian still uses AdGuard at `10.1.1.10`.
Automatic updates are enabled. No router port forward was configured.

The server advertises exit-node routes and reports admin approval
(`ExitNodeOption: true`); the LAN subnet route remains active. Clients must
select the exit node individually.

Tailscale reported forwarding disabled because IPv6 forwarding was off despite
IPv4 forwarding being on. The host retains its existing IPv4 setting and enables
IPv6 forwarding through `/etc/sysctl.d/99-tailscale-forwarding.conf`. The
current uplink has no IPv6 default route, so IPv6 internet egress is unavailable.

The owner's DNS settings show AdGuard as the global nameserver with DNS
override enabled. No other tailnet peer was visible on the server, so
client-side DNS, private HTTPS, and access-grant behavior are not yet verified.
USB uplink failover is a separate acceptance test.

On 26 December, AdGuard and the HTTPS proxy were verified from the host
through its Tailscale IPv4 address. AdGuard answers UDP DNS there for
allowlisted clients; Caddy serves TLS on all host IPv4 addresses. The
private Caddy gate and AdGuard allowlist admit the exact enrolled owner
device IPv4 addresses. Names returned by AdGuard still point to the LAN
proxy, so normal hostname access requires the approved LAN route. The
tailnet admin DNS setting and a real off-LAN client were not tested in
this change. Pre-change listener configuration is in the protected
`/BACKUP/tailnet-listeners-20261226T175114` backup.

## Historical retirement — 2 November 2026

The owner no longer uses Tailscale. The current Debian `l3b` has no Tailscale
package, daemon or container; no uninstall or re-enrollment was needed.
Host-native WireGuard is the only current VPN. Preserve its working identities,
profiles and firewall. No remote tailnet/admin-account deletion was attempted.

Everything below is historical recovery context for the retired environment,
not an instruction to install Tailscale on this node.

## Historical deployment

Tailscale runs directly on Proxmox hosts `px10`, `px20`, and `px30` as three approved, redundant subnet routers for `10.1.1.0/24`. Devices that need to initiate tailnet connections run their own Tailscale client; `dev` is the first such guest. There is no outbound gateway VIP, Keepalived, or custom NAT service.

| Device | LAN address | Tailnet address | Role |
| --- | --- | --- | --- |
| `px10` | `10.1.1.10` | `100.100.202.88` | Subnet router |
| `px20` | `10.1.1.20` | `100.115.39.43` | Subnet router |
| `px30` | `10.1.1.30` | `100.101.22.38` | Subnet router |
| `dev` | `10.1.1.5` | `100.70.45.76` | Direct tailnet client |
| `slate` | GCP | `100.122.33.37` | External monitoring host |

All three Proxmox hosts advertise exactly `10.1.1.0/24`, use `tag:subnet-router`, and have the route approved in Tailscale. Device-key expiry is disabled for the tagged subnet routers. Tailscale's own subnet-route SNAT and netfilter integration remain enabled. The hosts and `dev` have `accept-dns=false`, `accept-routes=false`, Tailscale SSH disabled, and native auto-update enabled. `dev` advertises no subnet and uses internal AdGuard `10.1.1.2` through its ordinary network configuration. Tailscale does not manage its DNS. The Proxmox hosts also retain their ordinary internal DNS and do not learn the LAN route from another subnet router.

## Upgrade and access audit, 2026-10-29

Updated sequentially, allowing each daemon to rejoin before proceeding:

| Order | Node | Before | After |
| --- | --- | --- | --- |
| 1 | `px20` | 1.102.4 | 1.104.4 |
| 2 | `px30` | 1.102.4 | 1.104.4 |
| 3 | `px10` | 1.102.4 | 1.104.4 |
| 4 | `dev` | 1.104.2 | 1.104.4 |

All four reported `Running`, online and active afterward. Native stable-channel
update dry-run confirmed 1.104.4 was current. All three subnet advertisements,
SNAT, disabled DNS/route acceptance and native automatic updates were preserved.
`px10` was the selected subnet router at the final observation; the other two
remained available. No failover/node-shutdown test was performed.

The owner deferred additional SSH/admin access. `slate` was not upgraded because
its SSH session requires Tailscale approval. The saved admin API credential was
rejected, so no ACL, DNS or route approvals were edited. Offline iPhone/macOS
clients were not upgraded. Do not treat these as completed upgrades.

[Reachability audit](REACHABILITY-2026-10-29.md) records LAN checks and external
checks through existing Uptime Kuma on `slate`. OpenCode passed from both paths.
Argo CD's external public-DNS path returns 403, while LAN access works. Its public
address intentionally supports the webhook; clients need internal DNS over the
subnet route for the private UI. Do not make that UI public to resolve this.
The write-only metrics hostname has no read-only health route.

No service placement, routing, proxy access rules, DNS configuration or architecture
relationships changed. Existing architecture diagrams remain accurate; this was
a package upgrade and access validation, not a new topology snapshot.

### Repeat the upgrade safely

Use one host at a time, with standby subnet routers first and the current selected
router last. Run these commands locally on the selected host (through its existing
LAN SSH connection for a router):

```bash
tailscale version
sudo tailscale update --dry-run --track=stable
sudo tailscale debug prefs | jq '{CorpDNS,RouteAll,RunSSH,AdvertiseRoutes,NoSNAT,AutoUpdate}'
sudo tailscale update --yes --track=stable
systemctl is-active tailscaled
tailscale status --json | jq '{state:.BackendState,online:.Self.Online,primaryRoutes:.Self.PrimaryRoutes}'
tailscale version
```

Wait for `Running` and online before moving to the next host. A transient
`NoState` immediately after the package restart is not the final verification.
Compare the selected preferences again after upgrade. Do not run `tailscale up`
with incomplete flags or enable `accept-routes` on these same-LAN routers.
Filtered router preferences from this audit are retained locally in the root-only
`/root/tailscale-prefs-before-20261029.json`; no keys/state were exported to Git.

## Why the gateway VIP was retired

The former `10.1.1.9` Keepalived VIP attempted to route guest traffic to the tailnet through the active Proxmox host. On 2026-09-28, a targeted nft trace showed that traffic from firewall-enabled VM 100 reached NAT postrouting first on Proxmox firewall bridge `fwbr100i0`, not on `tailscale0`. The custom masquerade rule did not match; conntrack recorded an untranslated, unreplied flow. Proxmox [documents this firewall-bridge NAT interaction](https://github.com/proxmox/pve-docs/blob/master/pve-network.adoc). Rather than add conntrack-zone rules on every host for a small number of clients, the owner chose direct Tailscale clients where outbound access is needed. The VIP, Keepalived package/configuration, custom nft table/service, health-check script, and `dev`'s route via `10.1.1.9` were removed from all three hosts and `dev`. The three inbound subnet routers remain.

Do not reintroduce the old VIP route, router static route to `10.1.1.9`, or the deleted Keepalived files. The TP-Link XC220-G3v supports static routing, but no router route is needed in this design. Guests without their own Tailscale client do not initiate connections to tailnet-only addresses. The `orva` VM intentionally blocks outbound `100.64.0.0/10` and must remain isolated.

## Deployment and recovery

The host-only files retained in this repository are:

| Repository file | Host path | Purpose |
| --- | --- | --- |
| `99-tailscale.conf` | `/etc/sysctl.d/99-tailscale.conf` | IP forwarding for subnet routing |
| `tailscale-gro.service` | `/etc/systemd/system/tailscale-gro.service` | Persistent GRO performance setting |

For a replacement Proxmox host, install Tailscale from its official Debian repository, enroll using `scripts/ts.sh` and a short-lived tagged key from 1Password, apply the two host files, and enable `tailscaled` and `tailscale-gro`. Advertise `10.1.1.0/24` with `accept-dns=false`, `accept-routes=false`, Tailscale SSH disabled, and auto-update enabled. Approve the new subnet route in the Tailscale admin console. Do not reuse the revoked historical enrollment key. The tag policy is:

```json
"tagOwners": {
  "tag:subnet-router": []
}
```

On `dev` (Debian 13), Tailscale `1.102.4` was installed from the official stable APT repository and authenticated through the one-time device sign-in. Its persistent daemon is `tailscaled.service`; no route through a Proxmox host is needed. The `~/.ssh/config` alias `slate` pins `HostName 100.122.33.37`, `User root`, and `HostKeyAlias 100.122.33.37`. The IP's ED25519 host key was verified against the existing known-hosts entry before this alias was used. Do not rely on bare `slate` DNS: the LAN search suffix plus wildcard DNS sends unknown short names to the proxy.

## External monitoring on slate

`slate` is reachable over Tailscale from `dev` and reaches `10.1.1.2` through the approved subnet routers. As checked on 2026-09-28, it has `accept-dns=false`, `accept-routes=true`, and auto-update enabled. Its ordinary public DNS remains independent of AdGuard. Native ntfy and Uptime Kuma run there behind public Caddy HTTPS; see `../slate/README.md` for versions, authentication, monitors, and recovery. Exact internal DNS exceptions send only `ntfy.l3b.cc.cd` and `watch.l3b.cc.cd` to slate's public IP instead of the home wildcard.

The owner chose native services on `slate`, not Docker or a Portainer Agent. A briefly tested Docker/Agent installation on 2026-09-28 was fully removed, including its images, runtime data, and APT repository. `ctr` was never enrolled in Tailscale; the interrupted package download and temporary repository files were removed. Keep its existing Portainer installation unchanged. ntfy's iOS upstream push configuration is deployed, but mobile delivery still needs owner-side subscription and testing.

## Verification

```bash
for node in px10 px20 px30; do
  ssh "$node" 'systemctl is-active tailscaled tailscale-gro; tailscale debug prefs | jq "{CorpDNS,RouteAll,RunSSH,AdvertiseRoutes,AutoUpdate}"'
done
systemctl is-active tailscaled
sudo tailscale debug prefs | jq '{CorpDNS,RouteAll,RunSSH,AdvertiseRoutes,AutoUpdate}'
ip route get 100.122.33.37
tailscale ping slate
ssh slate 'hostname; id -un'
```

Expected: all four local Tailscale daemons active; `accept-dns` and `accept-routes` false; auto-update true; each Proxmox host advertises `10.1.1.0/24`; `dev` advertises nothing and routes `slate` via `tailscale0`. `ssh slate` reaches `root@slate`. The retired `10.1.1.9` address, Keepalived, and `tailscale_gateway` nft table must remain absent.
