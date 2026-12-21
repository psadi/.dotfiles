# Hermes Cluster

Rootless k3s Hermes stack on `tinkerpad`. Helm release `hermes` in namespace `hermes` is the
source of truth; the flat files in `k8s/` are mirrors for reference.

## Runtime layout

- `chief` — headless Hermes v1.0.5 gateway (Telegram + Webapp + API server + hosted rooms + push + approval cards). Its tool-less default profile relays to the Secretary worker and is displayed as **Secretary**; `manager` bridge profile relays to the Manager worker; `coder` relays to Coder. Holds the Webapp connection registry (`/opt/data/gateway-connections.json`), controller token and Telegram bot. No Composio config/tokens.
- `controller` — always-on **controller + scale-to-zero runner** (`src/controller-server.py`) on `:8080`: approvals/todos/audit/dispatch API plus `/runner/<role>/...` proxy. On a request it scales the target worker deployment `0→1`, waits for real Hermes `/health` over worker TLS `:8443`, proxies the request, tracks in-flight calls, and scales the deployment back to `0` after `RUNNER_IDLE_SECONDS` (default `600`) with no active request and no pending approval for that role. `RUNNER_WARM_ROLES` (comma-separated role names, default empty) keeps named roles at `1` and out of idle scale-down, e.g. `secretary`; all workers stay scale-to-zero by default. A namespaced ServiceAccount `agent-runner` can only `get/patch/update` deployments `secretary`, `manager`, `coder`. The reaper also adopts workers started outside the runner (for example by backup) so they return to zero after the normal idle grace period.
- `secretary` worker pod (scales to `0` when idle) — role **Secretary**: own PVC, Claude Haiku fallback `gpt-5.6-luna`, **sole Composio holder** limited to Gmail + Calendar + todos (`todo` toolset), plus read-only `web` search/fetch for user-requested lookups; no terminal/file/GitHub; all external writes approval-gated. Displayed as **Secretary** through Chief's tool-less default profile relay.
- `manager` worker pod (scales to `0` when idle) — role **Manager**: own PVC, GLM-5.3 fallback `deepseek-v4.1-flash`, read-only GitHub MCP + web + todo/memory/skills; project planning, research, Coder oversight, no terminal or private mail. Displayed as **Manager** through Chief's `manager` bridge profile.
- `coder` worker pod (scales to `0` when idle) — own PVCs (`coder-data`, `coder-workspaces` at `/workspace`), local image
  `local/agent-coder:0.2` (Hermes base + OpenCode CLI + mise + gh + git), DeepSeek v4.1-flash,
  terminal/file/skills/todo/web toolsets limited to `/workspace` (`HERMES_WRITE_SAFE_ROOT=/workspace:/opt/data`
  so `write_file`/`patch` can edit repos as well as scratch); GitHub push/create/API mutations
  hard-gated by approval hook. Service exposes `:8080`, `:9120`, `:8443`.

## Multi-agent app visibility (Bot Mode)

Each worker is a full Hermes gateway, not just a task wrapper:

- Webapp listener on `:9120` (in-cluster bind; session-token auth via `HERMES_DASHBOARD_SESSION_TOKEN`,
  plus basic auth over the tailnet path for direct Mobile/Webapp use). Public URL is
  `https://tinkerpad.taildfe236.ts.net/<role>` behind the host path router.
- API server on `127.0.0.1:8642` (loopback only), used by the controller sidecar and RoomLink TLS proxy.
- `worker-http` sidecar (`src/worker-sidecar.py`):
  - `:8080` `/health` + `/run` — controller dispatch path; `/health` probes the pod's real Hermes `/health` (returns 503 until the gateway is ready) and backs the Kubernetes startup/readiness probes.
  - `:8443` HTTPS reverse proxy — cross-machine Bot Mode RoomLink (`https://<role>.hermes.svc.cluster.local:8443`) to the local API server, using the cluster-local TLS secret; request timeout is 900s to cover cold starts and approval waits.
