# n8n

Native Compose stack `n8n` owns n8n, PostgreSQL, the SearXNG web-search backend, and the three-service n8n Sandbox deployment. The [l3b Compose reference](../l3b/n8n.compose.yaml) omits live secrets, which are supplied through protected runtime files.

## Internal endpoints

| Consumer | Endpoint |
| --- | --- |
| Browser through Caddy | `https://n8n.l3b.cc.cd` |
| n8n to SearXNG | `http://searxng:8080` |
| n8n to Sandbox API | `http://sandbox-api:8080` |
| Sandbox API to runner control | `sandbox-runner-1:9091` (mTLS, `l3b` network) |

SearXNG and both long-running sandbox services publish no host ports. Their
container names are `searxng`, `sandbox-api`, and `sandbox-runner`. The runner's
internal Compose service name is `sandbox-runner-1`, which is part of the mTLS
certificate layout. SearXNG serves JSON for n8n Assistant. PostgreSQL is on the
internal `n8n` network; the sandbox and search components retain their `l3b`
connections. The one-shot `sandbox-certs` service runs without networking.

The sandbox secrets live in protected root-owned files under `/data/apps/n8n-sandbox`: `api.env`, `runner.env`, and `n8n.env`. They are mode `0600`, sourced from the concealed fields of the existing `HomeLab` item `n8n Sandbox`, and expanded by `infrastructure/l3b/portainer-api.py` into the Stack environment on deploy. Never commit their values.

On 11 December 2026, the stack moved to n8n `3.5.6` (`latest`), PostgreSQL
`18.7` (`18-alpine`), and SearXNG `2026.12.11-810901eb5` (`latest`).
The sandbox API, runner, and one-shot certificate initializer image tags
are pinned to `1.19.0` in the l3b reference. The runner's separate workload
image remains `1.4.0`, as configured live. The parameterized service reference
uses `N8N_SANDBOX_VERSION` for the API, initializer, and runner and
`N8N_SANDBOX_WORKLOAD_VERSION` for the workload image.

The sandbox runner admits at most four concurrent sandboxes. Each defaults to 512 MB RAM, one CPU, and 256 processes. Idle sandboxes stop after 30 minutes and are deleted after 24 hours. The API persists its SQLite state at `/data/apps/n8n-sandbox/api`, and the stack-managed `n8n_sandbox-tls` volume holds its mTLS material. The certificate bootstrap is idempotent and keeps existing PEMs. Per-sandbox disk quota is not enabled because the nested Docker quota pool needs a loop device that `ctr` does not expose.

## Validation

```bash
sudo docker exec n8n wget -qO- http://sandbox-api:8080/healthz
sudo docker exec n8n wget -qO- "http://searxng:8080/search?q=n8n&format=json"
sudo docker ps --filter label=com.docker.compose.project=n8n
sudo docker inspect sandbox-api sandbox-runner --format '{{.Name}} {{.State.Health.Status}}'
```

The first command must return `{"status":"ok"}`. The search response must be valid JSON with a `results` array. A vault-authenticated test creates an ephemeral sandbox, executes `printf sandbox-ok`, and deletes it with HTTP 204; the sandbox API logs `runner_healthy:true` on creation. This validates n8n-network DNS, API authentication, mTLS, the runner, and nested execution.

References: [n8n Assistant web search](https://docs.n8n.io/deploy/host-n8n/configure-n8n/set-up-n8n-assistant/#enable-web-search) and [official Compose guide](https://docs.n8n.io/deploy/host-n8n/install-options/install-using-docker-compose/).
