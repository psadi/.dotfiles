"""Manager Overseer — timely Manager acknowledgement/progress messages in Group Chats.

Hosted Group Chat rooms run member turns sequentially in roster order. That means a
long-running Coder/Planner/Researcher turn leaves the user with no visible reply until it
finishes, regardless of where Manager sits in the roster. This Chief-only plugin watches
hosted rooms from inside the gateway process and appends *uncommitted* Manager
``message.member`` events to the room log:

- one immediate acknowledgement when a new user message starts a discussion, promising findings,
  effort and the HITL approval gate;
- sparse milestone heartbeats while a member task is running (2m, 5m, 10m, 20m, 30m, 45m, 60m,
  then every 15m), never a fixed ticker and never duplicate messages across reloads.

Uncommitted member events are rendered by the apps but ignored by the Discussion planner
(only messages referenced by ``turn.settled`` enter the model transcript), so they never
alter scheduling or consume member turns.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import traceback
from pathlib import Path

_STARTED = False
_LOCK = threading.Lock()
_POLL = float(os.environ.get("HERMES_MANAGER_OVERSEER_POLL", "2"))
# Milestone-based heartbeats instead of a fixed ticker: first update after 2m, then
# 5m, 10m, 20m, 30m, 45m, 60m, then every 15m. One message per crossed milestone.
_THRESHOLDS = (120, 300, 600, 1200, 1800, 2700, 3600)
_LOG_PATH = Path("/opt/data/plugin-data/manager-overseer/overseer.log")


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


def _is_overseer_event(event: dict) -> bool:
    if event.get("kind") != "message.member":
        return False
    payload = event.get("payload") or {}
    return str(payload.get("task_id") or "").startswith("overseer-")


class _Overseer:
    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], dict] = {}
        self._loop = None
        self._ready = False

    def tick(self) -> None:
        from gateway import hosted_rooms
        from tui_gateway.hosted_room_service import live_room_services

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
            state = {"discussion_id": discussion_id, "last_progress": 0.0, "active": False}
            self._seen[key] = state
        elif state.get("discussion_id") != discussion_id:
            state.update({"discussion_id": discussion_id, "last_progress": 0.0, "active": False})
        discussion_events = [
            event for event in events
            if (event.get("payload") or {}).get("discussion_event_id") == discussion_id
        ]
        terminal = any(
            event.get("kind") == "room.activity"
            and (event.get("payload") or {}).get("discussion_event_id") == discussion_id
            and (event.get("payload") or {}).get("status") in {"settled", "bounded"}
            for event in events
        )
        if terminal:
            state["active"] = False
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
            and str((event.get("payload") or {}).get("task_id") or "").startswith("overseer-ack")
            for event in discussion_events
        )
        active_member = next(
            (item for item in activity if item.get("status") == "running"),
            None,
        )
        active_id = str(active_member.get("member_id")) if active_member is not None else ""
        active_name = self._member_name(members, active_id) if active_id else ""

        if not has_ack:
            if active_member is not None and active_id != manager_id:
                text = (
                    "Received — I'm assessing the findings, effort, risk and approval gate. "
                    f"{active_name} is investigating now; I'll report back with a concise summary and "
                    "won't run any external changes without your approval."
                )
            elif active_member is not None:
                text = (
                    "Received — I'm assessing the findings, effort, risk and approval gate now. "
                    "I'll report back with a concise summary and won't run any external changes without your approval."
                )
            else:
                text = (
                    "Received — I'm overseeing this request and will report findings, effort and any approval gate. "
                    "No external changes will run without your approval."
                )
            self._append(
                store, placement, room, members, manager, discussion_id, thread_id, source_seq,
                event_id=f"overseer-ack:{self._digest(room_id, discussion_id)[:32]}",
                task_id=f"overseer-ack:{self._digest(room_id, discussion_id)[:24]}",
                text=text,
            )
            state["last_progress"] = time.time()
            return

        if not active_member:
            return
        now = time.time()
        started = active_member.get("started_at") or now
        try:
            elapsed = max(0.0, now - float(started))
        except Exception:
            elapsed = 0.0
        if elapsed < _THRESHOLDS[0]:
            return
        if elapsed >= _THRESHOLDS[-1]:
            milestone = _THRESHOLDS[-1] + int(elapsed // 900) * 900
        else:
            milestone = max(value for value in _THRESHOLDS if value <= elapsed)
        # One deterministic message per (discussion, active attempt, milestone). Existing room
        # events are checked first so plugin reloads/restarts never duplicate a heartbeat.
        existing_ids = {str(event.get("event_id") or "") for event in discussion_events}
        progress_id = "overseer-progress:" + self._digest(
            room_id, discussion_id, active_id, str(active_member.get("started_at") or ""), milestone
        )[:32]
        if progress_id in existing_ids:
            return
        tool = active_member.get("tool")
        text = f"Progress update: {active_name} is still working ({_elapsed(elapsed)})."
        if tool:
            text += f" Currently running: {tool}."
        text += " No blocker reported; next update only at the next milestone or when there are findings."
        self._append(
            store, placement, room, members, manager, discussion_id, thread_id, source_seq,
            event_id=progress_id,
            task_id=f"overseer-progress:{self._digest(room_id, discussion_id)[:24]}",
            text=text,
        )
        state["last_progress"] = now
        state["active_member"] = active_id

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
        approvals: dict[str, str] = {}
        action_lines: list[str] = []
        approval_re = re.compile(
            r"(?:APPROVAL_REQUIRED\s*#?|approval\s*#|agentctl\s+(?:approve|deny)\s+)(\d+)", re.IGNORECASE
        )
        action_re = re.compile(
            r"@user\b|\baction needed\b|\bneeds your\b|\bwaiting on approval\b|\bplease (?:confirm|decide|advise)\b",
            re.IGNORECASE,
        )
        for event in member_messages:
            text = str((event.get("payload") or {}).get("text") or "")
            for raw_line in text.splitlines():
                line = " ".join(raw_line.split())
                if not line:
                    continue
                for match in approval_re.finditer(line):
                    # Keep the latest mention of each approval id as its context.
                    approvals[match.group(1)] = line[:300]
                if action_re.search(line):
                    action_lines.append(line[:300])
        lines = ["Action needed from you:"]
        if approvals:
            for approval_id, note in approvals.items():
                lines.append(
                    f"- Approval #{approval_id} is pending. Run `agentctl approve {approval_id}` to allow it "
                    f"or `agentctl deny {approval_id}` to refuse."
                )
                if note:
                    lines.append(f"  Context: {note}")
            for line in action_lines[:4]:
                cleaned = re.sub(r"^@user\s+", "", line, flags=re.IGNORECASE).strip()
                if cleaned and not any(f"#{aid}" in cleaned for aid in approvals):
                    lines.append(f"- {cleaned}")
        elif action_lines:
            for line in action_lines[:6]:
                cleaned = re.sub(r"^@user\s+", "", line, flags=re.IGNORECASE).strip()
                if cleaned:
                    lines.append(f"- {cleaned}")
        else:
            lines = ["Action needed from you: none right now. No external changes will run without your approval."]
        text = "\n".join(lines)[:1800]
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
    thread = threading.Thread(target=overseer.run, name="manager-overseer", daemon=True)
    thread.start()
