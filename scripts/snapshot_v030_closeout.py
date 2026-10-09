import json
from pathlib import Path
from datetime import datetime,UTC
from sqlalchemy import create_engine,text
root=Path(__file__).resolve().parents[1];cfg=json.loads((root/'deployment/v030-runtime.json').read_bytes());e=create_engine(cfg['database_url'],hide_parameters=True)
with e.connect() as c:
 c.execute(text('SET TRANSACTION READ ONLY'))
 report={'at':datetime.now(UTC).isoformat(),'worker':[dict(r) for r in c.execute(text('SELECT worker_key,process_id,heartbeat_at,current_task FROM ops.pipeline_worker')).mappings()],'tasks':[dict(r) for r in c.execute(text("SELECT task_key,kind,subject,state,attempts,queued_at,started_at,finished_at,updated_at,failure_code FROM ops.pipeline_task WHERE updated_at>='2026-10-04T12:30:00Z' ORDER BY updated_at")).mappings()],'counts':{t:c.scalar(text('SELECT count(*) FROM '+t)) for t in ['data.dataset_revision','product.rolling_backtest','ops.product_run','ops.pipeline_task']}}
(root/'reports/v0.30/p1/functional-closeout/live-task-timeline.json').write_text(json.dumps(report,indent=2,default=str),encoding='utf8')
print(json.dumps({'at':report['at'],'counts':report['counts'],'worker':report['worker']},default=str))
