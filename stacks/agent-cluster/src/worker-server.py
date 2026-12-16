#!/usr/bin/env python3
import json, os, shlex, subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROLE = os.environ.get("AGENT_ROLE", "worker")
HOME = "/opt/data"
TOOLSETS = os.environ.get("AGENT_TOOLSETS", "")
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass
    def _send(self, code, obj):
        data = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if self.path == "/health": return self._send(200, {"status":"ok","role":ROLE})
        self._send(404, {"error":"not found"})
    def do_POST(self):
        if self.path != "/run": return self._send(404, {"error":"not found"})
        try:
            n = int(self.headers.get("Content-Length","0")); body = json.loads(self.rfile.read(n) or b"{}")
            query = body.get("query","")
            if not isinstance(query,str) or not query.strip(): return self._send(400, {"error":"query required"})
            timeout = int(body.get("timeout",300))
            env = os.environ.copy(); env["HERMES_HOME"]=HOME; env["HOME"]=HOME
            cmd = ["hermes","chat"]
            if TOOLSETS: cmd += ["-t", TOOLSETS]
            cmd += ["-q", query]
            p = subprocess.run(cmd, cwd=HOME, env=env, capture_output=True, text=True, timeout=timeout)
            return self._send(200, {"ok":p.returncode==0,"role":ROLE,"output":(p.stdout or "").strip(),"error":(p.stderr or "").strip()[-2000:]})
        except subprocess.TimeoutExpired: return self._send(504, {"ok":False,"role":ROLE,"error":"timeout"})
        except Exception as e: return self._send(500, {"ok":False,"role":ROLE,"error":str(e)})
if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT","8080"))), Handler).serve_forever()
