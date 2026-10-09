import os,subprocess,json,time,socket
from pathlib import Path
from sqlalchemy import create_engine,text
from style_rotation.runtime.pipeline_worker import LOCK_ID
root=Path(__file__).resolve().parents[1];out=root/"reports/v0.30/p1/functional-closeout";cfg=json.loads((root/"deployment/v030-runtime.json").read_bytes());engine=create_engine(cfg["database_url"],hide_parameters=True)
report={"entry_state":"stopped","services":[]}
def available():
    with engine.connect() as c:
        ok=c.scalar(text("SELECT pg_try_advisory_lock(:k)"),{"k":LOCK_ID})
        if ok:c.execute(text("SELECT pg_advisory_unlock(:k)"),{"k":LOCK_ID})
        return ok
def pid():
    with engine.connect() as c:return c.scalar(text("SELECT process_id FROM ops.pipeline_worker WHERE worker_key='v030-independent-worker'"))
def service(name):
    env=dict(os.environ);env["PSMODULEPATH"]=str(Path(env["SYSTEMROOT"])/"System32/WindowsPowerShell/v1.0/Modules")+os.pathsep+env.get("PSMODULEPATH","")
    args=["powershell.exe","-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass","-File",str(root/"scripts"/(name+"-services.ps1"))]
    if name=="start":args+=["-SkipFrontendBuild"]
    t=time.perf_counter()
    with (out/("final-"+name+"-"+str(time.time_ns())+".log")).open("wb") as f:
        r=subprocess.run(args,cwd=root,env=env,stdout=f,stderr=subprocess.STDOUT,timeout=230,creationflags=subprocess.CREATE_NO_WINDOW)
    report["services"].append(dict(action=name,exit_code=r.returncode,seconds=time.perf_counter()-t));return r.returncode
try:
    report["initial_lock_free"]=available();old=pid()
    report["start_ok"]=service("start")==0;new=pid();report["new_worker_pid"]=new;report["worker_changed"]=new!=old;report["lock_held_after_start"]=not available()
    if report["start_ok"]:
        report["repeat_start_ok"]=service("start")==0;report["repeat_start_same_worker"]=pid()==new
except Exception as e:report["error_type"]=type(e).__name__
finally:
    try:
        code=service("stop");report["first_stop_ok"]=code==0
        if code:report["cleanup_stop_ok"]=service("stop")==0
        report["final_lock_free"]=available()
        with socket.socket() as s:report["port_closed"]=s.connect_ex(("127.0.0.1",8000))!=0
    except Exception as e:report["cleanup_error_type"]=type(e).__name__
    (out/"lifecycle-final.json").write_text(json.dumps(report,indent=2));print(json.dumps(report))
