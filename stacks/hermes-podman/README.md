# Hermes Podman (single Telegram personal assistant)

Simplified replacement for the archived k3s/Helm stack (`/mnt/vol-1/hermes-k8s-archive/20261225`).

- Container: `hermes` (Quadlet `~/.config/containers/systemd/hermes.container`)
- Data volume: `/mnt/vol-1/hermes-data` mounted at `/opt/data`
- Model: Claude Haiku 5.5 via OpenCode Go; fallback `gpt-5.6-luna`
- Telegram + Composio MCP (Gmail, Calendar, todos)
- Native Hermes approvals; no k3s, controller, runner, rooms, Manager/Coder workers, Tailscale Serve, or webapp
- Backup: `~/.local/bin/hermes-backup` → GPG-encrypted file in `/mnt/vol-1/hermes-backups/podman-*`; daily timer at 03:30

## Verify / manage

```bash
systemctl --user status hermes.service
podman logs -f hermes
podman exec hermes curl -s http://127.0.0.1:8642/health
systemctl --user restart hermes.service
```

## Restore

Decrypt with `~/.config/hermes/backup-private-key.asc` + `backup-passphrase` (use a temporary GNUPGHOME), stop `hermes.service`, extract into `/mnt/vol-1/hermes-data`, run `podman unshare chown -R 1000:1000 ~/hermes-data`, then start `hermes.service`.

Old k3s manifests, worker SOULs, units, and pre-migration backups are retained under `/mnt/vol-1/hermes-k8s-archive/20261225/` and `/mnt/vol-1/hermes-backups/pre-podman-20261225/`.

## Task board (Hermes Kanban)

- Hermes Telegram can create/read project tasks via the enabled `kanban` toolset (dispatcher disabled; no Hermes worker spawn).
- Convention: `tenant` = project slug (`dotfiles`, `hermes`, `personal`, ...); `assignee=opencode` for coding tasks, `assignee=me` for personal todos.
- Live DB: `/opt/data/kanban.db` inside the container → host path `/mnt/vol-1/hermes-data/kanban.db` (rootless Podman ownership: not directly host-readable by design).
- Read-only host CLI wrapper: `~/.local/bin/hermes-kanban` (e.g. `hermes-kanban list --tenant dotfiles --assignee opencode --status ready --json`).
- Read-only MCP server for OpenCode: `~/.local/bin/hermes-kanban-mcp`, registered in `~/.config/opencode/opencode.jsonc` as `hermes-kanban` (tools: `kanban_list`, `kanban_show`, `kanban_boards`, `kanban_stats`).
- OpenCode skill: `~/.config/opencode/skills/hermes-kanban/SKILL.md`.
- GitHub issue filing: authorize GitHub in Composio (or add a GitHub MCP server) before using; approval gating still requires explicit confirmation.