- Profile metadata (`profile.yaml`) gives each worker a title/description:
  display names **Secretary**, **Manager**, **Coder**.
- **Mobile app visibility**: the mobile client only lists Chief's local `/api/profiles`, so Chief's
  gateway serves bridge profiles (`/opt/data/profiles/{manager,coder}`) plus the default Secretary relay; the mobile app roster is **Secretary, Manager, Coder**
  with `gateway.multiplex_profiles: true`. Chief's profiles stay registered/running locally even when all workers are scaled to `0`, so all three bots remain visible in the app. Each bridge profile is tool-less (`platform_toolsets: []` for its surfaces plus `agent.disabled_toolsets: [mobile_device]`) and uses a `custom:<role>-worker` provider pointing at the always-on controller runner. Each config pins both `model.context_length: 256000` and `model.base_url` so Hermes's boot-time context warm-up resolves from config without probing (and waking) a sleeping worker:
  - Secretary (default): `http://controller:8080/runner/secretary/v1`
  - Manager (`manager` profile): `http://controller:8080/runner/manager/v1`
  - Coder (`coder` profile): `http://controller:8080/runner/coder/v1`

  Messaging one bot wakes only that role's worker; the other two deployments stay at `0` until they receive a request. The worker's own Hermes agent executes the turn with its own model, SOUL, toolsets, MCP, memory and credentials in its own pod. Chief stores only the worker API client keys, not Composio/GitHub/Notion tokens.
- Chief's shared connection registry lists only `local`; remote entries caused duplicate rosters in
  Webapp/Desktop and are not used by the mobile client.
- Host `hermes-web-router.service` still listens on `127.0.0.1:9120` behind Tailscale Serve,
  routing root `/` to Chief (`hermes-web-forward-chief.service` on 9121) and `/secretary`, `/manager`,
  `/coder` to the worker Webapps (`hermes-web-forward-*.service` on 9131-9134) with
  `X-Forwarded-Prefix` for direct Webapp/browser access. Workers carry the same dashboard basic-auth
  username/password hash as Chief for that direct access path; a scaled-down worker's direct Webapp path responds once that worker is woken by a chat/group request.
