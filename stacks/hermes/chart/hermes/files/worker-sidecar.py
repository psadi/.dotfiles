#!/usr/bin/env python3
"""Per-worker pod sidecar.

Two independent listeners share this process:

* HTTP shim (default :8080): the controller's `/health` and `/run` API, forwarded to the
  pod's own Hermes API server on 127.0.0.1:8642. This keeps `agentctl dispatch` working
  while the single Hermes gateway process owns /opt/data.
* HTTPS RoomLink proxy (default :8443): forwards cross-machine Bot Mode room calls to the
  local Hermes API server. Hermes requires `room_link_url` to be HTTPS outside loopback;
  the cert is signed by the cluster-local CA mounted into the agent pods.

Environment:
  AGENT_ROLE, API_SERVER_KEY, API_PORT (8642), HTTP_SHIM_PORT (8080 or empty),
  ROOMLINK_TLS_PORT (8443 or empty), ROOMLINK_TLS_CERT, ROOMLINK_TLS_KEY
"""
from __future__ import annotations

import http.client
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROLE = os.environ.get("AGENT_ROLE", "worker")
API_HOST = os.environ.get("API_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("API_PORT", "8642"))
API_KEY = os.environ.get("API_SERVER_KEY", "")
HTTP_SHIM_PORT = int(os.environ.get("HTTP_SHIM_PORT", "8080") or "0")
TLS_PORT = int(os.environ.get("ROOMLINK_TLS_PORT", "8443") or "0")
TLS_CERT = os.environ.get("ROOMLINK_TLS_CERT", "/etc/worker-tls/tls.crt")
TLS_KEY = os.environ.get("ROOMLINK_TLS_KEY", "/etc/worker-tls/tls.key")
CLEANUP_INTERRUPTED = os.environ.get("CLEANUP_INTERRUPTED_SESSIONS", "") == "1"


# ---------------------------------------------------------------------------
# HTTP control shim (:8080)
# ---------------------------------------------------------------------------


class ShimHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(raw or b"{}")

    def _backend_healthy(self) -> bool:
        conn = http.client.HTTPConnection(API_HOST, API_PORT, timeout=2)
        try:
            headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
            conn.request("GET", "/health", headers=headers)
            resp = conn.getresponse()
            resp.read()
            return resp.status == 200
        except Exception:
            return False
        finally:
            conn.close()

    def do_GET(self):
        if self.path == "/health":
            if self._backend_healthy():
                return self._send(200, {"status": "ok", "role": ROLE})
            return self._send(503, {"status": "starting", "role": ROLE})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/run":
            return self._send(404, {"error": "not found"})
        try:
            body = self._read_json()
            query = body.get("query", "")
            if not isinstance(query, str) or not query.strip():
                return self._send(400, {"error": "query required"})
            timeout = int(body.get("timeout", 300))
            payload = json.dumps({
                "model": "hermes-agent",
                "messages": [{"role": "user", "content": query}],
            }).encode()
            req = urllib.request.Request(
                f"http://{API_HOST}:{API_PORT}/v1/chat/completions",
                data=payload,
                method="POST",
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=max(30, timeout + 30)) as resp:
                    data = json.loads(resp.read().decode())
                choices = data.get("choices") or []
                msg = (choices[0].get("message") if choices else {}) or {}
                content = msg.get("content")
                if not isinstance(content, str):
                    content = ""
                return self._send(200, {"ok": True, "role": ROLE, "output": content.strip(), "error": ""})
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[-2000:]
                return self._send(502, {"ok": False, "role": ROLE, "error": f"gateway HTTP {exc.code}: {detail}"})
            except TimeoutError:
                return self._send(504, {"ok": False, "role": ROLE, "error": "timeout"})
            except Exception as exc:
                return self._send(502, {"ok": False, "role": ROLE, "error": str(exc)})
        except Exception as exc:
            return self._send(500, {"ok": False, "role": ROLE, "error": str(exc)})


# ---------------------------------------------------------------------------
# HTTPS RoomLink reverse proxy (:8443 -> 127.0.0.1:8642)
# ---------------------------------------------------------------------------

_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length",
}


class RoomLinkProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _proxy(self, method: str) -> None:
        try:
            n = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            n = 0
        body = self.rfile.read(n) if n > 0 else None
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in _HOP_BY_HOP
        }
        conn = http.client.HTTPConnection(API_HOST, API_PORT, timeout=900)
        try:
            conn.request(method, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                lk = k.lower()
                if lk in _HOP_BY_HOP:
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(data)
        except Exception as exc:
            msg = json.dumps({"error": {"message": f"roomlink proxy error: {exc}", "type": "server_error"}}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
        finally:
            conn.close()

    def do_GET(self):
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    def do_PUT(self):
        self._proxy("PUT")

    def do_PATCH(self):
        self._proxy("PATCH")

    def do_DELETE(self):
        self._proxy("DELETE")

    def do_HEAD(self):
        self._proxy("HEAD")

    def do_OPTIONS(self):
        self._proxy("OPTIONS")


def _run_startup_cleanup() -> None:
    env_cmd = [
        "env", "HERMES_HOME=/opt/data", "HOME=/opt/data",
        "/opt/hermes/.venv/bin/python3", "/opt/worker/cleanup.py",
    ]
    if os.path.exists("/usr/bin/setpriv"):
        cmd = ["/usr/bin/setpriv", "--reuid=1000", "--regid=1000", "--clear-groups", *env_cmd]
    else:
        runuser = "/usr/sbin/runuser" if os.path.exists("/usr/sbin/runuser") else "runuser"
        cmd = [runuser, "-u", "hermes", "--", *env_cmd]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=150)
        for line in ((result.stdout or "") + (result.stderr or "")).splitlines():
            if line.strip():
                print(f"worker-sidecar: {line}", flush=True)
    except Exception as exc:
        print(f"worker-sidecar: startup cleanup failed: {exc}", flush=True)


def _cleanup_watcher() -> None:
    last_sig = None
    while True:
        try:
            pid_path = "/opt/data/gateway.pid"
            sig = (os.path.getmtime(pid_path), os.path.getsize(pid_path))
            if last_sig is None:
                last_sig = sig
                _run_startup_cleanup()
            elif sig != last_sig:
                last_sig = sig
                time.sleep(2)
                _run_startup_cleanup()
        except FileNotFoundError:
            pass
        except Exception:
            pass
        time.sleep(2)


def main() -> int:
    servers = []
    if HTTP_SHIM_PORT:
        shim = ThreadingHTTPServer(("0.0.0.0", HTTP_SHIM_PORT), ShimHandler)
        servers.append(("http", shim))
    if TLS_PORT:
        proxy = ThreadingHTTPServer(("0.0.0.0", TLS_PORT), RoomLinkProxyHandler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        proxy.socket = ctx.wrap_socket(proxy.socket, server_side=True)
        servers.append(("https", proxy))
    if not servers:
        print("worker-sidecar: nothing enabled", flush=True)
        return 1
    for label, srv in servers:
        threading.Thread(target=srv.serve_forever, daemon=True, name=f"worker-sidecar-{label}").start()
        print(f"worker-sidecar: {ROLE} {label} listening on {srv.server_address}", flush=True)
    if CLEANUP_INTERRUPTED:
        threading.Thread(target=_cleanup_watcher, daemon=True, name="worker-cleanup").start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
