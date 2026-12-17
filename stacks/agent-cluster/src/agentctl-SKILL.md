---
name: agentctl
description: Dispatch tasks to specialist agents (manager, planner, researcher, coder), manage todos/audit, and approve or deny gated actions via the cluster controller.
---
# agentctl

Use `/opt/data/bin/agentctl` from the terminal to coordinate specialist agents:

- Dispatch to manager (private email/calendar assistant, Claude Haiku): `agentctl dispatch manager "<request>"`
- Dispatch to planner: `agentctl dispatch planner "<request>"`
- Dispatch to researcher: `agentctl dispatch researcher "<request>"`
- Dispatch to coder (OpenCode/mise workspace pod): `agentctl dispatch coder "<request>"`
- Add todo: `agentctl todo-add "<text>"`; list: `agentctl todos`
- View audit: `agentctl audit`
- Pending approvals: `agentctl approvals`
- Approve a gated action: `agentctl approve <id>`; deny: `agentctl deny <id>`

Rules:
- Send only the minimal context needed; do not forward private email/calendar content to other agents.
- External write actions (send email, modify calendar, push/create repo, write Notion) are hard-gated: the agent receives an `APPROVAL_REQUIRED #<id>` message instead of executing.
- Show the user the approval id and proposed action, then wait for the human to explicitly approve or deny before running `agentctl approve`/`deny`.
- Wait for the JSON result and report the useful output to the user.
