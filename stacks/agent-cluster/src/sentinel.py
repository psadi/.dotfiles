#!/usr/bin/env python3
import json, os, time, urllib.request
TOKEN=os.environ.get("AGENT_TOKEN",""); BASE="http://controller:8080"
def call(method,path,body=None):
    req=urllib.request.Request(BASE+path,method=method,data=(json.dumps(body).encode() if body is not None else None),headers={"Content-Type":"application/json","X-Agent-Token":TOKEN})
    return json.loads(urllib.request.urlopen(req,timeout=20).read().decode())
seen=set(); window=[]; alerted=set()
while True:
    try:
        audit=call("GET","/audit").get("audit",[])
        now=time.time()
        for row in audit:
            rid=row["id"]
            if rid in seen: continue
            seen.add(rid)
            if row.get("action")=="dispatch":
                window.append(now)
        window=[t for t in window if now-t<300]
        if len(window)>20 and "dispatch-burst" not in alerted:
            call("POST","/approvals",{"actor":"sentinel","action":"alert","detail":f"dispatch burst: {len(window)} dispatches in 5 minutes"}); alerted.add("dispatch-burst")
        if len(window)<=10: alerted.discard("dispatch-burst")
    except Exception as e:
        print("sentinel error", e, flush=True)
    time.sleep(60)
