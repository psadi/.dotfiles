#!/usr/bin/env python3
"""Cluster controller + scale-to-zero runner.

Endpoints (agent token except /health, /runner/*):
  GET/POST /todos, /audit, /approvals, /approvals/<id>, /approvals/<id>/approve|deny
  POST /dispatch  (role: secretary|manager|coder)
  * /runner/<role>/...  - scale worker 0->1, wait for /health, proxy to worker HTTPS API

Workers (`secretary`=Secretary, `manager`=Manager, `coder`=Coder) run as replicas 0 when
idle. The runner tracks in-flight requests per role and scales a role to 0 after
RUNNER_IDLE_SECONDS (default 600s) with no active requests and no pending approvals.
"""
import datetime
import http.client
import json
import os
import re
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB = "/data/controller.db"
TOKEN = os.environ.get("AGENT_TOKEN", "")
IDLE_SECONDS = int(os.environ.get("RUNNER_IDLE_SECONDS", "600"))
NAMESPACE = os.environ.get("RUNNER_NAMESPACE", "hermes")
CA_PATH = os.environ.get("WORKER_CA_PATH", "/etc/hermes-tls/ca.crt")
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
KUBE_API = "https://kubernetes.default.svc"

ROLES = {
    "secretary": {
        "deployment": "secretary",
        "host": "secretary.hermes.svc.cluster.local",
        "actor": "secretary",
        "run_url": "http://secretary:8080/run",
    },
    "manager": {
        "deployment": "manager",
        "host": "manager.hermes.svc.cluster.local",
        "actor": "manager",
        "run_url": "http://manager:8080/run",
    },
    "coder": {
        "deployment": "coder",
        "host": "coder.hermes.svc.cluster.local",
        "actor": "coder",
        "run_url": "http://coder:8080/run",
    },
}
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
}
_STATE_LOCK = threading.Lock()
_ROLE_LOCKS = {role: threading.Lock() for role in ROLES}
_STATE = {
    role: {"active": 0, "last_used": time.time(), "ready": False}
    for role in ROLES
}

WARM_ROLES = {
    r.strip() for r in os.environ.get("RUNNER_WARM_ROLES", "").split(",")
    if r.strip() in ROLES
}


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def db():
    c = sqlite3.connect(DB, timeout=20)
    c.execute("CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT, detail TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS todos(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, status TEXT DEFAULT 'open', created TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, action TEXT, detail TEXT, status TEXT DEFAULT 'pending', created TEXT)")
    cols = {r[1] for r in c.execute("PRAGMA table_info(approvals)").fetchall()}
    for name, decl in (("fingerprint", "TEXT DEFAULT ''"), ("consumed", "INTEGER DEFAULT 0"), ("decided", "TEXT")):
        if name not in cols:
            c.execute(f"ALTER TABLE approvals ADD COLUMN {name} {decl}")
    c.commit()
    return c


def approval_row(r):
    return {
        "id": r[0], "actor": r[1], "action": r[2], "detail": r[3],
        "status": r[4], "created": r[5], "fingerprint": r[6],
        "consumed": bool(r[7]), "decided": r[8],
    }


def _kube_request(method, path, body=None):
    token = open(f"{SA_DIR}/token", encoding="utf-8").read().strip()
    ctx = ssl.create_default_context(cafile=f"{SA_DIR}/ca.crt")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/merge-patch+json"
    req = urllib.request.Request(KUBE_API + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else {}


def _deployment_replicas(role):
    deployment = ROLES[role]["deployment"]
    try:
        dep = _kube_request(
            "GET",
            f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{deployment}",
        )
        return int((dep.get("spec") or {}).get("replicas", 1))
    except Exception as exc:
        print(f"runner: read replicas {role} failed: {exc}", flush=True)
        return None


def _scale(role, replicas):
    deployment = ROLES[role]["deployment"]
    _kube_request(
        "PATCH",
        f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/{deployment}",
        {"spec": {"replicas": int(replicas)}},
    )


def _worker_health(role):
    host = ROLES[role]["host"]
    try:
        ctx = ssl.create_default_context(cafile=CA_PATH)
        req = urllib.request.Request(f"https://{host}:8443/health")
        with urllib.request.urlopen(req, timeout=5, context=ctx) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode() or "{}")
            return data.get("status") == "ok"
    except Exception:
        return False


