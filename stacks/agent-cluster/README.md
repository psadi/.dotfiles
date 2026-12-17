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
- **Mobile app visibility**: the mobile client only lists Chief's local `/api/profiles`, so Chief's
  gateway serves three local bridge profiles (`/opt/data/profiles/{manager,planner,researcher}`) with
  `gateway.multiplex_profiles: true`. Each bridge profile is tool-less (`platform_toolsets: []` plus
  `agent.disabled_toolsets: [mobile_device]`) and uses a `custom:<role>-worker` provider pointing at
  that worker pod's TLS RoomLink API (`https://<role>.agents.svc.cluster.local:8443/v1`). The
  worker's own Hermes agent executes the turn with its own model, SOUL, toolsets, MCP, memory and
  credentials in its own pod. Chief stores only the worker API client keys, not Composio/GitHub/Notion
  tokens.
- Chief's shared connection registry no longer lists workers as remote machines (the mobile client
  ignores it and local profiles would otherwise duplicate the roster).
- Host `agent-cluster-web-router.service` still listens on `127.0.0.1:9120` behind Tailscale Serve,
  routing root `/` to Chief (`chief-web-forward.service` on 9121) and `/manager`, `/planner`,
  `/researcher` to the worker Webapps (`worker-web-forward-*.service` on 9131-9133) with
  `X-Forwarded-Prefix` for direct Webapp/browser access. Workers carry the same dashboard basic-auth
  username/password hash as Chief for that direct access path.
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

The bridge profiles live on Chief's PVC and are not in Git. Each has `config.yaml`, `.env`
(`<ROLE>_WORKER_API_KEY` + outer `API_SERVER_KEY`), `SOUL.md`, and `profile.yaml` (display/bot title);
Chief's `config.yaml` has `gateway.multiplex_profiles: true`.

## Known gaps

- Notion MCP token files on planner/researcher are empty (`notion.json` 0 bytes), so Notion is parked
  until `hermes -p ... mcp login notion` is redone; GitHub read-only MCP works.
- Coder pods (OpenCode + mise local image) and hard approval gates for manager external writes are
  still pending from the wider setup.
