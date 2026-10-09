"""Aggregate W7 evidence without changing frozen business inputs."""
import hashlib,json,shutil,xml.etree.ElementTree as ET
from pathlib import Path
from datetime import datetime,UTC
root=Path(__file__).resolve().parents[1];out=root/'reports/v0.30/p1/w7'
def read(name):return json.loads((out/name).read_bytes())
summary={'at':datetime.now(UTC).isoformat(),'verdict':'not_accepted','runtime_fixes_performed':False,'suites':{},'benchmarks':[]}
for label in ['unit','integration']:
 xml=ET.parse(out/(label+'.xml')).getroot(); cases=list(xml.iter('testcase'))
 summary['suites'][label]={'total':len(cases),'passed':sum(c.find('failure') is None and c.find('error') is None and c.find('skipped') is None for c in cases),'failed':sum(c.find('failure') is not None or c.find('error') is not None for c in cases),'skipped':sum(c.find('skipped') is not None for c in cases)}
summary['suites']['integration']['deselected_for_live_database_safety']=1
summary['suites']['frontend']={'passed':88,'files':17,'seconds':9.54}
for p in sorted(out.glob('live-*.json')):
 d=json.loads(p.read_bytes())
 if 'product' not in d:continue
 item={k:d.get(k) for k in ['product','status','phase','elapsed_seconds','configuration_hash','input_envelope_hash','finished_at','timeout_seconds','memory','measurements','sql']};item['file']=p.name
 item['runs']=[{'compile_seconds':r['compile_seconds'],'execute_seconds':r['execute_seconds'],'total_seconds':r['compile_seconds']+r['execute_seconds'],'status':r['task']['status']} for r in d.get('runs',[])]
 w0=root/'reports/v0.30/p1/w0'/p.name
 if w0.exists():
  old=json.loads(w0.read_bytes());item['w0_same_configuration']=old.get('configuration_hash')==d.get('configuration_hash');item['w0_same_input_envelope']=old.get('input_envelope_hash')==d.get('input_envelope_hash')
  def metrics(doc):return [{k:r.get(k) for k in ['cost_profile','total_return','cagr','sharpe_ratio','maximum_drawdown','sessions']} for r in doc.get('result',{}).get('paths',[])]
  item['w0_summary_metric_parity']=bool(metrics(old)) and metrics(old)==metrics(d)
 summary['benchmarks'].append(item)
for name in ['ready-noop','planning-benchmark','artifact-benchmark','member-event-replay','http-latency','browser-observations','interrupted-restart','attestation-comparison','live-task-timeline']:
 if (out/(name+'.json')).exists():summary[name]=read(name+'.json')
if (out/'client-automatic-update.json').exists():
 c=read('client-automatic-update.json');summary['live_observation']={'passed':c['passed'],'observations':c['observations'],'as_of':c['latest'].get('as_of'),'products':c['latest']['products'],'rolling_backtests':c['latest']['rolling_backtests'],'lanes':c['latest']['lanes'],'tasks':c['latest']['tasks']}
freeze=read('freeze.json');changed=[]
for name,digest in freeze['files'].items():
 p=root/name
 if not p.exists() or hashlib.sha256(p.read_bytes()).hexdigest()!=digest:changed.append(name)
summary['freeze']={'files':len(freeze['files']),'changed':changed,'unchanged':not changed,'new_w7_helpers':[str(p.relative_to(root)) for p in (root/'scripts').glob('*w7*') if str(p.relative_to(root)).replace('\\','/') not in freeze['files']]}
summary['storage']={'free_gib_before':freeze['free_gib'],'free_gib_after':shutil.disk_usage(root).free/1024**3,'note':'C-drive net change includes other running projects; not exact W7 write attribution.'}
(out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2,default=str),encoding='utf8')
print(json.dumps({'verdict':summary['verdict'],'suites':summary['suites'],'freeze':summary['freeze'],'storage':summary['storage']},ensure_ascii=False))
