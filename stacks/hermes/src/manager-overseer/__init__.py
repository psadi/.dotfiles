"""Manager Overseer — timely Manager acknowledgement/progress messages in Group Chats.

Hosted Group Chat rooms run member turns sequentially in roster order. That means a
long-running Manager/Coder turn leaves the user with no visible reply until it
finishes, regardless of where Manager sits in the roster. This Chief-only plugin watches
hosted rooms from inside the gateway process and appends *uncommitted* Manager
``message.member`` events to the room log:

- one acknowledgement only when work is still running after the grace delay, promising findings,
  effort and the HITL approval gate (quick replies get no acknowledgement);
- one consolidated action-needed summary only if the settled discussion actually has pending
  approvals or asks from the member replies. No progress heartbeats or repeated "still working" messages.

Uncommitted member events are rendered by the apps but ignored by the Discussion planner
(only messages referenced by ``turn.settled`` enter the model transcript), so they never
alter scheduling or consume member turns.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

_STARTED = False
_LOCK = threading.Lock()
_POLL = float(os.environ.get("HERMES_MANAGER_OVERSEER_POLL", "5"))
# Only post an acknowledgement when work is still running after this grace period.
_ACK_DELAY = float(os.environ.get("HERMES_MANAGER_OVERSEER_ACK_DELAY", "60"))
# Milestone-based heartbeats instead of a fixed ticker: first update after 2m, then
# 5m, 10m, 20m, 30m, 45m, 60m, then every 15m. One message per crossed milestone.
_THRESHOLDS = (120, 300, 600, 1200, 1800, 2700, 3600)
_LOG_PATH = Path("/opt/data/plugin-data/manager-overseer/overseer.log")
_TOKEN_PATHS = (
    os.environ.get("CONTROLLER_TOKEN_PATH", ""),
    "/opt/data/plugin-data/manager-overseer/controller.token",
    "/opt/data/controller.token",
)
_CONTROLLER_URL = os.environ.get("CONTROLLER_URL", "http://controller:8080").rstrip("/")


def _controller_token() -> str:
    for candidate in _TOKEN_PATHS:
        if not candidate:
            continue
        try:
            value = Path(candidate).read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            continue
    return os.environ.get("AGENT_TOKEN", "").strip()


def _controller_call(method: str, path: str, body=None) -> dict:
    token = _controller_token()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Agent-Token"] = token
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(_CONTROLLER_URL + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def _log(message: str) -> None:
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


def _elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, rest = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


_APPROVE_WORDS = frozenset({
    "yes", "y", "yep", "yeah", "approve", "approved", "allow", "ok", "okay",
    "sure", "proceed", "go ahead", "do it", "lgtm",
})
_DENY_WORDS = frozenset({
    "no", "n", "nope", "deny", "denied", "reject", "cancel", "stop",
    "do not", "don't", "dont",
})


def _parse_approval_decision(text: str) -> tuple[str | None, str | None]:
    """Parse only explicit/standalone approval replies, never ordinary sentences.

    Returns ``(decision, explicit_id)`` where decision is ``'approve'``, ``'deny'``, or None.
    Supports: yes/no/approve/deny/ok/proceed; optional ``#id``; and explicit commands like
    ``approve #9``, ``deny 9``, ``#9 yes``. A sentence containing those words is ignored.
    """
    raw = str(text or "").strip()
    if not raw:
        return None, None
    clean = re.sub(r"^(?:\s*@[A-Za-z0-9_.-]+[\s,:]*)+", "", raw.lower()).strip()
    clean = re.sub(r"\s+", " ", clean).strip(" .!?")
    if not clean or len(clean) > 64:
        return None, None
    words = sorted(_APPROVE_WORDS | _DENY_WORDS, key=len, reverse=True)
    word_alt = "|".join(re.escape(w) for w in words)
    # Optional decision word before/after an explicit numeric approval id.
    m = re.fullmatch(
        rf"(?:(?P<pre>{word_alt})\s+)?(?:approval\s*)?#?(?P<id>\d+)"
        rf"(?:\s+(?P<post>{word_alt}))?",
        clean,
    )
    if m:
        word = m.group("pre") or m.group("post")
        if not word:
            return None, None
        return ("deny" if word in _DENY_WORDS else "approve"), m.group("id")
    if clean in _DENY_WORDS:
        return "deny", None
    if clean in _APPROVE_WORDS:
        return "approve", None
    return None, None


def _is_overseer_event(event: dict) -> bool:
    if event.get("kind") != "message.member":
        return False
    payload = event.get("payload") or {}
    return str(payload.get("task_id") or "").startswith("overseer-")


class _Overseer:
    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], dict] = {}
        self._cards: dict[str, list[dict]] = {}
        self._choice_actions: dict[str, dict] = {}
        self._cards_lock = threading.Lock()
        self._pending_approvals: list[dict] = []

    def _refresh_pending_approvals(self) -> None:
        try:
            rows = _controller_call("GET", "/approvals").get("approvals") or []
            self._pending_approvals = [
                row for row in rows
                if isinstance(row, dict) and row.get("status") == "pending"
                and str(row.get("actor") or "") in {"secretary", "manager", "coder"}
            ]
        except Exception as exc:
            _log(f"pending approval refresh failed: {exc!r}")

    @staticmethod
    def _direct_actor(session_key: str) -> str:
        key = str(session_key or "")
        if ":manager:" in key:
            return "manager"
        if ":coder:" in key:
            return "coder"
        return "secretary"

    @staticmethod
    def _synthetic_approval_data(row: dict) -> dict:
        aid = str(row.get("id"))
        actor = str(row.get("actor") or "secretary").capitalize()
        action = re.sub(r"\s+", " ", str(row.get("action") or "")).strip()
        detail = re.sub(r"\s+", " ", str(row.get("detail") or "")).strip()
        description = f"{actor} requests approval #{aid}: {action[:240]}"
        if detail:
            description += f" — {detail[:420]}"
        return {
            "request_id": f"controller-approval:{aid}",
            "command": f"{actor} approval #{aid}: {action[:240]}",
            "description": description,
            "choices": ["once", "deny"],
            "allow_permanent": False,
            "allow_session": False,
            "controller_approval_id": int(aid),
        }

    def _sync_direct_session(self, session_key: str, *, notify: bool = False) -> None:
        from approval import gate

        actor = self._direct_actor(session_key)
        wanted = {
            f"controller-approval:{row.get('id')}": row
            for row in self._pending_approvals
            if str(row.get("actor") or "") == actor
        }
        added = []
        dropped = []
        with gate._lock:
            queue = gate._gateway_queues.get(session_key, [])
            kept = []
            for entry in queue:
                if getattr(entry, "controller_approval_id", None) is not None:
                    req = str((entry.data or {}).get("request_id") or "")
                    if req not in wanted:
                        dropped.append(entry)
                        continue
                kept.append(entry)
            existing = {str((e.data or {}).get("request_id") or "") for e in kept}
            for req, row in wanted.items():
                if req in existing:
                    continue
                entry = _ControllerApprovalEntry(self._synthetic_approval_data(row))
                kept.append(entry)
                added.append(entry)
            if kept:
                gate._gateway_queues[session_key] = kept
            else:
                gate._gateway_queues.pop(session_key, None)
            notify_cb = gate._gateway_notify_cbs.get(session_key) if notify else None
        for entry in dropped:
            settle = getattr(entry, "settle", None)
            if callable(settle):
                try:
                    settle("resolved")
                except Exception:
                    pass
        if notify and notify_cb is not None:
            for entry in added:
                try:
                    notify_cb(dict(entry.data))
                    _log(f"direct approval card queued {entry.data.get('request_id')} for {session_key}")
                except Exception:
                    _log(f"direct approval notify failed for {session_key}:\n{traceback.format_exc()}")

    def _sync_direct_approvals(self) -> None:
        try:
            from approval import gate

            with gate._lock:
                keys = set(gate._gateway_notify_cbs) | set(gate._gateway_queues)
            for key in list(keys):
                self._sync_direct_session(str(key), notify=True)
        except Exception:
            _log(f"direct approval sync failed:\n{traceback.format_exc()}")

    def resolve_controller_approval(self, session_key: str, choice: str, request_id: str) -> int:
        from approval import gate

        if not request_id.startswith("controller-approval:"):
            return 0
        raw = request_id.split(":", 1)[1]
        if not raw.isdigit():
            return 0
        aid = int(raw)
        norm = str(choice or "").strip().lower()
        decision = "approve" if norm in {"once", "approve", "always", "session"} else "deny"
        try:
            _controller_call("POST", f"/approvals/{aid}/{decision}", {})
        except Exception as exc:
            _log(f"controller approval decision #{aid} failed: {exc!r}")
            return 0
        removed = False
        with gate._lock:
            queue = gate._gateway_queues.get(session_key) or []
            for entry in list(queue):
                if str((entry.data or {}).get("request_id") or "") == request_id:
                    queue.remove(entry)
                    entry.result = choice
                    entry.event.set()
                    removed = True
            if queue:
                gate._gateway_queues[session_key] = queue
            else:
                gate._gateway_queues.pop(session_key, None)
        _log(f"direct approval resolved #{aid} ({decision}) for {session_key}")
        self._refresh_pending_approvals()
        return 1 if removed else 0

    def decorate_status(self, service, room_id: str, result: dict) -> dict:
        with self._cards_lock:
            cards = [dict(card) for card in self._cards.get(room_id, [])]
        if not cards:
            return result
        existing = {
            str((action or {}).get("request_id") or "")
            for action in (result.get("pending_actions") or []) if isinstance(action, dict)
        }
        pending_actions = list(result.get("pending_actions") or [])
        for card in cards:
            if card.get("request_id") not in existing:
                pending_actions.append(card)
        result["pending_actions"] = pending_actions
        return result

    def approve_controller(self, service, room_id, member_id, task_id, execution_generation, choice, request_id):
        if choice not in {"once", "deny"}:
            raise RuntimeError("invalid approval choice")
        decision = "approve" if choice == "once" else "deny"
        if request_id.startswith("controller-choice:"):
            meta = dict(self._choice_actions.get(request_id) or {})
            with self._cards_lock:
                self._cards[room_id] = [
                    card for card in self._cards.get(room_id, []) if card.get("request_id") != request_id
                ]
            self._confirm_choice_decision(service, room_id, request_id, meta, decision)
            self._refresh_cards_for_service(service)
            service.runtime.wakeup()
            return {"ok": True, "request_id": request_id, "decision": decision, "approved": decision == "approve"}
        if not request_id.startswith("controller-approval:"):
            raise RuntimeError("unknown approval request")
        approval_id = request_id.split(":", 1)[1]
        if not approval_id.isdigit():
            raise RuntimeError("invalid approval choice")
        _controller_call("POST", f"/approvals/{approval_id}/{decision}", {})
        with self._cards_lock:
            self._cards[room_id] = [
                card for card in self._cards.get(room_id, []) if card.get("request_id") != request_id
            ]
        self._confirm_controller_decision(service, room_id, approval_id, decision, member_id)
        self._refresh_pending_approvals()
        self._refresh_cards_for_service(service)
        service.runtime.wakeup()
        return {"ok": True, "approval_id": int(approval_id), "decision": decision, "approved": decision == "approve"}

    def _confirm_choice_decision(self, service, room_id, request_id, meta, decision) -> None:
        try:
            from gateway import hosted_rooms
            from gateway.hosted_room_context import post_scheduled_message

            store, placement = service.store, service.placement
            room = hosted_rooms.room_state(store, placement=placement, room_id=room_id)
            members = room.get("members") or []
            manager = next(
                (m for m in members if m.get("member_id") == "manager" or m.get("handle") == "manager"
                 or m.get("profile") == "manager"),
                None,
            )
            if manager is None:
                return
            events = sorted(
                hosted_rooms.read_events(store, placement=placement, room_id=room_id, limit=300).get("events") or [],
                key=lambda item: int(item.get("seq") or 0),
            )
            users = [event for event in events if event.get("kind") == "message.user"]
            if not users:
                return
            latest = users[-1]
            discussion_id = str(latest.get("event_id") or "")
            thread_id = str((latest.get("payload") or {}).get("thread_id") or "")
            source_seq = int(latest.get("seq") or 0)
            choice_label = "Approved" if decision == "approve" else "Declined"
            action_text = str(meta.get("text") or "the requested action")[:220]
            event_id = f"overseer-decision:{self._digest(room_id, request_id, decision)[:32]}"
            if not any(str(event.get("event_id") or "") == event_id for event in events):
                self._append(
                    store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                    event_id=event_id,
                    task_id=f"overseer-decision:{self._digest(room_id, request_id)[:24]}",
                    text=f"{choice_label}: {action_text}",
                )
            if decision == "approve":
                target_member = next(
                    (m for m in members if str(m.get("member_id")) == str(meta.get("member_id") or "")),
                    manager,
                )
                handle = str(target_member.get("handle") or target_member.get("member_id") or "manager")
                post_scheduled_message(
                    store, placement=placement, room_id=room_id, job_id="approval-card",
                    job_name="Approval card", run_key=f"controller-choice-{self._digest(request_id, decision)[:24]}",
                    text=f"User chose Allow once via the in-app card — @{handle} proceed with: {action_text}",
                )
                service.runtime.wakeup()
        except Exception:
            _log(f"choice confirmation failed:\n{traceback.format_exc()}")

    def _confirm_controller_decision(self, service, room_id, approval_id, decision, member_id) -> None:
        try:
            from gateway import hosted_rooms

            store, placement = service.store, service.placement
            room = hosted_rooms.room_state(store, placement=placement, room_id=room_id)
            members = room.get("members") or []
            manager = next(
                (m for m in members if m.get("member_id") == "manager" or m.get("handle") == "manager"
                 or m.get("profile") == "manager"),
                None,
            )
            if manager is None:
                return
            events = sorted(
                hosted_rooms.read_events(store, placement=placement, room_id=room_id, limit=300).get("events") or [],
                key=lambda item: int(item.get("seq") or 0),
            )
            users = [event for event in events if event.get("kind") == "message.user"]
            if not users:
                return
            latest = users[-1]
            discussion_id = str(latest.get("event_id") or "")
            thread_id = str((latest.get("payload") or {}).get("thread_id") or "")
            source_seq = int(latest.get("seq") or 0)
            event_id = f"overseer-decision:{self._digest(room_id, approval_id, decision)[:32]}"
            if any(str(event.get("event_id") or "") == event_id for event in events):
                return
            if decision == "approve":
                text = f"Approved approval #{approval_id} — the requesting agent can retry now."
            else:
                text = f"Denied approval #{approval_id} — that action will not run."
            self._append(
                store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                event_id=event_id,
                task_id=f"overseer-decision:{self._digest(room_id, approval_id)[:24]}",
                text=text,
            )
            if decision == "approve":
                live = [
                    task for status in ("running", "indeterminate", "queued")
                    for task in service._list_tasks(room_id, (status,))
                ]
                if not live:
                    # Room was already settled; start a fresh Coder turn to consume the approval.
                    from gateway.hosted_room_context import post_scheduled_message
                    post_scheduled_message(
                        store, placement=placement, room_id=room_id, job_id="approval-card",
                        job_name="Approval card", run_key=f"controller-approval-{approval_id}-{decision}",
                        text=f"User approved approval #{approval_id} via the in-app card — @coder please retry the pending action now.",
                    )
                    service.runtime.wakeup()
        except Exception:
            _log(f"decision confirmation failed:\n{traceback.format_exc()}")

    def _cards_for_room(self, service, room, events, discussion_id, members) -> list[dict]:
        room_id = str(room["room_id"])
        cards: list[dict] = []
        if not self._pending_approvals:
            return cards
        live_tasks = {}
        for status in ("running", "indeterminate"):
            for task in service._list_tasks(room_id, (status,)):
                payload = task.get("payload") or {}
                member_id = str(payload.get("target_member_id") or payload.get("target_profile") or "")
                if member_id:
                    live_tasks[member_id] = task
        committed_ids = {
            str((event.get("payload") or {}).get("message_event_id") or "")
            for event in events
            if event.get("kind") == "turn.settled"
            and (event.get("payload") or {}).get("discussion_event_id") == discussion_id
            and (event.get("payload") or {}).get("passed") is False
        }
        recent_text = "\n".join(
            str((event.get("payload") or {}).get("text") or "")
            for event in events
            if event.get("kind") == "message.member" and str(event.get("event_id") or "") in committed_ids
        )
        try:
            latest_user_at = float(
                next((event.get("created_at") for event in reversed(events) if event.get("kind") == "message.user"), 0)
                or 0
            )
        except Exception:
            latest_user_at = 0.0
        for approval in self._pending_approvals:
            actor = str(approval.get("actor") or "")
            member = next(
                (m for m in members if str(m.get("member_id")) == actor or str(m.get("handle")) == actor
                 or str(m.get("profile")) == actor),
                None,
            )
            if member is None:
                continue
            member_id = str(member.get("member_id"))
            task = live_tasks.get(member_id)
            approval_id = str(approval.get("id"))
            if task is not None:
                identity = task.get("identity")
                identity_task_id = getattr(identity, "task_id", None)
                if identity_task_id is None and isinstance(identity, dict):
                    identity_task_id = identity.get("task_id")
                task_id = str(identity_task_id or task.get("task_id") or f"controller-approval-{approval_id}")
                generation = int(task.get("execution_generation") or 1)
            else:
                try:
                    created_at = datetime.fromisoformat(
                        str(approval.get("created") or "").replace("Z", "+00:00")
                    ).timestamp()
                except Exception:
                    created_at = 0.0
                mentioned = f"#{approval_id}" in recent_text or f"approval {approval_id}" in recent_text.lower()
                if not mentioned and not (latest_user_at and created_at >= latest_user_at):
                    continue
                task_id = f"controller-approval-{approval_id}"
                generation = 1
            action = re.sub(r"@[A-Za-z0-9][A-Za-z0-9._:-]*", "", str(approval.get("action") or "")).strip()
            detail = str(approval.get("detail") or "").strip()
            command = detail.splitlines()[0][:400] if detail else action[:400]
            description = f"{actor.capitalize()} requests approval #{approval_id}: {action[:220]}"
            request_id = f"controller-approval:{approval_id}"
            cards.append({
                "kind": "approval",
                "member_id": member_id,
                "task_id": task_id,
                "execution_generation": generation,
                "request_id": request_id,
                "approval": {
                    "request_id": request_id,
                    "command": command,
                    "description": description,
                    "choices": ["once", "deny"],
                },
            })
        # Non-approval asks/confirmations (e.g. "Should I...?", "Say which you prefer") become
        # interactive Allow once / Deny cards too, phrased as a concrete yes/no confirmation.
        ask_re = re.compile(
            r"(\?|@user\b|\baction needed\b|\bneeds your\b|\bsay which\b|\bwhich (?:option|do you)\b"
            r"|\bplease (?:confirm|decide|choose|advise)\b|\bdo you want\b|\bshould i\b)",
            re.IGNORECASE,
        )
        committed_messages = [
            event for event in events
            if event.get("kind") == "message.member" and str(event.get("event_id") or "") in committed_ids
        ]
        # Only the latest committed member reply can still be awaiting a decision; older lines
        # were already answered/rolled into the next round.
        if committed_messages and not cards:
            event = committed_messages[-1]
            event_actor = str((event.get("actor") or {}).get("id") or "")
            seen_asks: set[str] = set()
            for raw_line in str((event.get("payload") or {}).get("text") or "").splitlines():
                line = " ".join(raw_line.split())
                if not ask_re.search(line):
                    continue
                cleaned = re.sub(r"@[A-Za-z0-9][A-Za-z0-9._:-]*", "", line).strip()
                if (
                    len(cleaned) < 8
                    or re.search(r"#\d+|\bapproval\b|\bagentctl\b", line, re.IGNORECASE)
                ):
                    continue
                if cleaned in seen_asks or len(seen_asks) >= 2:
                    continue
                seen_asks.add(cleaned)
                ask_member = next(
                    (m for m in members if str(m.get("member_id")) == event_actor), None
                ) or next(
                    (m for m in members if str(m.get("member_id")) == "manager"), members[0]
                )
                ask_member_id = str(ask_member.get("member_id"))
                choice_key = self._digest(room_id, discussion_id, cleaned)[:24]
                request_id = f"controller-choice:{choice_key}"
                self._choice_actions[request_id] = {
                    "text": cleaned[:300], "member_id": ask_member_id, "room_id": room_id,
                }
                cards.append({
                    "kind": "approval",
                    "member_id": ask_member_id,
                    "task_id": f"controller-choice-{choice_key[:16]}",
                    "execution_generation": 1,
                    "request_id": request_id,
                    "approval": {
                        "request_id": request_id,
                        "command": "<confirmation> (Manager)",
                        "description": cleaned[:300],
                        "choices": ["once", "deny"],
                    },
                })
        return cards

    def _set_cards(self, room_id: str, cards: list[dict]) -> None:
        with self._cards_lock:
            if cards:
                self._cards[room_id] = cards
            else:
                self._cards.pop(room_id, None)

    def _refresh_cards_for_service(self, service) -> None:
        try:
            from gateway import hosted_rooms

            for room in hosted_rooms.list_rooms(service.store, placement=service.placement, limit=200):
                if room.get("disbanded_at"):
                    continue
                room_id = str(room["room_id"])
                events = sorted(
                    hosted_rooms.read_events(service.store, placement=service.placement, room_id=room_id, limit=300)
                    .get("events") or [],
                    key=lambda item: int(item.get("seq") or 0),
                )
                users = [event for event in events if event.get("kind") == "message.user"]
                if not users:
                    self._set_cards(room_id, [])
                    continue
                cards = self._cards_for_room(
                    service, room, events, str(users[-1].get("event_id") or ""), room.get("members") or []
                )
                self._set_cards(room_id, cards)
        except Exception:
            _log(f"card refresh failed:\n{traceback.format_exc()}")

    def tick(self) -> None:
        from gateway import hosted_rooms
        from tui_gateway.hosted_room_service import live_room_services

        self._refresh_pending_approvals()
        self._sync_direct_approvals()
        services = live_room_services()
        if not services:
            return
        active_rooms: set[tuple[str, str]] = set()
        for service in services:
            try:
                store, placement = service.store, service.placement
                rooms = hosted_rooms.list_rooms(store, placement=placement, limit=200)
            except Exception as exc:
                _log(f"list_rooms failed: {exc!r}")
                continue
            for room in rooms:
                if room.get("disbanded_at"):
                    continue
                room_id = room.get("room_id")
                members = room.get("members") or []
                manager = next(
                    (m for m in members if m.get("member_id") == "manager" or m.get("handle") == "manager"
                     or m.get("profile") == "manager"),
                    None,
                )
                if manager is None or len(members) < 2:
                    continue
                key = (str(placement), str(room_id))
                active_rooms.add(key)
                try:
                    self._handle_room(service, store, placement, room, members, manager)
                except Exception:
                    _log(f"room {room_id} failed:\n{traceback.format_exc()}")
            self._refresh_cards_for_service(service)
        # Drop state for rooms that disappeared/disbanded.
        for key in list(self._seen):
            if key not in active_rooms and self._seen[key].get("active"):
                self._seen[key]["active"] = False

    def _handle_room(self, service, store, placement, room, members, manager) -> None:
        from gateway import hosted_rooms

        room_id = str(room["room_id"])
        events = sorted(
            hosted_rooms.read_events(store, placement=placement, room_id=room_id, limit=300).get("events") or [],
            key=lambda item: int(item.get("seq") or 0),
        )
        user_events = [event for event in events if event.get("kind") == "message.user"]
        if not user_events:
            return
        latest = user_events[-1]
        discussion_id = str(latest.get("event_id") or "")
        thread_id = str((latest.get("payload") or {}).get("thread_id") or "")
        source_seq = int(latest.get("seq") or 0)
        if not discussion_id or not thread_id:
            return

        status = service.status(room_id) or {}
        working = bool(status.get("working"))
        activity = list(status.get("member_activity") or [])
        pending = list(status.get("pending_actions") or [])

        key = (str(placement), room_id)
        state = self._seen.get(key)
        if state is None:
            state = {"discussion_id": discussion_id, "last_progress": 0.0, "active": False, "started_at": time.time(), "finalized": False}
            self._seen[key] = state
        elif state.get("discussion_id") != discussion_id:
            state.update({"discussion_id": discussion_id, "last_progress": 0.0, "active": False, "started_at": time.time(), "finalized": False})
        state.setdefault("started_at", time.time())
        discussion_events = [
            event for event in events
            if (event.get("payload") or {}).get("discussion_event_id") == discussion_id
        ]
        if self._maybe_decide(
            store, placement, room, members, manager, discussion_id, thread_id, source_seq,
            user_event=latest, events=events, discussion_events=discussion_events,
        ):
            return
        terminal = any(
            event.get("kind") == "room.activity"
            and (event.get("payload") or {}).get("discussion_event_id") == discussion_id
            and (event.get("payload") or {}).get("status") in {"settled", "bounded"}
            for event in events
        )
        if terminal:
            state["active"] = False
            if state.get("finalized"):
                return
            state["finalized"] = True
            self._final_summary(
                store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                events=events, discussion_events=discussion_events,
            )
            return
        if not working:
            state["active"] = False
            return
        state["active"] = True

        manager_id = str(manager.get("member_id"))
        has_ack = any(
            _is_overseer_event(event)
            and str((event.get("actor") or {}).get("id")) == manager_id
            and str((event.get("payload") or {}).get("task_id") or "").startswith(
                ("overseer-ack", "overseer-decision")
            )
            for event in discussion_events
        )
        committed_ids = {
            str((event.get("payload") or {}).get("message_event_id") or "")
            for event in discussion_events
            if event.get("kind") == "turn.settled"
            and (event.get("payload") or {}).get("passed") is False
        }
        has_reply = any(
            event.get("kind") == "message.member"
            and str(event.get("event_id") or "") in committed_ids
            for event in discussion_events
        )
        is_scheduled = str((latest.get("actor") or {}).get("id") or "").startswith("cron")
        active_member = next(
            (item for item in activity if item.get("status") == "running"),
            None,
        )
        active_id = str(active_member.get("member_id")) if active_member is not None else ""
        active_name = self._member_name(members, active_id) if active_id else ""

        elapsed = time.time() - float(state.get("started_at") or time.time())
        if not has_ack and not has_reply and not is_scheduled and elapsed >= _ACK_DELAY:
            if active_member is not None and active_id != manager_id:
                text = f"On it — {active_name} is checking now. I'll share the outcome and anything that needs your OK."
            elif active_member is not None:
                text = "On it — checking now. I'll share the outcome and anything that needs your OK."
            else:
                text = "On it — I'll share the outcome and anything that needs your OK."
            self._append(
                store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                event_id=f"overseer-ack:{self._digest(room_id, discussion_id)[:32]}",
                task_id=f"overseer-ack:{self._digest(room_id, discussion_id)[:24]}",
                text=text,
            )
            state["last_progress"] = time.time()
            return

        # No heartbeat/progress messages: one acknowledgement above and one final summary below.
        return

    def _maybe_decide(self, store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                      *, user_event, events, discussion_events) -> bool:
        """Turn a short human yes/no (or approve/deny #id) into a controller approval decision."""
        room_id = str(room["room_id"])
        decision_id = f"overseer-decision:{self._digest(room_id, discussion_id)[:32]}"
        if any(str(event.get("event_id") or "") == decision_id for event in events):
            return False
        if str((user_event.get("actor") or {}).get("id") or "").startswith("cron"):
            return False
        text = str((user_event.get("payload") or {}).get("text") or "").strip()
        try:
            created = float(user_event.get("created_at") or 0)
        except Exception:
            created = 0.0
        if created and time.time() - created > 600:
            return False
        decision, explicit_id = _parse_approval_decision(text)
        if decision is None:
            return False
        try:
            pending = _controller_call("GET", "/approvals").get("approvals") or []
        except Exception as exc:
            _log(f"approval lookup failed: {exc!r}")
            return False
        pending_map = {
            str(row.get("id")): row for row in pending if isinstance(row, dict) and row.get("status") == "pending"
        }
        if not pending_map:
            # Normal chat while no approval is pending: let Manager respond, never inject a fake message.
            return False
        if explicit_id is not None:
            if explicit_id not in pending_map:
                return False
            targets = [pending_map[explicit_id]]
        elif len(pending_map) == 1:
            targets = list(pending_map.values())
        else:
            ids = ", ".join(f"#{key}" for key in sorted(pending_map, key=int))
            self._append(
                store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                event_id=decision_id,
                task_id=f"overseer-decision:{self._digest(room_id, discussion_id)[:24]}",
                text=f"Multiple approvals are pending ({ids}). Reply `approve #id` or `deny #id` in this chat.",
            )
            return True
        lines: list[str] = []
        manager_id = str(manager.get("member_id"))
        for row in targets:
            approval_id = str(row.get("id"))
            action = re.sub(r"@[A-Za-z0-9][A-Za-z0-9._:-]*", "", str(row.get("action") or ""))
            action = " ".join(action.split())[:140]
            try:
                _controller_call("POST", f"/approvals/{approval_id}/{decision}", {})
                if decision == "approve":
                    lines.append(
                        f"Approved approval #{approval_id}" + (f" ({action})" if action else "")
                        + ". The requesting agent can retry that action now."
                    )
                else:
                    lines.append(
                        f"Denied approval #{approval_id}" + (f" ({action})" if action else "")
                        + ". That action will not run."
                    )
            except Exception as exc:
                _log(f"approval decision failed for #{approval_id}: {exc!r}")
                lines.append(f"Could not apply {decision} to approval #{approval_id}; please retry.")
        self._append(
            store, placement, room, members, manager, discussion_id, thread_id, source_seq,
            event_id=decision_id,
            task_id=f"overseer-decision:{self._digest(room_id, discussion_id)[:24]}",
            text="\n".join(lines)[:1800],
        )
        return True

    def _final_summary(self, store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                       *, events, discussion_events) -> None:
        """Post one consolidated 'Action needed from you' summary when a discussion settles."""
        final_id = f"overseer-final:{self._digest(room['room_id'], discussion_id)[:32]}"
        if any(str(event.get("event_id") or "") == final_id for event in events):
            return
        committed_ids = {
            str((event.get("payload") or {}).get("message_event_id") or "")
            for event in discussion_events
            if event.get("kind") == "turn.settled"
            and (event.get("payload") or {}).get("passed") is False
        }
        member_messages = [
            event for event in discussion_events
            if event.get("kind") == "message.member"
            and str(event.get("event_id") or "") in committed_ids
        ]
        self._refresh_pending_approvals()
        room_actors = {
            str(member.get("member_id") or "") for member in members
        } | {
            str(member.get("handle") or "") for member in members
        } | {
            str(member.get("profile") or "") for member in members
        }
        pending_ids = sorted(
            {
                str(row.get("id"))
                for row in self._pending_approvals
                if str(row.get("actor") or "") in room_actors
            },
            key=lambda value: int(value) if value.isdigit() else 0,
        )
        action_lines: list[str] = []
        action_re = re.compile(
            r"@user\b|\baction needed\b|\bneeds your\b|\bplease (?:confirm|decide|choose|advise)\b|\bshould i\b",
            re.IGNORECASE,
        )
        if member_messages and not pending_ids:
            latest_committed = member_messages[-1]
            latest_actor = str((latest_committed.get("actor") or {}).get("id") or "")
            for raw_line in str((latest_committed.get("payload") or {}).get("text") or "").splitlines():
                line = " ".join(raw_line.split())
                if not action_re.search(line):
                    continue
                if re.search(r"#\d+|\bapproval\b|\bagentctl\b|\bPR\b|\bCI\b", line):
                    continue
                cleaned = re.sub(r"@[A-Za-z0-9][A-Za-z0-9._:-]*", "", line).strip()
                cleaned = re.sub(r"(?i)^action needed from you\s*[:—-]\s*", "", cleaned).strip()
                if cleaned:
                    action_lines.append(cleaned[:220])
            if latest_actor == str(manager.get("member_id")) and action_lines:
                return
        if not pending_ids and not action_lines:
            return
        lines = ["Action needed from you:"]
        if pending_ids:
            for approval_id in pending_ids:
                lines.append(f"- Approval #{approval_id} — use the Allow once / Deny card above.")
        else:
            for line in action_lines[:2]:
                lines.append(f"- {line}")
        text = "\n".join(lines)[:600]
        self._append(
            store, placement, room, members, manager, discussion_id, thread_id, source_seq,
            event_id=final_id,
            task_id=f"overseer-final:{self._digest(room['room_id'], discussion_id)[:24]}",
            text=text,
        )

    @staticmethod
    def _member_name(members: list[dict], member_id) -> str:
        for member in members:
            if str(member.get("member_id")) == str(member_id):
                return str(member.get("display_name") or member.get("handle") or member_id).capitalize() \
                    if str(member.get("handle") or "").islower() else str(
                        member.get("display_name") or member.get("handle") or member_id)
        return str(member_id).capitalize()

    @staticmethod
    def _digest(*parts) -> str:
        return hashlib.sha256("\0".join(str(part) for part in parts).encode("utf-8")).hexdigest()

    def _append(self, store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                *, event_id, task_id, text) -> None:
        from gateway import hosted_rooms

        room_id = str(room["room_id"])
        member_id = str(manager.get("member_id"))
        member_index = 0
        for index, member in enumerate(members):
            if str(member.get("member_id")) == member_id:
                member_index = min(index, 5)
                break
        member_digest = hashlib.sha256(
            f"{member_id}\0{manager.get('profile')}\0{manager.get('handle')}\0"
            f"{json.dumps(manager.get('target') or {'kind': 'local', 'profile': manager.get('profile')}, sort_keys=True, separators=(',', ':'))}"
            .encode("utf-8")
        ).hexdigest()[:24]
        turn_id = f"d{source_seq}.r0.p{member_index}.s{source_seq}.m{member_digest}"
        payload = {
            "discussion_event_id": discussion_id,
            "member_id": member_id,
            "member_index": member_index,
            "round_index": 0,
            "task_id": task_id,
            "thread_id": thread_id,
            "turn_id": turn_id,
            "text": text,
        }
        actor = {"kind": "member", "id": member_id, "profile": str(manager.get("profile") or "")}
        try:
            hosted_rooms.append_event(
                store,
                placement=placement,
                room_id=room_id,
                event_id=event_id,
                kind="message.member",
                actor=actor,
                payload=payload,
                authority_gateway_id=str(room["authority_gateway_id"]),
                authority_epoch=int(room["authority_epoch"]),
            )
            _log(f"appended {event_id} to {room_id}: {text[:120]}")
        except hosted_rooms.EventConflictError:
            pass
        except Exception as exc:
            _log(f"append failed for {room_id} {event_id}: {exc!r}")

    def run(self) -> None:
        _log("thread started")
        while True:
            try:
                self.tick()
            except Exception:
                _log(f"tick failed:\n{traceback.format_exc()}")
            time.sleep(_POLL)


class _ControllerApprovalEntry:
    """Queue-compatible pending approval for controller-gated worker actions."""
    def __init__(self, data: dict) -> None:
        self.owner = None
        self.controller_approval_id = data.get("controller_approval_id")
        self.identity = "controller"
        self.event = threading.Event()
        self.data = dict(data)
        self.card_deny_only = False
        self.authority = {"approvers": ["*"]}
        self.settle = None
        self.observers = []
        self.result = None
        self.reason = None
        self.cancelled = None
        self.expired = False


def _install_approval_bridge(handler: _Overseer) -> None:
    """Expose controller approvals as native direct-chat approval cards."""
    from approval import gate

    gate._manager_overseer_handler = handler
    if getattr(gate, "_manager_overseer_approval_patched", False):
        return
    original_list = gate.list_gateway_approvals
    original_resolve = gate.resolve_gateway_approval
    original_resolve_card = gate.resolve_gateway_approval_card

    def list_gateway_approvals(session_key: str) -> list[dict]:
        live_handler = getattr(gate, "_manager_overseer_handler", None)
        if live_handler is not None:
            try:
                live_handler._sync_direct_session(str(session_key), notify=False)
            except Exception:
                _log(f"list approval sync failed:\n{traceback.format_exc()}")
        return original_list(session_key)

    def resolve_gateway_approval(session_key: str, choice: str, resolve_all: bool = False,
                                 reason=None, request_id=None) -> int:
        req = str(request_id or "")
        if req.startswith("controller-approval:"):
            live_handler = getattr(gate, "_manager_overseer_handler", None)
            if live_handler is not None:
                return live_handler.resolve_controller_approval(str(session_key), str(choice), req)
        if resolve_all:
            live_handler = getattr(gate, "_manager_overseer_handler", None)
            count = 0
            if live_handler is not None:
                with gate._lock:
                    entries = [e for e in (gate._gateway_queues.get(str(session_key)) or [])
                               if getattr(e, "controller_approval_id", None) is not None]
                for entry in entries:
                    count += live_handler.resolve_controller_approval(
                        str(session_key), str(choice), str((entry.data or {}).get("request_id") or ""))
            return count + original_resolve(session_key, choice, resolve_all=True, reason=reason, request_id=None)
        return original_resolve(session_key, choice, resolve_all=resolve_all, reason=reason, request_id=request_id)

    def resolve_gateway_approval_card(session_key: str, choice: str, request_id: str, **kwargs) -> int:
        req = str(request_id or "")
        if req.startswith("controller-approval:"):
            live_handler = getattr(gate, "_manager_overseer_handler", None)
            if live_handler is not None:
                return live_handler.resolve_controller_approval(str(session_key), str(choice), req)
        return original_resolve_card(session_key, choice, request_id, **kwargs)

    gate.list_gateway_approvals = list_gateway_approvals
    gate.resolve_gateway_approval = resolve_gateway_approval
    gate.resolve_gateway_approval_card = resolve_gateway_approval_card
    # Some modules imported these functions by value before the plugin loaded.
    for modname, attrs in (
        ("gateway.session_pending_controls", (("list_gateway_approvals", list_gateway_approvals), ("resolve_gateway_approval", resolve_gateway_approval))),
        ("gateway.relay.prompt_resolvers", (("resolve_gateway_approval_card", resolve_gateway_approval_card),)),
    ):
        try:
            mod = importlib.import_module(modname)
            for attr, fn in attrs:
                if hasattr(mod, attr):
                    setattr(mod, attr, fn)
        except Exception:
            pass
    gate._manager_overseer_approval_patched = True
    _log("direct-chat approval-card bridge installed")


def _install_patches(handler: _Overseer) -> None:
    """Expose controller approvals as native app approval cards and route Allow/Deny clicks."""
    from tui_gateway.hosted_room_service import HostedRoomService

    HostedRoomService._manager_overseer_handler = handler
    try:
        _install_approval_bridge(handler)
    except Exception:
        _log(f"approval bridge install failed:\n{traceback.format_exc()}")
    if getattr(HostedRoomService, "_manager_overseer_patched", False):
        return
    original_status = HostedRoomService.status
    original_approve = HostedRoomService.approve_room_task

    def status(self, room_id=None):
        result = original_status(self, room_id)
        live_handler = getattr(HostedRoomService, "_manager_overseer_handler", None)
        if live_handler is not None and room_id is not None:
            try:
                result = live_handler.decorate_status(self, str(room_id), result)
            except Exception:
                _log(f"decorate_status failed:\n{traceback.format_exc()}")
        return result

    def approve_room_task(self, room_id, *, member_id, task_id, execution_generation, choice, request_id=None):
        req = str(request_id or "")
        if req.startswith("controller-approval:"):
            live_handler = getattr(HostedRoomService, "_manager_overseer_handler", None)
            if live_handler is not None:
                return live_handler.approve_controller(
                    self, room_id, member_id, task_id, execution_generation, choice, req
                )
        return original_approve(
            self, room_id=room_id, member_id=member_id, task_id=task_id,
            execution_generation=execution_generation, choice=choice, request_id=request_id,
        )

    HostedRoomService.status = status
    HostedRoomService.approve_room_task = approve_room_task
    HostedRoomService._manager_overseer_patched = True
    _log("HostedRoomService approval-card patches installed")


def register(ctx) -> None:  # noqa: ARG001 - Hermes plugin API
    global _STARTED
    # Only run inside the long-lived gateway process, never in short CLI invocations.
    if "gateway" not in sys.argv:
        return
    with _LOCK:
        if _STARTED:
            return
        _STARTED = True
    overseer = _Overseer()
    try:
        _install_patches(overseer)
    except Exception:
        _log(f"patch install failed:\n{traceback.format_exc()}")
    thread = threading.Thread(target=overseer.run, name="manager-overseer", daemon=True)
    thread.start()
