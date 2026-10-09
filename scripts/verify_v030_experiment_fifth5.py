"""Exercise normal HTTP experiment entry; never refresh data or promote products."""
import argparse,json,time,uuid
import os
from pathlib import Path
from datetime import datetime,UTC
import httpx
parser=argparse.ArgumentParser();parser.add_argument('--product',required=True);args=parser.parse_args()
out=Path(os.environ.get('MIGRATORYBIRD_VALIDATION_DIR', 'reports/v0.30/p1/fifth5'))
from style_rotation.runtime.application import compose_candidate
from style_rotation.data.consumer_channels import canonical_selection
app=compose_candidate(acquire_runtime_lease=False,auto_update=False,unified_inputs=True)
binding=app.state.product_recommendations._binding(args.product)
draft=dict(selection=canonical_selection(binding.configuration['framework_selection']),maximum_signal_age_days=binding.configuration.get('maximum_signal_age_days',10))
report=dict(product=args.product,started_at=datetime.now(UTC).isoformat(),default_legal_window=True,auto_update_invoked=False,draft=draft)
path=out/('http-experiment-'+args.product+'.json')
def save():path.write_text(json.dumps(report,indent=2,default=str),encoding='utf-8')
base='/api/v2/current/framework'
with httpx.Client(base_url='http://127.0.0.1:8000',timeout=21600) as client:
 def call(method,url,**kwargs):
  for attempt in range(4):
   try:
    response=client.request(method,url,**kwargs)
    break
   except httpx.TransportError:
    if method != 'GET' or attempt == 3:
     raise
    time.sleep(3)
  response.raise_for_status()
  return response.json() if response.content else None
 task=None;compiled=None;workflow_started=time.perf_counter()
 try:
  t=time.perf_counter();report['window']=call('POST',base+'/window',json=draft);report['window_seconds']=time.perf_counter()-t;save()
  t=time.perf_counter();compiled=call('POST',base+'/compilations',json=draft)
  report.update(compiled=compiled,compile_seconds=time.perf_counter()-t);save();print('compiled',report['compile_seconds'],flush=True)
  t=time.perf_counter();task=call('POST',base+'/tasks',json=dict(compiled_id=compiled['compiled_id'],submission_key=str(uuid.uuid4())))
  while task['status'] in ('queued','running'):
   report['task']=task;report['execute_seconds']=time.perf_counter()-t;save()
   time.sleep(5);task=call('GET',base+'/tasks/'+task['task_id'])
  report.update(task=task,execute_seconds=time.perf_counter()-t)
  if task['status']=='completed':report['result']=call('GET',base+'/tasks/'+task['task_id']+'/result')
  report['passed']=task['status']=='completed' and task['failed_branch_count']==0
  save();print('completed',report['passed'],report['execute_seconds'],flush=True)
 finally:
  if task and task['status'] not in ('queued','running'):
   call('DELETE',base+'/tasks/'+task['task_id']);report['released']=True
  elif compiled and not task:
   call('DELETE',base+'/compilations/'+compiled['compiled_id']);report['released']=True
  report['finished_at']=datetime.now(UTC).isoformat();report['total_seconds']=time.perf_counter()-workflow_started;save()
