#!/usr/bin/env python3
import json, os, sqlite3, urllib.request, urllib.error, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
DB="/data/controller.db"; TOKEN=os.environ.get("AGENT_TOKEN","")
ROLES={"manager":"http://manager:8080/run","planner":"http://planner:8080/run","researcher":"http://researcher:8080/run"}
def db():
    c=sqlite3.connect(DB); c.execute("CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT, detail TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS todos(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, status TEXT DEFAULT 'open', created TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, action TEXT, detail TEXT, status TEXT DEFAULT 'pending', created TEXT)")
    return c
def now(): return datetime.datetime.utcnow().isoformat()+"Z"
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def _auth(self):
        if not TOKEN: return True
        if self.headers.get("X-Agent-Token","") == TOKEN: return True
        self._send(401,{"error":"unauthorized"}); return False
    def _send(self,code,obj):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def _read(self):
        n=int(self.headers.get("Content-Length","0")); return json.loads(self.rfile.read(n) or b"{}")
    def do_GET(self):
        if self.path=="/health": return self._send(200,{"status":"ok"})
        if not self._auth(): return
        c=db()
        if self.path=="/todos":
            rows=c.execute("SELECT id,text,status,created FROM todos ORDER BY id DESC").fetchall()
            return self._send(200,{"todos":[{"id":r[0],"text":r[1],"status":r[2],"created":r[3]} for r in rows]})
        if self.path=="/audit":
            rows=c.execute("SELECT id,ts,actor,action,detail FROM audit ORDER BY id DESC LIMIT 100").fetchall()
            return self._send(200,{"audit":[{"id":r[0],"ts":r[1],"actor":r[2],"action":r[3],"detail":r[4]} for r in rows]})
        if self.path=="/approvals":
            rows=c.execute("SELECT id,actor,action,detail,status,created FROM approvals ORDER BY id DESC LIMIT 100").fetchall()
            return self._send(200,{"approvals":[{"id":r[0],"actor":r[1],"action":r[2],"detail":r[3],"status":r[4],"created":r[5]} for r in rows]})
        self._send(404,{"error":"not found"})
    def do_POST(self):
        if not self._auth(): return
        try: body=self._read()
        except Exception: return self._send(400,{"error":"invalid json"})
        c=db()
        if self.path=="/dispatch":
            role=body.get("role",""); q=body.get("query","")
            if role not in ROLES: return self._send(400,{"error":"unknown role"})
            if not isinstance(q,str) or not q.strip(): return self._send(400,{"error":"query required"})
            c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)",(now(),"chief","dispatch",role+": "+q[:300])); c.commit()
            req=urllib.request.Request(ROLES[role],data=json.dumps({"query":q,"timeout":int(body.get("timeout",300))}).encode(),headers={"Content-Type":"application/json"})
            try:
                res=json.loads(urllib.request.urlopen(req,timeout=360).read().decode())
                c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)",(now(),role,"result",(res.get("output") or res.get("error") or "")[:500])); c.commit()
                return self._send(200,res)
            except Exception as e:
                return self._send(502,{"ok":False,"role":role,"error":str(e)})
        if self.path=="/todos":
            text=body.get("text","")
            if not text.strip(): return self._send(400,{"error":"text required"})
            c.execute("INSERT INTO todos(text,status,created) VALUES(?,?,?)",(text,"open",now())); c.commit(); return self._send(200,{"ok":True})
        if self.path=="/approvals":
            c.execute("INSERT INTO approvals(actor,action,detail,created) VALUES(?,?,?,?)",(body.get("actor","agent"),body.get("action",""),body.get("detail",""),now())); c.commit(); return self._send(200,{"ok":True})
        self._send(404,{"error":"not found"})
if __name__=="__main__":
    ThreadingHTTPServer(("0.0.0.0",8080),H).serve_forever()