- Group chats use Chief's local bridge profiles, which call their own runner provider URLs, so each
  member's turn wakes and runs in its own pod with its own config, secrets, tools and PVC. RoomLink
  HTTPS (`:8443`) remains for cross-machine Bot Mode calls. Workers keep
  `approvals.mode: manual` (required for remote room execution). Hosted-room member turns run
  sequentially in roster order, but order no longer controls whether the user is left in the dark:
  Chief runs the `manager-overseer` plugin (`src/manager-overseer`, installed at
  `/opt/data/plugins/manager-overseer` and enabled in Chief's `config.yaml`). Whenever a room has
  Manager and at least one other bot, it appends only meaningful Manager messages: no acknowledgement
  for quick replies, one acknowledgement only after work has been running longer than
  `HERMES_MANAGER_OVERSEER_ACK_DELAY` (default 60s), and a final `Action needed from you:` summary only
  when the settled discussion actually has pending approvals or asks (no "Done" no-op messages); no
  acknowledgement is posted after a member has already delivered a real reply. No periodic "still working" heartbeats. These are display-only `message.member` events (not referenced
  by `turn.settled`), so the apps render them as Manager messages while the Discussion planner
  ignores them and continues scheduling normally.
- Unused bundled channel plugins are disabled on Chief and workers (`platforms/whatsapp`,
  `platforms/whatsapp_cloud`, `platforms/google_chat`, `qqbot`, `weixin`) so those entries do not
  appear in the Channels UI; only Telegram + the Hermes Mobile connector are configured.

NetworkPolicy ingress is restricted to:
- chief, secretary, coder → controller `:8080` (dispatch + approval requests + runner proxy)
- controller → workers `:8080` and `:8443` (dispatch + real readiness health + runner proxy)
- chief → workers `:9120` (Webapp relay)
- agent pods → workers `:8443` (RoomLink; chief is excluded from default-deny ingress so is reachable too)

## Approval gate

- Controller approvals API (`/approvals`, `/approvals/request`, `/approvals/<id>/approve|deny`) stores
  fingerprinted, one-time approvals; `agentctl approvals|approve <id>|deny <id>` is the human UI.
- Secretary (`secretary` pod) runs a fail-closed `pre_tool_call` hook on `tool_call|mcp__composio__.*`: read-only Gmail/Calendar actions pass; non-Gmail/Calendar Composio apps and remote bash/workbench/proxy/`read_resource`/`list_resources` are policy-blocked with `BLOCKED_POLICY` without creating an approval request; Gmail/Calendar writes are blocked with `APPROVAL_REQUIRED #<id>` until approved (consumed once). Secretary has no GitHub/web/coding tools. Manager has read-only GitHub MCP + web; large GitHub Actions logs are delegated to Coder (`gh api .../actions/jobs/<job_id>/logs` in its own pod).
- **Interactive approvals in the app:** Secretary/Coder hooks wait (up to
  `APPROVAL_WAIT_SECONDS`, default 180s; hook config timeout 220s) for decisions instead of
  immediately ending the turn. Chief's `manager-overseer` plugin exposes pending controller
  approvals as native room approval cards (`Allow once` / `Deny`) in `driver_status.pending_actions`,
  mapping clicks on `groups.approve` to the controller approve/deny endpoints. It also patches
  `approval.gate` to inject matching controller approvals into active direct-chat sessions as native
  approval requests and resolve card choices through the controller (Secretary default profile,
  `manager`, `coder`). The controller token is readable at
  `/opt/data/plugin-data/manager-overseer/controller.token`. Clicking Allow on an idle-room approval
  also starts a Coder turn to retry the gated command. Short chat replies (`yes`/`no`, `approve #9`/`deny #9`)
  work as a fallback; `agentctl` remains an outside-chat fallback.
- Coder's Chief bridge profile sets `model.streaming: false` for the worker API call, so the
  worker's API server enters Hermes `unattended_mode: deny` and blocks flagged terminal commands
  immediately instead of trying to send an approval prompt that no client can answer (which would
  otherwise hold the turn for the 300s timeout).
- Coder pod runs a fail-closed `pre_tool_call` hook on terminal commands that need authorization:
  `gh repo create/delete/edit`, `gh pr merge/close/reopen/edit`, `gh release create/delete/edit`,
  `gh api` writes, `git send-email`, and `git push` to `main`/`master`, tags/version tags, or
  `--all/--mirror/--tags`. Routine feature-branch pushes and `gh pr create` pass without approval;
  merges and releases still require explicit Allow once / Deny approval (or chat yes/no), consumed once.
- Hooks read the controller token from the mounted `controller-auth` secret at
  `/etc/controller-auth/AGENT_TOKEN`; controller pod is NetworkPolicy-accessible from secretary/coder.
- **Token controls / learning:** all configs set `auxiliary.title_generation.model_upgrade_enabled: false`
  (keep instant derived titles, no extra title LLM call). Chief root and bridge profiles keep
  `auxiliary.background_review.enabled: false` so they don't duplicate reviews; worker PVC configs
  enable background review routed to discounted models different from the worker's main model
  (Secretary/Manager → `opencode-go/deepseek-v4.1-flash`; Coder → `opencode-go/glm-5.3`) with
  `max_input_tokens: 50000`. A routed review uses Hermes's compact history digest instead of replaying
  the full context, and the input budget bounds the review loop; tool search deferral keeps non-core
  schemas out of the normal prompt.

## Secrets / host files (not committed)

- `~/.config/hermes/worker-runtime.env` — per-worker `API_SERVER_KEY` and
  `HERMES_DASHBOARD_SESSION_TOKEN`; used to create the `secretary-runtime` (Secretary),
  `manager-runtime` (Manager), `coder-runtime` Kubernetes secrets.
- `~/.config/hermes/tls/` — local CA + server cert/key with SANs for `chief`, `secretary`,
  `manager`, and `coder` service DNS names in namespace `hermes`.
  Installed into ConfigMap `hermes-roomlink-ca` and Secret `hermes-roomlink-tls`. All agent pods trust it via `SSL_CERT_FILE=/etc/hermes-tls/ca.crt`.
- `~/.config/hermes/github.env` — GitHub token for the `github-env` secret.
- `~/.config/hermes/backup-gpg-public.asc`, `backup-gpg-recipient`, and `gnupg/` — public-only
  GPG keyring/fingerprint used by the daily encrypted backup; `backup-private-key.asc` and
  `backup-passphrase` are the passphrase-protected recovery key material — copy both off-host now;
  without them encrypted backups cannot be restored after host loss.
- Secrets in namespace `hermes`: `hermes-env`, `github-env`, `controller-auth`,
  `secretary-runtime`, `manager-runtime`, `coder-runtime`,
  `hermes-roomlink-tls`.
- k9s/`kubectl` use the merged `~/.kube/config`: context `tinkerpad-rootless` (from `~/.kube/k3s.yaml`)
  is current; the previous `kiri` entry is preserved; backup at `~/.kube/config.pre-agent-cluster.bak`.

To rotate worker dashboard tokens: update `worker-runtime.env`, re-create each `*-runtime` secret,
then update the matching remote connection token in chief's `gateway-connections.json` (or re-run the
store save) and restart the worker gateway.

