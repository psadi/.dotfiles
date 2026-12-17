#!/usr/bin/env python3
import json, os, re, sqlite3, urllib.request, urllib.error, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
DB="/data/controller.db"; TOKEN=os.environ.get("AGENT_TOKEN","")
ROLES={
    "manager":"http://manager:8080/run",
    "planner":"http://planner:8080/run",
    "researcher":"http://researcher:8080/run",
    "coder":"http://coder:8080/run",
}
def now(): return datetime.datetime.utcnow().isoformat()+"Z"

def db():
    c=sqlite3.connect(DB)
    c.execute("CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT, detail TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS todos(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, status TEXT DEFAULT 'open', created TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT, action TEXT, detail TEXT, status TEXT DEFAULT 'pending', created TEXT)")
    cols={r[1] for r in c.execute("PRAGMA table_info(approvals)").fetchall()}
    for name,decl in (("fingerprint","TEXT DEFAULT ''"),("consumed","INTEGER DEFAULT 0"),("decided","TEXT")):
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
    def _audit(self,c,actor,action,detail):
        c.execute("INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)",(now(),actor,action,detail[:1000]))
    def _get_approval(self,c,aid):
        return c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals WHERE id=?",(aid,)).fetchone()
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
            rows=c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals ORDER BY id DESC LIMIT 100").fetchall()
            return self._send(200,{"approvals":[approval_row(r) for r in rows]})
        m=re.fullmatch(r"/approvals/(\d+)",self.path)
        if m:
            r=self._get_approval(c,int(m.group(1)))
            if not r: return self._send(404,{"error":"not found"})
            return self._send(200,{"approval":approval_row(r)})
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
            actor=str(body.get("actor","agent"))[:80]
            action=str(body.get("action",""))[:200]
            detail=str(body.get("detail",""))[:2000]
            fp=str(body.get("fingerprint",""))[:128]
            cur=c.execute("INSERT INTO approvals(actor,action,detail,status,created,fingerprint,consumed) VALUES(?,?,?,?,?,?,0)",
                          (actor,action,detail,"pending",now(),fp))
            self._audit(c,actor,"approval_requested",f"#{cur.lastrowid} {action}")
            c.commit()
            return self._send(200,{"ok":True,"id":cur.lastrowid,"status":"pending"})
        if self.path=="/approvals/request":
            actor=str(body.get("actor","agent"))[:80]
            action=str(body.get("action",""))[:200]
            detail=str(body.get("detail",""))[:2000]
            fp=str(body.get("fingerprint",""))[:128]
            if not action or not fp:
                return self._send(400,{"error":"action and fingerprint required"})
            row=c.execute("SELECT id,actor,action,detail,status,created,fingerprint,consumed,decided FROM approvals WHERE actor=? AND action=? AND fingerprint=? ORDER BY id DESC LIMIT 1",
                          (actor,action,fp)).fetchone()
            if row:
                rid,status,consumed=row[0],row[4],row[7]
                if status=="approved" and not consumed:
                    c.execute("UPDATE approvals SET consumed=1 WHERE id=?",(rid,))
                    self._audit(c,actor,"approval_consumed",f"#{rid} {action}")
                    c.commit()
                    return self._send(200,{"ok":True,"id":rid,"status":"approved","allowed":True})
                if status in ("pending","denied"):
                    return self._send(200,{"ok":True,"id":rid,"status":status,"allowed":False})
            cur=c.execute("INSERT INTO approvals(actor,action,detail,status,created,fingerprint,consumed) VALUES(?,?,?,?,?,?,0)",
                          (actor,action,detail,"pending",now(),fp))
            self._audit(c,actor,"approval_requested",f"#{cur.lastrowid} {action}")
            c.commit()
            return self._send(200,{"ok":True,"id":cur.lastrowid,"status":"pending","allowed":False})
        m=re.fullmatch(r"/approvals/(\d+)/(approve|deny)",self.path)
        if m:
            aid=int(m.group(1)); decision=m.group(2)
            r=self._get_approval(c,aid)
            if not r: return self._send(404,{"error":"not found"})
            status="approved" if decision=="approve" else "denied"
            c.execute("UPDATE approvals SET status=?, consumed=0, decided=? WHERE id=?",(status,now(),aid))
            self._audit(c,"human",f"approval_{status}",f"#{aid} {r[2]}")
            c.commit()
            row=self._get_approval(c,aid)
            return self._send(200,{"ok":True,"approval":approval_row(row)})
        self._send(404,{"error":"not found"})
if __name__=="__main__":
    ThreadingHTTPServer(("0.0.0.0",8080),H).serve_forever()
