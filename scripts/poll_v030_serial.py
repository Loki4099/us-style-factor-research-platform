import json
from pathlib import Path
out=Path('reports/v0.30/p1/functional-serial')
r=json.loads((out/'client-automatic-update.json').read_text());o=r['observations'][-1]
m=json.loads((out/'resources.json').read_text());s=m['samples'][-1]
print(json.dumps(dict(at=s['at'],recommendations=o['recommendations_current'],backtests=o['backtests_current'],resource_status=m['status'],working_gib=round(s.get('working',0)/1024**3,2),available_commit_gib=round(s['available_commit']/1024**3,2),events=Path('C:/ProgramData/MigratoryBird/v030/logs/application-pipeline.log').read_text(encoding='utf-8',errors='replace').splitlines()[-3:])))