## Deploy / verify

```bash
export KUBECONFIG="$HOME/.kube/k3s.yaml"
export PATH="$HOME/.local/bin:$PATH"
helm upgrade hermes ~/.dotfiles/stacks/hermes/chart/hermes \
  -n hermes --force-conflicts --timeout 5m
kubectl -n hermes get pods -o wide
systemctl --user restart hermes-web-forward-chief.service hermes-web-router.service

# deployments: chief/controller stay 1, workers should be 0 when idle
kubectl -n hermes get deploy -o custom-columns=NAME:.metadata.name,DESIRED:.spec.replicas,READY:.status.readyReplicas

# runner state plus live per-role replica counts
P=$(kubectl -n hermes get pod -l app=chief -o jsonpath='{.items[0].metadata.name}')
kubectl -n hermes exec "$P" -c chief -- curl -s http://controller:8080/runner/status

# messaging one bot wakes only its worker deployment. To probe a worker directly, wake it first
# (message the bot or scale the deployment to 1), then check real Hermes health from Chief:
kubectl -n hermes exec "$P" -c chief -- \
  curl -s --cacert /etc/hermes-tls/ca.crt \
  https://secretary.hermes.svc.cluster.local:8443/health

# k9s / kubectl use merged kubeconfig directly (context tinkerpad-rootless)
k9s
```

Coder image rebuild/import (local-only, no registry):

```bash
docker build -t local/agent-coder:0.2 ~/.dotfiles/stacks/hermes/coder
docker save local/agent-coder:0.2 | ~/.local/bin/k3s ctr \
  --address /run/user/1000/k3s/containerd/containerd.sock -n k8s.io images import -
```

Backups: `~/.dotfiles/stacks/hermes/src/hermes-backup` streams tar.gz copies of every
PVC and encrypts each with the backup GPG public key, writing `~/hermes-cluster-backups/<timestamp>/<label>.tar.gz.gpg`
(no plaintext tar is kept). When a worker is scaled to `0`, the script scales its deployment to `1`,
waits for pod `Ready` (real Hermes `/health` via the sidecar), copies the PVC, and lets the
controller/runner adopt the worker and return it to `0` after the normal idle grace period. Archives
older than 14 days are pruned automatically. To restore, decrypt into a temporary GNUPGHOME containing
`backup-private-key.asc` with `--pinentry-mode loopback --passphrase-file ~/.config/hermes/backup-passphrase`,
e.g. `gpg --homedir <tmp> --batch --pinentry-mode loopback --passphrase-file ~/.config/hermes/backup-passphrase --decrypt controller-data.tar.gz.gpg | tar tzf -`,
then scale the owning deployment down and untar into the mounted PVC directory / recreate the pod.
Install/enable the daily 03:30 timer:

