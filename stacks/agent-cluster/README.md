# Agent Cluster

Rootless k3s agent stack on `tinkerpad`. Helm release `agent-cluster` in namespace `agents` is the
source of truth; the flat files in `k8s/` are mirrors for reference.

## Runtime layout

- `chief` — Hermes v1.0.5 gateway (Telegram + Webapp + API server), default profile titled **Chief**.
  Holds the Webapp connection registry (`/opt/data/gateway-connections.json`), controller token and
  the Telegram bot. No Composio config/tokens.
- `controller` — dispatch/todo/audit/approvals HTTP API on `:8080`; `agentctl` on chief talks to it.
- `manager` — own pod + PVC, Claude Haiku, **sole Composio holder** (Gmail/Calendar), no terminal/file/web.
- `planner` / `researcher` — own pods + PVCs, GLM-5.3, read-only GitHub + Notion MCP (plus web),
  no terminal/file/code-exec.
- `sentinel` — watches controller audit and reports dispatch bursts to approvals.
- Host `magnitude.service` — Qwen3.5 4B Q4_K_M on the Radeon Vulkan iGPU, exposed to k3s at
  `magnitude.agents.svc.cluster.local:10100` (host `172.17.0.1`, stable Docker bridge).
  `magnitude-fallback-watch.service` auto-switches chief between OpenCode Go and local Magnitude.

## Multi-agent app visibility (Bot Mode)

Each worker is a full Hermes gateway, not just a task wrapper:

- Webapp listener on `:9120` (in-cluster bind; session-token auth via `HERMES_DASHBOARD_SESSION_TOKEN`,
  plus basic auth over the tailnet path for direct Mobile/Webapp use). Public URL is
  `https://tinkerpad.taildfe236.ts.net/<role>` behind the host path router.
- API server on `127.0.0.1:8642` (loopback only), used by the controller sidecar and RoomLink TLS proxy.
- `worker-http` sidecar (`src/worker-sidecar.py`):
  - `:8080` `/health` + `/run` — controller dispatch path; calls the pod's local API server.
  - `:8443` HTTPS reverse proxy — cross-machine Bot Mode RoomLink (`https://<role>.agents.svc.cluster.local:8443`)
    to the local API server, using the cluster-local TLS secret.
- Profile metadata (`profile.yaml`) gives each worker a title/description:
  display names **Manager**, **Planner**, **Researcher**.
- Chief's shared connection registry (webapp `gateway-connections.json`) has remote entries for
  `manager`, `planner`, `researcher` (`authMode: token`) with phone-reachable URLs
  `https://tinkerpad.taildfe236.ts.net/<role>`.
- Host `agent-cluster-web-router.service` listens on `127.0.0.1:9120` (behind Tailscale Serve) and
  routes `/manager`, `/planner`, `/researcher` to host port-forwards of the worker Webapps
  (`worker-web-forward-*.service` on 9131-9133), adding `X-Forwarded-Prefix` and stripping the
  prefix; root `/` goes to Chief via `chief-web-forward.service` on 9121. Workers also carry the
  same dashboard basic-auth username/password hash as Chief so the Mobile app can add them as
  self-hosted machines directly.
- Group chats owned by a gateway dispatch remote members over RoomLink HTTPS (`:8443`), so each
  member's turn runs in its own pod with its own config, secrets, tools and PVC. Workers keep
  `approvals.mode: manual` (required for remote room execution).

NetworkPolicy ingress is restricted to:
- chief → controller `:8080`
- controller → workers `:8080`
- chief → workers `:9120` (Webapp relay)
- agent pods → workers `:8443` (RoomLink; chief is excluded from default-deny ingress so is reachable too)

## Secrets / host files (not committed)

- `~/.config/agent-cluster/worker-runtime.env` — per-worker `API_SERVER_KEY` and
  `HERMES_DASHBOARD_SESSION_TOKEN`; used to create the `manager-runtime`, `planner-runtime`,
  `researcher-runtime` Kubernetes secrets.
- `~/.config/agent-cluster/tls/` — local CA + server cert/key with SANs for chief/manager/planner/
  researcher service DNS names. Installed into ConfigMap `hermes-roomlink-ca` and Secret
  `hermes-roomlink-tls`. All agent pods trust it via `SSL_CERT_FILE=/etc/hermes-tls/ca.crt`.
- `~/.config/agent-cluster/github.env` — GitHub token for the `github-env` secret.
- `~/.config/agent-cluster/magnitude.env` — Magnitude API key + base URL.
- Secrets in namespace `agents`: `hermes-env`, `github-env`, `controller-auth`,
  `magnitude-env`, `manager-runtime`, `planner-runtime`, `researcher-runtime`, `hermes-roomlink-tls`.

To rotate worker dashboard tokens: update `worker-runtime.env`, re-create each `*-runtime` secret,
then update the matching remote connection token in chief's `gateway-connections.json` (or re-run the
store save) and restart the worker gateway.

## Deploy / verify

```bash
export KUBECONFIG="$HOME/.kube/k3s.yaml"
export PATH="$HOME/.local/bin:$PATH"
helm upgrade agent-cluster ~/.dotfiles/stacks/agent-cluster/chart/agent-cluster \
  -n agents --force-conflicts --timeout 5m
kubectl -n agents get pods -o wide
systemctl --user restart chief-web-forward.service

# worker health from chief
P=$(kubectl -n agents get pod -l app=chief -o jsonpath='{.items[0].metadata.name}')
kubectl -n agents exec "$P" -c chief -- \
  curl -s --cacert /etc/hermes-tls/ca.crt \
  https://manager.agents.svc.cluster.local:8443/health
```

If a worker is rebuilt/its PVC is lost, rewrite `/opt/data/config.yaml` (`webapp` 0.0.0.0:9120,
`platforms.api_server` 127.0.0.1:8642, `platform_toolsets` for `cli` + `api_server`,
`HERMES_ROOM_LINK_URL` env) and `/opt/data/profile.yaml`; the Helm deployment supplies the gateway
and sidecar.

## Known gaps

- Notion MCP token files on planner/researcher are empty (`notion.json` 0 bytes), so Notion is parked
  until `hermes -p ... mcp login notion` is redone; GitHub read-only MCP works.
- Coder pods (OpenCode + mise local image) and hard approval gates for manager external writes are
  still pending from the wider setup.
