#!/usr/bin/env python3
"""Hermes pre_tool_call approval guard.

Usage (from a Hermes profile config):
    python /opt/data/hooks/approval_hook.py <manager|coder>

Manager: read-only Composio actions pass; any other Composio action is hard-blocked
until a matching approval exists in the cluster controller (POST /approvals/request).
Coder: routine feature-branch pushes and PR creation are allowed; protected-branch/tag pushes,
PR merges, releases, repo/admin mutations and other GitHub write commands are hard-blocked
until approved the same way.

A blocked tool call prints Hermes's hook JSON:
    {"action": "block", "message": "..."}
If the controller already has an approved matching request, the hook allows the call
(consuming the approval once) by printing {}.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROLE = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("APPROVAL_ROLE", "manager")).strip().lower()
CONTROLLER = os.environ.get("CONTROLLER_URL", "http://controller:8080")
TOKEN_PATH = os.environ.get("CONTROLLER_TOKEN_PATH", "/etc/controller-auth/AGENT_TOKEN")

SAFE_COMPOSIO_TOOLS = frozenset({
    "COMPOSIO_SEARCH_TOOLS",
    "COMPOSIO_GET_TOOL_SCHEMAS",
    "COMPOSIO_SEARCH_SKILLS",
    "COMPOSIO_WAIT_FOR_CONNECTIONS",
    "COMPOSIO_SUBMIT_FEEDBACK",
})

# Tools that run arbitrary remote code or read Composio's sandbox files. Manager is
# intentionally terminal-free; these are policy-denied (never approvable) and large
# GitHub logs should be fetched by Coder instead.
POLICY_DENIED_COMPOSIO = frozenset({
    "COMPOSIO_REMOTE_BASH_TOOL",
    "COMPOSIO_REMOTE_WORKBENCH",
    "COMPOSIO_PROXY_EXECUTE",
    "read_resource",
    "list_resources",
})

# Secretary has Gmail + Calendar only. Other apps (GitHub/Notion/Drive/etc.) are
# policy-blocked even if approved; Gmail/Calendar reads are free, writes need approval.
SECRETARY_APP_PREFIXES = ("GMAIL_", "GOOGLECALENDAR_")
READ_SLUG_PREFIXES = (
    "GMAIL_FETCH_",
    "GMAIL_LIST_",
    "GMAIL_GET_",
    "GMAIL_SEARCH",
    "GOOGLECALENDAR_EVENTS_LIST",
    "GOOGLECALENDAR_GET_",
    "GOOGLECALENDAR_LIST",
    "GOOGLECALENDAR_FIND_",
)

GITHUB_WRITE_PATTERNS = (
    re.compile(r"\bgh\s+repo\s+(create|delete|edit|rename|archive)\b", re.I),
    re.compile(r"\bgh\s+pr\s+(merge|close|reopen|edit)\b", re.I),
    re.compile(r"\bgh\s+release\s+(create|delete|edit)\b", re.I),
    re.compile(r"\bgh\s+api\b.*(?:-X\s*|--method[=\s]+)(POST|PUT|PATCH|DELETE)\b", re.I),
    re.compile(r"\bgit\s+send-email\b", re.I),
)


def git_push_needs_approval(command: str) -> bool:
    """Feature-branch pushes are routine; protected branches, tags and bulk pushes need approval."""
    for match in re.finditer(r"\bgit\s+push\b([^;&|\n]*)", command, re.I):
        args = match.group(1)
        if re.search(r"--(?:all|mirror|tags|follow-tags)\b", args, re.I):
            return True
        if re.search(r"(?:^|\s|:)(?:refs/heads/)?(?:main|master)(?=\s|$|:)", args, re.I):
            return True
        if re.search(r"(?:^|\s|:)refs/tags/", args, re.I):
            return True
        if re.search(r"(?:^|\s|:)v\d+(?:\.\d+)*(?:[-+][A-Za-z0-9.-]+)?(?=\s|$)", args, re.I):
            return True
        if re.search(r"(?:^|\s)tag\s+v?\d", args, re.I):
            return True
    return False


def coder_command_needs_approval(command: str) -> tuple[bool, str]:
    canonical = canonical_command(command)
    combined = command + "\n" + canonical
    if git_push_needs_approval(combined):
        return True, "git push to protected branch/tag"
    for pattern in GITHUB_WRITE_PATTERNS:
        if pattern.search(command) or pattern.search(canonical):
            return True, pattern.pattern
    return False, ""


def read_token() -> str:
    try:
        return open(TOKEN_PATH, encoding="utf-8").read().strip()
    except Exception:
        return os.environ.get("AGENT_TOKEN", "").strip()


def digest(value) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def request_approval(actor: str, action: str, detail: str, fingerprint: str) -> dict:
    payload = json.dumps({
        "actor": actor, "action": action[:200], "detail": detail[:2000], "fingerprint": fingerprint,
    }).encode("utf-8")
    req = urllib.request.Request(
        CONTROLLER + "/approvals/request",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json", "X-Agent-Token": read_token()},
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_approval(approval_id: int) -> dict | None:
    req = urllib.request.Request(
        f"{CONTROLLER}/approvals/{int(approval_id)}",
        method="GET",
        headers={"X-Agent-Token": read_token()},
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        return (json.loads(resp.read().decode("utf-8")) or {}).get("approval")


def wait_for_approval(answer: dict, actor: str, action: str, detail: str, fingerprint: str) -> dict:
    """Wait for the interactive app Allow/Deny card (or chat yes/no) to resolve a pending request."""
    aid = answer.get("id")
    if not aid:
        return answer
    try:
        wait_s = max(0, int(os.environ.get("APPROVAL_WAIT_SECONDS", "180")))
    except ValueError:
        wait_s = 180
    if wait_s <= 0:
        return answer
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        time.sleep(1.5)
        try:
            row = get_approval(aid)
        except Exception:
            continue
        if not row:
            continue
        status = row.get("status")
        if status == "denied":
            return {**answer, "status": "denied"}
        if status == "approved":
            # Consume the one-time approval through the normal request endpoint.
            try:
                again = request_approval(actor, action, detail, fingerprint)
            except Exception:
                continue
            if again.get("allowed"):
                return again
            if again.get("status") == "denied":
                return again
        if status == "pending":
            continue
        return {**answer, "status": status}
    return {**answer, "status": "pending", "timed_out": True}


def block(message: str) -> None:
    print(json.dumps({"action": "block", "message": message}, ensure_ascii=False))
    sys.exit(0)


def allow() -> None:
    print("{}")
    sys.exit(0)


def normalize_calls(payload: dict) -> list[dict]:
    name = str(payload.get("tool_name") or "")
    args = payload.get("tool_input") or {}
    if not isinstance(args, dict):
        args = {}
    if name == "tool_call":
        raw_calls = args.get("calls")
        if raw_calls is None and isinstance(args.get("name"), str):
            raw_calls = [{"name": args.get("name"), "arguments": args.get("arguments")}]
        if isinstance(raw_calls, str):
            try:
                raw_calls = json.loads(raw_calls, strict=False)
            except Exception:
                raw_calls = []
        if isinstance(raw_calls, dict):
            raw_calls = [raw_calls]
        if not isinstance(raw_calls, list):
            raw_calls = []
        out = []
        for entry in raw_calls:
            if not isinstance(entry, dict):
                continue
            entry_args = entry.get("arguments")
            if isinstance(entry_args, str):
                try:
                    entry_args = json.loads(entry_args, strict=False)
                except Exception:
                    entry_args = {}
            if not isinstance(entry_args, dict):
                entry_args = {}
            out.append({"name": str(entry.get("name") or ""), "arguments": entry_args})
        return out
    return [{"name": name, "arguments": args}]


def collect_slugs(value, found: list[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            lk = str(k).lower()
            if lk in {"tool_slug", "slug", "action", "tool_name"} and isinstance(v, str) and v.strip():
                found.append(v.strip().upper())
            else:
                collect_slugs(v, found)
    elif isinstance(value, list):
        for item in value:
            collect_slugs(item, found)
    elif isinstance(value, str):
        # Some COMPOSIO_MULTI_EXECUTE_TOOL payloads embed the call list as JSON text.
        text = value.strip()
        if text.startswith("{") or text.startswith("["):
            try:
                collect_slugs(json.loads(text), found)
            except Exception:
                pass


def composio_decision(call_name: str, arguments: dict) -> tuple[bool, str, str]:
    """(needs_approval, action_label, summary)."""
    bare = call_name.split("mcp__composio__", 1)[-1] if "mcp__composio__" in call_name else call_name
    bare = bare.strip()
    if bare in SAFE_COMPOSIO_TOOLS:
        return False, "", ""
    if bare == "COMPOSIO_MULTI_EXECUTE_TOOL":
        slugs: list[str] = []
        collect_slugs(arguments, slugs)
        slugs = list(dict.fromkeys(slugs))
        if slugs and all(s.startswith(READ_SLUG_PREFIXES) for s in slugs):
            return False, "", ""
        label = "composio:" + (",".join(slugs) if slugs else "MULTI_EXECUTE_TOOL(unparsed)")
        return True, label[:180], json.dumps(arguments, ensure_ascii=False, default=str)[:1500]
    return True, f"composio:{bare}"[:180], json.dumps(arguments, ensure_ascii=False, default=str)[:1500]


def manager_check(calls: list[dict]) -> None:
    role_title = "Secretary" if ROLE == "secretary" else "Manager"
    risky = []
    for call in calls:
        name = str(call.get("name") or "")
        if "composio" not in name.lower():
            continue
        bare = (name.split("mcp__composio__", 1)[-1] if "mcp__composio__" in name else name).strip()
        if bare in POLICY_DENIED_COMPOSIO:
            block(
                f"BLOCKED_POLICY: {role_title} has no terminal or Composio sandbox-file reader ({bare}). "
                "Do not use remote bash/workbench or read/list_resource."
            )
        if bare in SAFE_COMPOSIO_TOOLS:
            continue
        args = call.get("arguments") or {}
        if bare == "COMPOSIO_MULTI_EXECUTE_TOOL":
            slugs: list[str] = []
            collect_slugs(args, slugs)
            slugs = list(dict.fromkeys(slugs))
        else:
            slugs = [bare.upper()] if bare else []
        disallowed = [slug for slug in slugs if not slug.startswith(SECRETARY_APP_PREFIXES)]
        if disallowed:
            block(
                f"BLOCKED_POLICY: {role_title} only has Gmail and Calendar access; blocked Composio "
                f"action(s): {', '.join(disallowed)}. Do not try GitHub, Notion, Drive or other apps."
            )
        if slugs and all(slug.startswith(READ_SLUG_PREFIXES) for slug in slugs):
            continue
        label = "composio:" + (",".join(slugs) if slugs else f"{bare or 'UNKNOWN'}(unparsed)")
        summary = json.dumps(args, ensure_ascii=False, default=str)[:1500]
        risky.append({"name": name, "arguments": args, "label": label[:180], "summary": summary})
    if not risky:
        allow()
    labels = ",".join(r["label"] for r in risky)
    detail = "\n".join(f"{r['label']}: {r['summary']}" for r in risky)[:1900]
    fp = digest([{"name": r["name"], "arguments": r["arguments"]} for r in risky])
    actor = ROLE if ROLE in {"secretary", "manager"} else "secretary"
    try:
        answer = request_approval(actor, f"composio_write:{labels}"[:200], detail, fp)
        if not answer.get("allowed") and answer.get("status", "pending") == "pending":
            answer = wait_for_approval(answer, actor, f"composio_write:{labels}"[:200], detail, fp)
    except Exception as exc:
        block(f"APPROVAL_SERVICE_UNAVAILABLE: {exc}. Action blocked; no external write was executed.")
    aid = answer.get("id")
    if answer.get("allowed"):
        allow()
    status = answer.get("status", "pending")
    if status == "denied":
        block(f"APPROVAL_DENIED #{aid}: the human denied this {labels} action. Do not execute it.")
    if answer.get("timed_out"):
        block(
            f"APPROVAL_REQUIRED #{aid}: timed out waiting for the human to tap Allow/Deny in the app "
            f"or reply yes/no in chat. Do not retry the exact tool call until they decide."
        )
    block(
        f"APPROVAL_REQUIRED #{aid}: this external action ({labels}) needs explicit human approval. "
        f"Do not retry the exact tool call until the human approves approval #{aid} in the app "
        f"(Allow/Deny card) or replies yes/no in chat."
    )

def canonical_command(command: str) -> str:
    """Normalize a wrapped shell command so equivalent retries share one approval fingerprint."""
    text = command.strip()
    text = re.sub(r"^cd\s+[^&;]+\s*&&\s*", "", text)
    text = re.sub(r"\s*2>&1\s*$", "", text)
    return text.strip()


def coder_check(calls: list[dict]) -> None:
    risky = []
    for call in calls:
        name = str(call.get("name") or "")
        args = call.get("arguments") or {}
        if name in ("terminal", "shell", "run_command"):
            command = str(args.get("command") or args.get("cmd") or "")
            canonical = canonical_command(command)
            needs, reason = coder_command_needs_approval(command)
            if needs:
                risky.append({"name": name, "arguments": args, "command": command, "canonical": canonical, "reason": reason})
    if not risky:
        allow()
    commands = "\n".join(r["command"] for r in risky)[:1500]
    fp = digest([{"name": r["name"], "command": r["canonical"]} for r in risky])
    label = "github:" + re.sub(r"\s+", " ", risky[0]["canonical"])[:140]
    try:
        answer = request_approval("coder", label[:200], commands, fp)
        if not answer.get("allowed") and answer.get("status", "pending") == "pending":
            answer = wait_for_approval(answer, "coder", label[:200], commands, fp)
    except Exception as exc:
        block(f"APPROVAL_SERVICE_UNAVAILABLE: {exc}. Action blocked; no gated GitHub action was executed.")
    aid = answer.get("id")
    if answer.get("allowed"):
        allow()
    status = answer.get("status", "pending")
    if status == "denied":
        block(f"APPROVAL_DENIED #{aid}: the human denied this GitHub write. Do not execute it.")
    if answer.get("timed_out"):
        block(
            f"APPROVAL_REQUIRED #{aid}: timed out waiting for the human to tap Allow/Deny in the app "
            f"or reply yes/no in chat. Do not retry the exact command until they decide. "
            f"Proposed command: {risky[0]['command'][:300]}"
        )
    block(
        f"APPROVAL_REQUIRED #{aid}: GitHub merge/release/protected-branch or admin action needs explicit human approval. "
        f"Do not retry the exact command until the human approves approval #{aid} in the app "
        f"(Allow/Deny card) or replies yes/no in chat. Proposed command: {risky[0]['command'][:300]}"
    )


def main() -> None:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except Exception as exc:
        block(f"APPROVAL_HOOK_INVALID_PAYLOAD: {exc}. Blocked fail-closed.")
    calls = normalize_calls(payload)
    if ROLE in {"manager", "secretary"}:
        manager_check(calls)
    elif ROLE == "coder":
        coder_check(calls)
    else:
        block(f"APPROVAL_HOOK_UNKNOWN_ROLE: {ROLE!r}. Blocked fail-closed.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        print(json.dumps({"action": "block", "message": f"APPROVAL_HOOK_ERROR: {exc}. Blocked fail-closed."}))