```bash
cp ~/.dotfiles/stacks/hermes/units/hermes-backup.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hermes-backup.timer
```

Worker restart cleanup: `worker-http` runs a background watcher (`worker-sidecar.py` with
`CLEANUP_INTERRUPTED_SESSIONS=1`) that, on pod start or gateway pid change, discovers sessions with
`unknown` admissions and clears them via the worker's fenced RPC — cancel queued retries first, then
resolve unknown as interrupted. The script is `/opt/worker/cleanup.py` (from `worker-startup-cleanup.py`).

Manager overseer polling: `HERMES_MANAGER_OVERSEER_POLL` defaults to 5s (2s minimum for snappy
acks/cards, 30s maximum practical before responses/cards feel stale). Polling is required because
Hermes hosted rooms expose no push hook for room-log changes or controller approval state.

If a worker is rebuilt/its PVC is lost, rewrite `/opt/data/config.yaml` (`webapp` 0.0.0.0:9120,
`platforms.api_server` 127.0.0.1:8642, `platform_toolsets` for `cli` + `api_server`,
`HERMES_ROOM_LINK_URL` env) and `/opt/data/profile.yaml`; the Helm deployment supplies the gateway
and sidecar.

The bridge profiles live on Chief's PVC and are not in Git. Each has `config.yaml`, `.env`
(`<ROLE>_WORKER_API_KEY` + outer `API_SERVER_KEY`), `SOUL.md`, and `profile.yaml` (display/bot title);
Chief's `config.yaml` has `gateway.multiplex_profiles: true`. All three provider `base_url` values
point at the controller runner (`/runner/{secretary,manager,coder}/v1`) rather than directly at
worker pods; changing them back to worker TLS URLs bypasses scale-to-zero and breaks when workers
sleep. Pre-scalezero config backup: `~/hermes-cluster-backups/pre-scalezero-20261219/`.

## Troubleshooting

- **Worker shows `HTTP 409: unknown_execution` after a restart** — a turn was interrupted while the
  worker pod restarted, so Hermes paused that session's queue. Clear stale queued retries and
  acknowledge the lost turn through the worker's own gateway RPC:

  ```bash
  ~/.dotfiles/stacks/hermes/src/hermes-unstick-session coder \
    "<session-id-or-title>"
  ```

  Roles are `secretary`, `manager`, or `coder`; the helper wakes a scaled-down worker automatically,
  waits for readiness, and lets the runner return it to `0` later. This cancels queued admissions
  first (avoiding replay of old retries), then calls `prompt.resolve_unknown` for the unknown
  admission. Retry the message after it reports no remaining pending admissions. Never delete a
  session with an unknown admission (the DELETE endpoint refuses with 500) until it is resolved.
- **Manager can't read a big GitHub Actions log** — Composio saves large responses to a remote
  sandbox file (`remote_file_info`) and Manager intentionally has no terminal/read_resource access.
  Let Manager report the job/run metadata and @mention Coder; Coder runs
  `gh api repos/<owner>/<repo>/actions/jobs/<job_id>/logs` in its pod (`gh run view --log-failed`
  can return empty on this gh version).

## Cleanup / legacy

- Old Docker Hermes compose stack and launcher were archived under `~/hermes-backups/` and removed
  from the dotfiles; `bootstrap.sh` no longer configures `hermes-backup` or `hermes-stack`.
  `~/.hermes` and `~/hermes-backups` remain as backups.
- Pod Security is namespace `baseline`; containers keep `allowPrivilegeEscalation: false` and
  `seccompProfile: RuntimeDefault` (Hermes images start as root to drop to uid 1000, so `restricted`
  would reject them).
