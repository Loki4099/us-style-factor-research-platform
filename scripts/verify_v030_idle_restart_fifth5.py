"""Validate idle restart without any force-refresh, preserving all published evidence."""
import json,os,subprocess,time
from pathlib import Path
from datetime import datetime,UTC
import httpx
from sqlalchemy import create_engine,text
root=Path(__file__).resolve().parents[1];out=root/Path(os.environ.get('MIGRATORYBIRD_VALIDATION_DIR', 'reports/v0.30/p1/fifth5'))
cfg=json.loads((root/'deployment/v030-runtime.json').read_bytes());engine=create_engine(cfg['database_url'],hide_parameters=True)
report={'started_at':datetime.now(UTC).isoformat(),'services':[]}
def state():
 with engine.connect() as c:
  c.execute(text('SET TRANSACTION READ ONLY'))
  return {'counts':{t:c.scalar(text('SELECT count(*) FROM '+t)) for t in ['data.dataset_revision','product.rolling_backtest','ops.product_run']},'running':[dict(r) for r in c.execute(text("SELECT kind,subject FROM ops.pipeline_task WHERE state='running' AND heartbeat_at>now()-interval '3 minutes'")).mappings()]}
def save(): (out/'idle-restart.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf8')
def service(name):
 env=dict(os.environ);env['PSMODULEPATH']=str(Path(env['SYSTEMROOT'])/'System32/WindowsPowerShell/v1.0/Modules')+os.pathsep+env.get('PSMODULEPATH','')
 command=['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(root/'scripts'/(name+'-services.ps1'))]
 if name=='start':command+=['-SkipFrontendBuild']
 t=time.perf_counter()
 with (out/('idle-'+name+'.log')).open('wb') as f:r=subprocess.run(command,cwd=root,env=env,stdout=f,stderr=subprocess.STDOUT,timeout=240,creationflags=subprocess.CREATE_NO_WINDOW)
 report['services'].append(dict(action=name,exit_code=r.returncode,seconds=time.perf_counter()-t));save();print(name,r.returncode,flush=True)
 return r.returncode
report['before']=state();save()
assert not report['before']['running'],'not_idle_do_not_stop'
try:
 assert service('stop')==0,'stop_failed'
finally:
 assert service('start')==0,'start_failed'
for _ in range(5):
 time.sleep(30)
report['after']=state()
with httpx.Client(timeout=180) as c:
 r=c.get('http://127.0.0.1:8000/api/v2/data-freshness');r.raise_for_status();d=r.json()
 targets={x['market']:x['expected_session'] for x in d['lanes']};markets={x['product_key']:x['market'] for x in d['products']}
 report['worker_alive']=d['worker_alive'];report['recommendations_current']=sum(x['recommendation_current'] for x in d['products']);report['backtests_current']=sum(x.get('inputs_current',False) and x['coverage_end']>=targets[markets[x['product_key']]] for x in d['rolling_backtests'])
report['passed']=report['before']['counts']==report['after']['counts'] and not report['after']['running'] and report['worker_alive'] and report['recommendations_current']==15 and report['backtests_current']==15
report['finished_at']=datetime.now(UTC).isoformat();save();print(json.dumps(report,default=str),flush=True)
