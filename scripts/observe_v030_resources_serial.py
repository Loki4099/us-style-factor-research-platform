"""Bounded acceptance resource observer; stops only this app on host commit exhaustion."""
import ctypes,json,os,subprocess,time
from datetime import datetime,UTC
from pathlib import Path
from sqlalchemy import create_engine,text
root=Path(__file__).resolve().parents[1];out=root/'reports/v0.30/p1/functional-serial'
class Memory(ctypes.Structure):
 _fields_=[('length',ctypes.c_ulong),('load',ctypes.c_ulong)]+[(k,ctypes.c_ulonglong) for k in ('total_phys','avail_phys','total_commit','avail_commit','total_virtual','avail_virtual','extended')]
class ProcessMemory(ctypes.Structure):
 _fields_=[('cb',ctypes.c_ulong),('faults',ctypes.c_ulong)]+[(k,ctypes.c_size_t) for k in ('peak_working','working','peak_paged','paged','peak_nonpaged','nonpaged','pagefile','peak_pagefile','private')]
k=ctypes.windll.kernel32;k.OpenProcess.restype=ctypes.c_void_p;k.CloseHandle.argtypes=[ctypes.c_void_p]
getmem=ctypes.windll.psapi.GetProcessMemoryInfo;getmem.argtypes=[ctypes.c_void_p,ctypes.POINTER(ProcessMemory),ctypes.c_ulong]
cfg=json.loads((root/'deployment/v030-runtime.json').read_bytes());engine=create_engine(cfg['database_url'],hide_parameters=True)
report=dict(status='observing',threshold_avail_commit_bytes=int(1.25*1024**3),samples=[])
start=time.monotonic();low=0
while time.monotonic()-start<21600:
 m=Memory();m.length=ctypes.sizeof(m)
 if not k.GlobalMemoryStatusEx(ctypes.byref(m)):raise RuntimeError('memory_status_unavailable')
 sample=dict(at=datetime.now(UTC).isoformat(),available_physical=m.avail_phys,available_commit=m.avail_commit,total_commit=m.total_commit)
 with engine.connect() as c:pid=c.scalar(text("SELECT process_id FROM ops.pipeline_worker WHERE worker_key='v030-independent-worker'"))
 h=k.OpenProcess(0x410,False,pid)
 if h:
  try:
   p=ProcessMemory();p.cb=ctypes.sizeof(p)
   if getmem(h,ctypes.byref(p),p.cb):sample.update(pid=pid,working=p.working,peak_working=p.peak_working,private=p.private)
  finally:k.CloseHandle(h)
 report['samples'].append(sample)
 low=low+1 if m.avail_commit<report['threshold_avail_commit_bytes'] else 0
 if low>=2:
  report['status']='protective_stop';report['reason']='host_commit_headroom_below_1_25_GiB_twice'
  (out/'resources.json').write_text(json.dumps(report,indent=2))
  env=dict(os.environ);env['PSMODULEPATH']=str(Path(env['SYSTEMROOT'])/'System32/WindowsPowerShell/v1.0/Modules')+os.pathsep+env.get('PSMODULEPATH','')
  for attempt in range(2):
   with (out/('resource-stop-'+str(attempt)+'.log')).open('wb') as log:
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(root/'scripts/stop-services.ps1')],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW,timeout=60)
   report.setdefault('stop_exit_codes',[]).append(result.returncode)
   if result.returncode==0:break
  (out/'resources.json').write_text(json.dumps(report,indent=2));print('protective_stop',flush=True);raise SystemExit(3)
 (out/'resources.json').write_text(json.dumps(report,indent=2))
 time.sleep(10)
report['status']='observation_window_ended';(out/'resources.json').write_text(json.dumps(report,indent=2))
