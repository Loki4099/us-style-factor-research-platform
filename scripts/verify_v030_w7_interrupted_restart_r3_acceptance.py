"""Normal-client interrupted restart probe; restores the stopped entry state."""
import json,os,subprocess,time
from datetime import datetime,UTC
from pathlib import Path
from sqlalchemy import create_engine,text
from style_rotation.runtime.pipeline_worker import LOCK_ID
root=Path(__file__).resolve().parents[1];out=root/'reports/v0.30/p1/round3-acceptance'
cfg=json.loads((root/'deployment/v030-runtime.json').read_bytes());e=create_engine(cfg['database_url'],hide_parameters=True)
report={'at':datetime.now(UTC).isoformat(),'kind':'interrupted_restart_not_idle_idempotence'}
def lock_free():
 with e.connect() as c:
  ok=c.scalar(text('SELECT pg_try_advisory_lock(:k)'),{'k':LOCK_ID})
  if ok:c.execute(text('SELECT pg_advisory_unlock(:k)'),{'k':LOCK_ID})
  return ok
def snapshot():
 with e.connect() as c:
  return {'worker':dict(c.execute(text("SELECT process_id,heartbeat_at,current_task FROM ops.pipeline_worker WHERE worker_key='v030-independent-worker'")).mappings().one()),'running':[dict(r) for r in c.execute(text("SELECT task_key,kind,subject,fence,state FROM ops.pipeline_task WHERE state='running'")).mappings()]}
def service(name):
 env=dict(os.environ);env['PSMODULEPATH']=str(Path(env['SYSTEMROOT'])/'System32/WindowsPowerShell/v1.0/Modules')+os.pathsep+env.get('PSMODULEPATH','')
 args=['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(root/'scripts'/f'{name}-services.ps1')]
 if name=='start':args+=['-SkipFrontendBuild']
 with (out/f'restart-{name}-{time.time_ns()}.log').open('wb') as log:
  r=subprocess.run(args,cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=230,creationflags=subprocess.CREATE_NO_WINDOW)
  if r.returncode:raise RuntimeError(name+'_services_failed')
report['before']=snapshot();report['initial_lock_held']=not lock_free()
try:
 service('stop');report['first_stop_released_lock']=lock_free()
 service('start');report['after_restart']=snapshot();report['new_pid']=report['before']['worker']['process_id']!=report['after_restart']['worker']['process_id'];report['restarted_lock_held']=not lock_free()
 ids=[r['task_key'] for r in report['before']['running']]
 with e.connect() as c:
  report['interrupted_tasks_after']=[dict(r) for r in c.execute(text('SELECT task_key,kind,subject,state,fence,failure_code FROM ops.pipeline_task WHERE task_key=ANY(:keys)'),{'keys':ids}).mappings()] if ids else []
 report['lease_and_restart_passed']=all(report[k] for k in ['initial_lock_held','first_stop_released_lock','new_pid','restarted_lock_held'])
except Exception as exc:
 report['error']={'type':type(exc).__name__,'message':str(exc)}
finally:
 try:service('stop');report['final_stop_released_lock']=lock_free()
 except Exception as exc:report['stop_error']={'type':type(exc).__name__,'message':str(exc)}
 report['finished_at']=datetime.now(UTC).isoformat();(out/'interrupted-restart.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf8')
 print(json.dumps({k:v for k,v in report.items() if k not in {'before','after_restart','interrupted_tasks_after'}},default=str))
