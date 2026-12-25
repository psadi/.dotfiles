# Hermes Podman (single Telegram personal assistant)

Simplified replacement for the archived k3s/Helm stack (`/mnt/vol-1/hermes-k8s-archive/20261225`).

- Container: `hermes` (Quadlet `~/.config/containers/systemd/hermes.container`)
- Data volume: `~/hermes-data` mounted at `/opt/data`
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

Decrypt with `~/.config/hermes/backup-private-key.asc` + `backup-passphrase` (use a temporary GNUPGHOME), stop `hermes.service`, extract into `~/hermes-data`, run `podman unshare chown -R 1000:1000 ~/hermes-data`, then start `hermes.service`.

Old k3s manifests, worker SOULs, units, and pre-migration backups are retained under `/mnt/vol-1/hermes-k8s-archive/20261225/` and `/mnt/vol-1/hermes-backups/pre-podman-20261225/`.