def _pending_approval(role):
    try:
        c = db()
        row = c.execute(
            "SELECT 1 FROM approvals WHERE actor=? AND status='pending' LIMIT 1",
            (ROLES[role]["actor"],),
        ).fetchone()
        c.close()
        return row is not None
    except Exception:
        return False


def _audit_event(actor, action, detail):
    try:
        c = db()
        c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), actor, action, detail[:1000]))
        c.commit()
        c.close()
    except Exception:
        pass


def _begin_request(role):
    with _STATE_LOCK:
        _STATE[role]["active"] += 1
        _STATE[role]["last_used"] = time.time()


def _end_request(role):
    with _STATE_LOCK:
        _STATE[role]["active"] = max(0, _STATE[role]["active"] - 1)
        _STATE[role]["last_used"] = time.time()


def ensure_ready(role, timeout_s=180):
    with _ROLE_LOCKS[role]:
        if _STATE[role]["ready"] and _worker_health(role):
            return True
        with _STATE_LOCK:
            _STATE[role]["ready"] = False
        try:
            print(f"runner: scaling {role} up", flush=True)
            _scale(role, 1)
        except Exception as exc:
            print(f"runner: scale up {role} failed: {exc}", flush=True)
            return False
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if _worker_health(role):
                with _STATE_LOCK:
                    _STATE[role]["ready"] = True
                    _STATE[role]["last_used"] = time.time()
                print(f"runner: {role} ready", flush=True)
                _audit_event("runner", "scale_up", role)
                return True
            time.sleep(2)
        print(f"runner: {role} readiness timed out", flush=True)
        return False


def _reconcile_roles():
    """Adopt workers started outside the runner (for example by backup)."""
    for role in list(ROLES):
        with _STATE_LOCK:
            if _STATE[role]["active"] > 0:
                continue
        replicas = _deployment_replicas(role)
        if replicas is None:
            continue
        if replicas == 0:
            with _STATE_LOCK:
                if _STATE[role]["ready"]:
                    _STATE[role]["ready"] = False
            continue
        healthy = _worker_health(role)
        adopted = False
        with _STATE_LOCK:
            if _STATE[role]["active"] > 0:
                continue
            if healthy and not _STATE[role]["ready"]:
                _STATE[role]["ready"] = True
                _STATE[role]["last_used"] = time.time()
                adopted = True
            elif not healthy and _STATE[role]["ready"]:
                _STATE[role]["ready"] = False
        if adopted:
            print(f"runner: adopted running {role} worker", flush=True)


def _idle_reaper():
    while True:
        try:
            _reconcile_roles()
        except Exception as exc:
            print(f"runner: reconcile failed: {exc}", flush=True)
        time.sleep(15)
        for role in list(ROLES):
            if role in WARM_ROLES:
                continue
            with _STATE_LOCK:
                st = _STATE[role]
                active, last_used, ready = st["active"], st["last_used"], st["ready"]
            if active > 0 or not ready or (time.time() - last_used) < IDLE_SECONDS:
                continue
            if _pending_approval(role):
                continue
            with _ROLE_LOCKS[role]:
                with _STATE_LOCK:
                    active = _STATE[role]["active"]
                    last_used = _STATE[role]["last_used"]
                    ready = _STATE[role]["ready"]
                if active > 0 or not ready or (time.time() - last_used) < IDLE_SECONDS:
                    continue
                try:
                    print(f"runner: scaling {role} down (idle)", flush=True)
                    _scale(role, 0)
                    with _STATE_LOCK:
                        _STATE[role]["ready"] = False
                    _audit_event("runner", "scale_down", role)
                except Exception as exc:
                    print(f"runner: scale down {role} failed: {exc}", flush=True)


