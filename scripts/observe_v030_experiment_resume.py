"""Resume observation of the SAME experiment after a client transport interruption."""
import json,time
from pathlib import Path
from datetime import datetime,UTC
import httpx
p=Path('reports/v0.30/p1/functional-serial');original=json.loads((p/'http-experiment-sp500_mom12_7_raw_defense.json').read_bytes());report=dict(original);report.update(observation_resumed=True,original_task_resubmitted=False,transport_error='RemoteProtocolError during GET polling; original API and task remained running',observations=[])
path=p/'http-experiment-sp500-resumed.json';url='http://127.0.0.1:8000/api/v2/current/framework/tasks/'+original['task']['task_id']
def call(method,target):
 with httpx.Client(timeout=120) as c:
  r=c.request(method,target);r.raise_for_status();return r.json() if r.content else None
def save():path.write_text(json.dumps(report,indent=2,default=str),encoding='utf8')
while True:
 try:task=call('GET',url)
 except httpx.HTTPError as e:
  report['observations'].append(dict(at=datetime.now(UTC).isoformat(),error=type(e).__name__));save();time.sleep(10);continue
 report['task']=task;report['observed_at']=datetime.now(UTC).isoformat();save()
 if task['status'] not in ('queued','running'):break
 time.sleep(10)
report['passed']=task['status']=='completed' and task['failed_branch_count']==0
if task['status']=='completed':report['result']=call('GET',url+'/result')
finish=datetime.fromisoformat(task['updated_at'].replace('Z','+00:00'));submitted=datetime.fromisoformat(task['submitted_at'].replace('Z','+00:00'));started=datetime.fromisoformat(original['started_at'])
report['execute_server_seconds']=(finish-submitted).total_seconds();report['end_to_end_completed_seconds']=(finish-started).total_seconds();save()
call('DELETE',url);report['released']=True;save();print(json.dumps({k:report[k] for k in ['passed','execute_server_seconds','end_to_end_completed_seconds','released']}),flush=True)
