#!/usr/bin/env python3
"""Clear worker sessions paused by an interrupted turn after a gateway restart.

Read-only discovery of unknown admissions, then the worker's own fenced gateway RPC:
cancel queued retries first, resolve each unknown admission as interrupted. Safe to run
when nothing is stuck (exits immediately).
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import time

SOCKET = "/opt/data/gateway.sock"
DB = "/opt/data/state.db"


async def main() -> int:
    for _ in range(45):
        if os.path.exists(SOCKET):
            break
        await asyncio.sleep(2)
    try:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT DISTINCT target_session_id FROM session_admissions WHERE status='unknown'"
        ).fetchall()
        conn.close()
    except Exception as exc:
        print(f"startup-cleanup: state read failed: {exc}", flush=True)
        return 0
    session_ids = [str(row[0]) for row in rows if row and row[0]]
    if not session_ids:
        return 0
    from hermes_cli.gateway_client import connect_gateway

    for attempt in range(30):
        try:
            async with connect_gateway() as client:
                for session_id in session_ids:
                    try:
                        snapshot = await client.rpc("session.resume", session_id=session_id)
                        pending = snapshot.get("pending") or []
                        for row in pending:
                            if row.get("status") == "queued":
                                try:
                                    await client.rpc(
                                        "prompt.cancel", session_id=session_id,
                                        admission_id=row.get("admission_id"),
                                    )
                                except Exception as exc:
                                    print(f"startup-cleanup: cancel failed {session_id}: {exc}", flush=True)
                        for row in pending:
                            if row.get("status") == "unknown":
                                try:
                                    await client.rpc(
                                        "prompt.resolve_unknown", session_id=session_id,
                                        admission_id=row.get("admission_id"),
                                        execution_generation=row.get("execution_generation"),
                                    )
                                except Exception as exc:
                                    print(f"startup-cleanup: resolve failed {session_id}: {exc}", flush=True)
                        after = await client.rpc("session.resume", session_id=session_id)
                        remaining = [
                            (r.get("status"), r.get("admission_id")) for r in after.get("pending") or []
                        ]
                        print(f"startup-cleanup: cleared {session_id}; remaining={remaining}", flush=True)
                    except Exception as exc:
                        print(f"startup-cleanup: session {session_id} failed: {exc}", flush=True)
            return 0
        except Exception as exc:
            if attempt == 29:
                print(f"startup-cleanup: gateway unavailable: {exc}", flush=True)
                return 1
            await asyncio.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