def _warm_keeper():
    while True:
        for role in sorted(WARM_ROLES):
            try:
                replicas = _deployment_replicas(role)
                if replicas is None:
                    continue
                if replicas == 0 or not _worker_health(role):
                    if ensure_ready(role):
                        print(f"runner: warm {role} ready", flush=True)
            except Exception as exc:
                print(f"runner: warm keeper {role} failed: {exc}", flush=True)
        time.sleep(15)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _auth(self):
        if not TOKEN:
            return True
        if self.headers.get("X-Agent-Token", "") == TOKEN:
            return True
        self._send(401, {"error": "unauthorized"})
        return False

    def _read(self):
        n = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(n) or b"{}")

    def _handle_runner(self, method):
        parsed = self.path.split("?", 1)
        path = parsed[0]
        query = ("?" + parsed[1]) if len(parsed) > 1 else ""
        match = re.fullmatch(r"/runner/([a-z]+)(/.*)?", path)
        if not match or match.group(1) not in ROLES:
            return self._send(404, {"error": "unknown runner role"})
        role = match.group(1)
        rest = (match.group(2) or "/") + query
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else None
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in HOP_HEADERS and k.lower() != "accept-encoding"
        }
        _begin_request(role)
        try:
            if not ensure_ready(role):
                return self._send(503, {"error": {"message": f"{role} worker failed to become ready", "type": "runner_error"}})
            host = ROLES[role]["host"]
            ctx = ssl.create_default_context(cafile=CA_PATH)
            conn = http.client.HTTPSConnection(host, 8443, timeout=900, context=ctx)
            try:
                conn.request(method, rest, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() in HOP_HEADERS:
                        continue
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(data)
            finally:
                conn.close()
        except Exception as exc:
            try:
                self._send(502, {"error": {"message": f"runner proxy error: {exc}", "type": "runner_error"}})
            except Exception:
                pass
        finally:
            _end_request(role)

    def do_GET(self):
        if self.path == "/runner/status":
            with _STATE_LOCK:
                state = {role: dict(st) for role, st in _STATE.items()}
            replicas = {role: _deployment_replicas(role) for role in ROLES}
            return self._send(
                200,
                {"roles": state, "replicas": replicas, "idle_seconds": IDLE_SECONDS, "warm_roles": sorted(WARM_ROLES)},
            )
        if self.path.startswith("/runner/"):
            return self._handle_runner("GET")
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        if not self._auth():
            return
        c = db()
        if self.path == "/todos":
            rows = c.execute("SELECT id,text,status,created FROM todos ORDER BY id DESC").fetchall()
            return self._send(200, {"todos": [{"id": r[0], "text": r[1], "status": r[2], "created": r[3]} for r in rows]})
        if self.path == "/audit":
            rows = c.execute("SELECT id,ts,actor,action,detail FROM audit ORDER BY id DESC LIMIT 100").fetchall()
            return self._send(200, {"audit": [{"id": r[0], "ts": r[1], "actor": r[2], "action": r[3], "detail": r[4]} for r in rows]})
        if self.path == "/approvals":
            rows = c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals ORDER BY id DESC LIMIT 100").fetchall()
            return self._send(200, {"approvals": [approval_row(r) for r in rows]})
        m = re.fullmatch(r"/approvals/(\d+)", self.path)
        if m:
            r = c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals WHERE id=?", (int(m.group(1)),)).fetchone()
            if not r:
                return self._send(404, {"error": "not found"})
            return self._send(200, {"approval": approval_row(r)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path.startswith("/runner/"):
            return self._handle_runner("POST")
        if not self._auth():
            return
        try:
            body = self._read()
        except Exception:
            return self._send(400, {"error": "invalid json"})
        c = db()
        if self.path == "/dispatch":
            role = body.get("role", "")
            q = body.get("query", "")
            if role not in ROLES:
                return self._send(400, {"error": "unknown role"})
            if not isinstance(q, str) or not q.strip():
                return self._send(400, {"error": "query required"})
            c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), "chief", "dispatch", role + ": " + q[:300]))
            c.commit()
            _begin_request(role)
            try:
                if not ensure_ready(role):
                    return self._send(503, {"ok": False, "role": role, "error": "worker failed to become ready"})
                req = urllib.request.Request(
                    ROLES[role]["run_url"],
                    data=json.dumps({"query": q, "timeout": int(body.get("timeout", 300))}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                try:
                    res = json.loads(urllib.request.urlopen(req, timeout=360).read().decode())
                    c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), role, "result", (res.get("output") or res.get("error") or "")[:500]))
                    c.commit()
                    return self._send(200, res)
                except Exception as e:
                    return self._send(502, {"ok": False, "role": role, "error": str(e)})
            finally:
                _end_request(role)
        if self.path == "/todos":
            text = body.get("text", "")
            if not text.strip():
                return self._send(400, {"error": "text required"})
            c.execute("INSERT INTO todos(text,status,created) VALUES(?,?,?)", (text, "open", now()))
            c.commit()
            return self._send(200, {"ok": True})
        if self.path == "/approvals":
            actor = str(body.get("actor", "agent"))[:80]
            action = str(body.get("action", ""))[:200]
            detail = str(body.get("detail", ""))[:2000]
            fp = str(body.get("fingerprint", ""))[:128]
            cur = c.execute("INSERT INTO approvals(actor,action,detail,status,created,fingerprint,consumed) VALUES(?,?,?,?,?,?,0)", (actor, action, detail, "pending", now(), fp))
            c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), actor, "approval_requested", f"#{cur.lastrowid} {action}"))
            c.commit()
            return self._send(200, {"ok": True, "id": cur.lastrowid, "status": "pending"})
        if self.path == "/approvals/request":
            actor = str(body.get("actor", "agent"))[:80]
            action = str(body.get("action", ""))[:200]
            detail = str(body.get("detail", ""))[:2000]
            fp = str(body.get("fingerprint", ""))[:128]
            if not action or not fp:
                return self._send(400, {"error": "action and fingerprint required"})
            row = c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals WHERE actor=? AND action=? AND fingerprint=? ORDER BY id DESC LIMIT 1", (actor, action, fp)).fetchone()
            if row:
                rid, status, consumed = row[0], row[4], row[7]
                if status == "approved" and not consumed:
                    c.execute("UPDATE approvals SET consumed=1 WHERE id=?", (rid,))
                    c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), actor, "approval_consumed", f"#{rid} {action}"))
                    c.commit()
                    return self._send(200, {"ok": True, "id": rid, "status": "approved", "allowed": True})
                if status in ("pending", "denied"):
                    return self._send(200, {"ok": True, "id": rid, "status": status, "allowed": False})
            cur = c.execute("INSERT INTO approvals(actor,action,detail,status,created,fingerprint,consumed) VALUES(?,?,?,?,?,?,0)", (actor, action, detail, "pending", now(), fp))
            c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), actor, "approval_requested", f"#{cur.lastrowid} {action}"))
            c.commit()
            return self._send(200, {"ok": True, "id": cur.lastrowid, "status": "pending", "allowed": False})
        m = re.fullmatch(r"/approvals/(\d+)/(approve|deny)", self.path)
        if m:
            aid = int(m.group(1))
            decision = m.group(2)
            r = c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals WHERE id=?", (aid,)).fetchone()
            if not r:
                return self._send(404, {"error": "not found"})
            status = "approved" if decision == "approve" else "denied"
            c.execute("UPDATE approvals SET status=?, consumed=0, decided=? WHERE id=?", (status, now(), aid))
            c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)", (now(), "human", f"approval_{status}", f"#{aid} {r[2]}"))
            c.commit()
            row = c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals WHERE id=?", (aid,)).fetchone()
            return self._send(200, {"ok": True, "approval": approval_row(row)})
        self._send(404, {"error": "not found"})

    def do_PUT(self):
        if self.path.startswith("/runner/"):
            return self._handle_runner("PUT")
        self._send(404, {"error": "not found"})

    def do_PATCH(self):
        if self.path.startswith("/runner/"):
            return self._handle_runner("PATCH")
        self._send(404, {"error": "not found"})

    def do_DELETE(self):
        if self.path.startswith("/runner/"):
            return self._handle_runner("DELETE")
        self._send(404, {"error": "not found"})


if __name__ == "__main__":
    threading.Thread(target=_idle_reaper, daemon=True, name="runner-idle-reaper").start()
    if WARM_ROLES:
        threading.Thread(target=_warm_keeper, daemon=True, name="runner-warm-keeper").start()
    print(f"controller+runner listening on :8080; idle={IDLE_SECONDS}s; warm={sorted(WARM_ROLES)}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
